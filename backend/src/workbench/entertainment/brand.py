"""The product name and icon. Both must be changed before offering the app to other people.

``APP_NAME`` and ``APP_ICON`` (see .env.example) replace them everywhere at startup; the
frontend does not have to be built again.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from pathlib import Path

DEFAULT_NAME = "播伴AI"
NAME_ENV, ICON_ENV = "APP_NAME", "APP_ICON"
# Goes into HTML, JavaScript and JSON text, so nothing that could end a string or a tag.
ALLOWED = re.compile(r"[0-9A-Za-z一-鿿]+(?:[ ·-][0-9A-Za-z一-鿿]+)*")
# 「直播伴侣」 is Douyin's own software and only happens to contain the two characters.
IN_TEXT = re.compile(r"(?<!直)播伴(?!侣)(?:AI)?")
ICON_TYPES = {".svg": "image/svg+xml", ".png": "image/png"}
MAX_ICON = 1024 * 1024
TEXT_FILES = {".html", ".js", ".json", ".webmanifest"}


def valid_name(value: str) -> str:
    if not ALLOWED.fullmatch(value) or len(value) > 20:
        raise ValueError(f"{NAME_ENV} may use up to 20 letters, digits, Chinese characters, "
                         "spaces, dots (·) and hyphens.")
    return value


def configured(name: str) -> str:
    value = os.environ.get(name, "").strip()
    return "" if value.startswith("your-") else value


NAME = valid_name(configured(NAME_ENV) or DEFAULT_NAME)


def brand(text: str, name: str | None = None) -> str:
    """``text`` with the product name replaced by the configured one."""
    return IN_TEXT.sub(lambda _match: name or NAME, text)


def read_icon(path: Path) -> tuple[str, bytes]:
    """(suffix, content) of an SVG or PNG icon. Scripts in an SVG are refused."""
    suffix = path.suffix.lower()
    if suffix not in ICON_TYPES:
        raise ValueError(f"{ICON_ENV} must be an .svg or .png file.")
    try:
        data = path.read_bytes()
    except OSError:
        raise ValueError(f"{ICON_ENV} cannot be read.") from None
    if not 0 < len(data) <= MAX_ICON:
        raise ValueError(f"{ICON_ENV} must not be empty or larger than 1 MB.")
    if suffix == ".png":
        valid = data.startswith(b"\x89PNG\r\n\x1a\n")
    else:
        text = data.decode("utf-8", errors="replace").lower()
        valid = "<svg" in text and not re.search(
            r"<script|<foreignobject|<!entity|javascript:|\son[a-z]+\s*=", text
        )
    if not valid:
        raise ValueError(f"{ICON_ENV} is not a plain SVG or PNG image.")
    return suffix, data


def rebranded(name: str, icon: bytes | None, default_icon: bytes) -> bool:
    """Both are the site's own, as needed before other people use it."""
    plain = name.replace(" ", "").casefold()
    return (
        "播伴" not in plain and "boban" not in plain and icon is not None and icon != default_icon
    )


def branded_frontend(source: Path, target_root: Path, name: str, icon: Path | None) -> Path:
    """A copy of the built pages with this name and icon; the build itself when both are default."""
    if name == DEFAULT_NAME and icon is None:
        return source
    suffix, image = read_icon(icon) if icon else (".svg", (source / "icon.svg").read_bytes())
    key = hashlib.sha256(name.encode() + suffix.encode() + image)
    for path in sorted(item for item in source.rglob("*") if item.is_file()):
        key.update(path.relative_to(source).as_posix().encode() + path.read_bytes())
    target = target_root / key.hexdigest()[:16]
    if (target / "entertainment.html").is_file():
        return target
    shutil.rmtree(target_root, ignore_errors=True)
    part = target.with_name(target.name + ".part")
    # The compressed copies would still hold the old name.
    shutil.copytree(source, part, ignore=shutil.ignore_patterns("*.gz", "*.br"))
    for path in part.rglob("*"):
        if path.suffix in TEXT_FILES and path.is_file():
            text = brand(path.read_text(encoding="utf-8"), name)
            if path.name == "manifest.webmanifest":
                text = text.replace('"Boban Open"', f'"{name}"').replace('"Boban"', f'"{name}"')
            if suffix != ".svg":
                text = text.replace("/icon.svg", "/icon" + suffix)
                text = text.replace(ICON_TYPES[".svg"], ICON_TYPES[suffix])
            path.write_text(text, encoding="utf-8")
    (part / "icon.svg").unlink()
    (part / ("icon" + suffix)).write_bytes(image)
    part.rename(target)
    return target
