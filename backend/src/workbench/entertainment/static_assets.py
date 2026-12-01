"""Workbench front-end files: precompressed variants and cache policy (第四批 F 线 A1).

- ``/assets/*`` file names carry a content hash, so they are cached for a year (immutable).
- Everything else (``entertainment.html``, ``version.json``, brand icons) is ``no-cache``:
  the browser revalidates with the ETag and gets a 304 when nothing changed.
- The build writes ``name.br`` / ``name.gz`` next to each compressible file. When the browser
  accepts it, the precompressed variant is sent with ``Content-Encoding``; no CPU per request.
- A missing ``/assets/*`` file is a plain 404, never the HTML fallback: an old tab asking for a
  chunk from a previous release must fail fast (the page then offers "有新版本，点击刷新").
"""

from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi.responses import FileResponse, JSONResponse, Response

IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"
COMPRESSIBLE = {".js", ".mjs", ".css", ".html", ".json", ".svg", ".map", ".txt", ".ico"}
SPA_ENTRY = "entertainment.html"
# G12 / MOB-26：「添加到主屏幕」的清单；系统的 mimetypes 不一定认识这个后缀。
mimetypes.add_type("application/manifest+json", ".webmanifest")


def _accepts(header: str, coding: str) -> bool:
    for part in header.split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() != coding:
            continue
        quality = 1.0
        for param in params.split(";"):
            key, _, value = param.strip().partition("=")
            if key.strip().lower() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        return quality > 0
    return False


def _not_found():
    return JSONResponse({"error": "not_found"}, status_code=404)


def static_response(root: Path, file_path: str, request_headers) -> Response:
    """``root`` must already be resolved. Returns the response for a non-API GET path."""
    parts = Path(file_path).parts
    # Precompressed variants are only sent as Content-Encoding of their source file.
    if (
        file_path.startswith("api/")
        or any(part.startswith(".") for part in parts)
        or Path(file_path).suffix in {".br", ".gz"}
    ):
        return _not_found()
    target = root / file_path
    if target.is_symlink() or not target.resolve().is_relative_to(root):
        return _not_found()
    hashed = bool(parts) and parts[0] == "assets"
    if not target.is_file():
        if hashed or Path(file_path).suffix:
            return _not_found()
        target = root / SPA_ENTRY
    if not target.is_file():
        return JSONResponse({"error": "frontend_pending"}, status_code=503)
    headers = {"Cache-Control": IMMUTABLE if hashed else REVALIDATE}
    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    if target.suffix in {".js", ".mjs"}:
        media_type = "text/javascript"
    if media_type.startswith("text/") or media_type in {
        "application/json",
        "application/manifest+json",
        "image/svg+xml",
    }:
        media_type += "; charset=utf-8"
    chosen, coding = target, None
    if target.suffix in COMPRESSIBLE:
        headers["Vary"] = "Accept-Encoding"
        accept = request_headers.get("accept-encoding", "")
        for name, suffix in (("br", ".br"), ("gzip", ".gz")):
            variant = target.with_name(target.name + suffix)
            if (
                _accepts(accept, name)
                and variant.is_file()
                and not variant.is_symlink()
                and variant.resolve().is_relative_to(root)
            ):
                chosen, coding = variant, name
                headers["Content-Encoding"] = name
                break
    stat = chosen.stat()
    etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}{"-" + coding if coding else ""}"'
    headers["ETag"] = etag
    if etag in [value.strip() for value in request_headers.get("if-none-match", "").split(",")]:
        headers.pop("Content-Encoding", None)
        return Response(status_code=304, headers=headers)
    return FileResponse(chosen, media_type=media_type, headers=headers, stat_result=stat)
