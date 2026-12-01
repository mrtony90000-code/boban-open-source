"""AEAD for saved logins. The key file must live outside the data folder."""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from workbench.execution.credentials import secure_file

from .platform_connection_models import ConnectionError


@dataclass(frozen=True)
class Envelope:
    key_id: str
    nonce: bytes = field(repr=False)
    ciphertext: bytes = field(repr=False)


class ConnectionCrypto:
    def __init__(self, key: bytes, key_id: str):
        if len(key) != 32 or not key_id or len(key_id) > 64:
            raise ConnectionError("connection_key_invalid", 503)
        self._aead, self.key_id = AESGCM(key), key_id

    @classmethod
    def from_file(cls, path: Path, key_id: str, data_root: Path):
        if not path.is_absolute() or path != path.resolve(strict=False):
            raise ConnectionError("connection_key_invalid", 503)
        root = data_root.resolve(strict=False)
        if path == root or root in path.parents:
            raise ConnectionError("connection_key_invalid", 503)
        try:
            return cls(secure_file(path, max_bytes=32), key_id)
        except Exception:
            raise ConnectionError("connection_key_invalid", 503) from None

    @staticmethod
    def aad(*, owner, epoch, account_id, connection_id, credential_revision, scope_version):
        return json.dumps(
            dict(
                schema_version=1,
                purpose="connect_verified",
                owner=owner,
                epoch=epoch,
                account_id=account_id,
                connection_id=connection_id,
                credential_revision=credential_revision,
                credential_scope_version=scope_version,
            ),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode()

    def encrypt(self, plaintext: str, **binding):
        nonce = secrets.token_bytes(12)
        return Envelope(
            self.key_id, nonce, self._aead.encrypt(nonce, plaintext.encode(), self.aad(**binding))
        )

    def decrypt(self, envelope: Envelope, **binding):
        if envelope.key_id != self.key_id:
            raise ConnectionError("connection_key_invalid", 503)
        try:
            return self._aead.decrypt(
                envelope.nonce, envelope.ciphertext, self.aad(**binding)
            ).decode()
        except (InvalidTag, ValueError, UnicodeError):
            raise ConnectionError("connection_credential_invalid", 409) from None
