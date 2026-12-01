"""gzip for JSON API responses, plus a Server-Timing header (F17).

Static files are already served pre-compressed; JSON reads were sent raw (the portrait
read alone was 500–700 KB), which on a phone link is seconds per page. Only complete
``application/json`` bodies are compressed: event streams, media, ranges and anything
already encoded pass through untouched, and so do error answers (status >= 400), which the
outer ``ErrorExitMiddleware`` reads and rewrites. ``Server-Timing: app;dur=<ms>`` shows the time
the server spent before the first byte, so a browser capture can tell server time from
network time. Requests slower than ``SLOW_MS`` are logged with ids masked.
"""

from __future__ import annotations

import gzip
import logging
import re
import time

import anyio

MIN_BYTES = 1024
THREAD_BYTES = 256 * 1024  # larger bodies are compressed off the event loop
LEVEL = 5
SLOW_MS = 800
_log = logging.getLogger(__name__)
_ids = re.compile(r"/[^/]*\d[^/]*")


def _quality(params: str) -> float:
    for param in params.split(";"):
        name, _, value = param.strip().partition("=")
        if name.strip() == "q":
            try:
                return float(value)
            except ValueError:
                return 0.0
    return 1.0


def _accepts_gzip(headers) -> bool:
    """An explicit ``gzip`` entry wins over ``*`` (RFC 9110 12.5.3)."""
    gzip_q = star_q = None
    for key, value in headers:
        if key == b"accept-encoding":
            for part in value.decode("latin-1").lower().split(","):
                name, _, params = part.strip().partition(";")
                if name.strip() == "gzip":
                    gzip_q = _quality(params)
                elif name.strip() == "*":
                    star_q = _quality(params)
    chosen = gzip_q if gzip_q is not None else star_q
    return chosen is not None and chosen > 0


def _with_vary(headers):
    vary = [v for k, v in headers if k.lower() == b"vary"]
    if any(b"accept-encoding" in v.lower() or v.strip() == b"*" for v in vary):
        return headers
    return [*headers, (b"vary", b"Accept-Encoding")]


def _gzip(body: bytes) -> bytes:
    return gzip.compress(body, LEVEL, mtime=0)


class JsonCompressionMiddleware:
    def __init__(self, app, prefix: str = "/api/"):
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith(self.prefix):
            return await self.app(scope, receive, send)
        began = time.perf_counter()
        wants_gzip = scope["method"] != "HEAD" and _accepts_gzip(scope["headers"])
        held: dict | None = None
        chunks: list[bytes] = []

        def timing(headers):
            elapsed = (time.perf_counter() - began) * 1000
            if elapsed >= SLOW_MS:
                path = _ids.sub("/:id", scope["path"])
                _log.warning("slow api %s %s %.0fms", scope["method"], path, elapsed)
            return [*headers, (b"server-timing", f"app;dur={elapsed:.0f}".encode())]

        async def wrapped(message):
            nonlocal held
            if message["type"] == "http.response.start":
                headers = message.get("headers", [])
                names = {key.lower(): value for key, value in headers}
                is_json = (
                    names.get(b"content-type", b"").split(b";")[0].strip() == b"application/json"
                )
                if is_json:
                    headers = _with_vary(headers)
                compressible = (
                    wants_gzip
                    and is_json
                    and b"content-encoding" not in names
                    and b"content-range" not in names
                    # Errors stay plain: the outer error exit reads and rewrites their body.
                    and 200 <= message.get("status", 200) < 300
                    and message.get("status", 200) != 204
                )
                if not compressible:
                    await send({**message, "headers": timing(headers)})
                    return
                held = {**message, "headers": timing(headers)}
                return
            if message["type"] != "http.response.body" or held is None:
                await send(message)
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body", False):
                return
            body = b"".join(chunks)
            headers = [(k, v) for k, v in held["headers"] if k.lower() != b"content-length"]
            if len(body) >= MIN_BYTES:
                if len(body) >= THREAD_BYTES:
                    body = await anyio.to_thread.run_sync(_gzip, body)
                else:
                    body = _gzip(body)
                headers.append((b"content-encoding", b"gzip"))
            headers.append((b"content-length", str(len(body)).encode()))
            await send({**held, "headers": headers})
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, wrapped)
