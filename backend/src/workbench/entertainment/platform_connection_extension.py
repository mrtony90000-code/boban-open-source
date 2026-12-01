"""Build and load the browser extension for one site address.

``extensions/boban-douyin`` is a template with placeholders. ``build_extension`` fills in this
installation's own address and extension ID, so no two installations share an identity.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import secrets
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from workbench.execution.credentials import secure_file

from .brand import brand
from .platform_connection_models import EXTENSION_VERSION, INGEST_PATH, ConnectionError

FILES = (
    "confirm.css",
    "confirm.html",
    "confirm.js",
    "constants.js",
    "content-preview.js",
    "controller.js",
    "manifest.json",
    "validation.js",
    "worker.js",
)
PLACEHOLDER_SITE = "https://your-domain.example"
PLACEHOLDER_ID = "your-extension-id"
PLACEHOLDER_KEY = "your-extension-public-key"
BUILD_FILE = "build.json"
PACKAGE = f"boban-douyin-{EXTENSION_VERSION}.zip"


def make_public_key() -> bytes:
    """Only gives the extension a stable ID. The private half is never written anywhere."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)


def owner_only_file(path: Path, make, *, max_bytes: int = 4096) -> bytes:
    """Read a 0600 file in a 0700 folder; create it on first use. Never overwrites."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "wb") as file:
            file.write(make())
    return secure_file(path, max_bytes=max_bytes)


def extension_id(public_key: bytes) -> str:
    """Chrome's rule: the first 16 bytes of the key's SHA-256, written with a-p."""
    digest = hashlib.sha256(public_key).hexdigest()[:32]
    return "".join(chr(ord("a") + int(char, 16)) for char in digest)


def site_origins(origin: str) -> list[str]:
    """Pages that may talk to the extension. A local site also answers as ``localhost``."""
    site = urlsplit(origin)
    local = site.scheme == "http" and site.hostname == "127.0.0.1"
    if not local and site.scheme != "https":
        raise ValueError("extension_origin_must_be_https_or_127.0.0.1")
    if not site.hostname or origin != f"{site.scheme}://{site.netloc}" or site.username:
        raise ValueError("extension_origin_invalid")
    return [origin, f"http://localhost:{site.port}"] if local else [origin]


@dataclass(frozen=True)
class Extension:
    extension_id: str
    origin: str
    package: Path
    sha256: str

    def verified_package(self):
        if self.package.is_symlink() or not self.package.is_file():
            return None
        data = self.package.read_bytes()
        return self.package if hashlib.sha256(data).hexdigest() == self.sha256 else None

    def installation(self):
        return {
            "extension_id": self.extension_id,
            "version": EXTENSION_VERSION,
            "download_url": "/connection-assistant/" + self.package.name,
            "sha256": self.sha256,
        }


def _fill(text: str, old: str, new: str) -> str:
    if old not in text:
        raise ValueError("extension_template_changed: " + old)
    return text.replace(old, new)


def build_extension(source: Path, target: Path, *, origin: str, public_key: bytes) -> Extension:
    origins, identity = site_origins(origin), extension_id(public_key)
    # A match pattern without a port covers every port; the code checks the exact origin.
    patterns = [f"{urlsplit(item).scheme}://{urlsplit(item).hostname}/*" for item in origins]
    files = {name: brand((source / name).read_text(encoding="utf-8")) for name in FILES}

    manifest = json.loads(files["manifest.json"])
    if manifest["key"] != PLACEHOLDER_KEY or manifest["version"] != EXTENSION_VERSION:
        raise ValueError("extension_template_changed: manifest.json")
    manifest["key"] = base64.b64encode(public_key).decode()
    for values in (manifest["host_permissions"], manifest["externally_connectable"]["matches"]):
        index = values.index(PLACEHOLDER_SITE + "/*")
        values[index : index + 1] = patterns
    files["manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"

    constants = _fill(files["constants.js"], PLACEHOLDER_SITE + INGEST_PATH, origin + INGEST_PATH)
    constants = _fill(constants, json.dumps([PLACEHOLDER_SITE]), json.dumps(origins))
    files["constants.js"] = _fill(constants, PLACEHOLDER_ID, identity)
    placeholders = (PLACEHOLDER_SITE, PLACEHOLDER_ID, PLACEHOLDER_KEY)
    if any(item in text for item in placeholders for text in files.values()):
        raise ValueError("extension_placeholder_left")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in FILES:
            entry = zipfile.ZipInfo("boban-douyin/" + name, date_time=(2026, 1, 1, 0, 0, 0))
            entry.external_attr = 0o100644 << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, files[name])
    data = buffer.getvalue()
    target.mkdir(parents=True, exist_ok=True)
    build = {
        "extension_id": identity,
        "origin": origin,
        "version": EXTENSION_VERSION,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    for name, content in ((PACKAGE, data), (BUILD_FILE, json.dumps(build).encode())):
        temporary = target / f".{name}.{secrets.token_hex(4)}"
        temporary.write_bytes(content)
        temporary.replace(target / name)
    return load_extension(target, origin)


def load_extension(root: Path, origin: str) -> Extension:
    """The extension built for exactly this address; anything else is refused."""
    try:
        build = json.loads((root / BUILD_FILE).read_text(encoding="utf-8"))
        if build["origin"] != origin or build["version"] != EXTENSION_VERSION:
            raise ValueError("extension_build_mismatch")
        extension = Extension(build["extension_id"], origin, root / PACKAGE, build["sha256"])
        if extension.verified_package() is None:
            raise ValueError("extension_package_changed")
        return extension
    except (OSError, ValueError, KeyError, TypeError):
        raise ConnectionError("connection_extension_unavailable", 503) from None


def prepare_login(settings, *, origin, source, target, secret_root):
    """First start creates the key and the extension; later starts reuse the same ones."""
    key_path = secret_root / "connection-key"
    if len(owner_only_file(key_path, lambda: secrets.token_bytes(32))) != 32:
        raise ConnectionError("connection_key_invalid", 503)
    public_key = owner_only_file(secret_root / "extension-public-key", make_public_key)
    extension = build_extension(source, target, origin=origin, public_key=public_key)
    settings["douyin_connection_key_path"] = str(key_path)
    settings["douyin_connection_key_id"] = "local-1"
    settings["douyin_extension_root"] = str(target)
    return extension
