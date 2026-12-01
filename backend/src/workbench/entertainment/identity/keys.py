"""Identity key material.

One 32-byte file in the private secret directory; HKDF derives a separate subkey per purpose.
Nothing here ever logs or returns key bytes.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from workbench.execution.credentials import secure_file

PURPOSES = ("phone_enc", "phone_pepper", "code_mac", "captcha_mac", "totp_enc", "token_mac")


class IdentityKeyError(Exception):
    """Key file missing/unsafe; message is a fixed program code."""


def _derive(master: bytes, purpose: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"boban-identity-v1",
        info=purpose.encode(),
    ).derive(master)


class IdentityKeys:
    def __init__(self, master: bytes, key_id: str):
        if len(master) != 32 or not key_id or len(key_id) > 64:
            raise IdentityKeyError("identity_key_invalid")
        self.key_id = key_id
        self._keys = {purpose: _derive(master, purpose) for purpose in PURPOSES}

    def __repr__(self):  # never show key bytes
        return f"IdentityKeys(key_id={self.key_id!r})"

    @classmethod
    def from_file(cls, path: Path, key_id: str, data_root: Path) -> IdentityKeys:
        path = Path(path)
        if not path.is_absolute() or path != path.resolve(strict=False):
            raise IdentityKeyError("identity_key_invalid")
        root = Path(data_root).resolve(strict=False)
        if path == root or root in path.parents:
            raise IdentityKeyError("identity_key_invalid")
        try:
            value = secure_file(path, max_bytes=32)
        except Exception:
            raise IdentityKeyError("identity_key_invalid") from None
        return cls(value, key_id)

    def mac(self, purpose: str, *parts: str) -> str:
        message = "\x1f".join(parts).encode()
        return hmac.new(self._keys[purpose], message, hashlib.sha256).hexdigest()

    def phone_hash(self, e164: str) -> str:
        return self.mac("phone_pepper", e164)

    def subkey(self, purpose: str) -> bytes:
        """Raw subkey for the admin line (``totp_enc``)."""
        if purpose != "totp_enc":
            raise IdentityKeyError("identity_subkey_not_exported")
        return self._keys[purpose]

    def encrypt(self, purpose: str, plaintext: str, aad: str) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + AESGCM(self._keys[purpose]).encrypt(nonce, plaintext.encode(), aad.encode())

    def decrypt(self, purpose: str, blob: bytes, aad: str) -> str:
        try:
            return AESGCM(self._keys[purpose]).decrypt(blob[:12], blob[12:], aad.encode()).decode()
        except (InvalidTag, ValueError, UnicodeError):
            raise IdentityKeyError("identity_cipher_invalid") from None

    def encrypt_phone(self, user_id: str, e164: str) -> bytes:
        return self.encrypt("phone_enc", e164, "user:" + user_id)

    def decrypt_phone(self, user_id: str, blob: bytes) -> str:
        return self.decrypt("phone_enc", blob, "user:" + user_id)


def token_hash(token: str) -> str:
    """Session/confirm tokens are 256-bit random: plain SHA-256 is enough ."""
    return hashlib.sha256(token.encode()).hexdigest()
