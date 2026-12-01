"""Read service keys from an environment variable or one owner-only file."""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .models import ExecutionDenied

SECRET_ROOT_ENV = "BOBAN_SECRET_ROOT"
DEFAULT_SECRET_ROOT = Path.home() / ".config" / "boban"


@dataclass(frozen=True)
class Credential:
    value: str = field(repr=False)
    environment_name: str

    def __repr__(self):
        return "Credential([REDACTED])"


def secure_file(path: Path, *, max_bytes: int = 16384) -> bytes:
    """Bounded nonblocking O_NOFOLLOW open; validate fd before reading regular files."""
    try:
        if not path.is_absolute() or path != path.resolve(strict=False):
            raise ExecutionDenied("credential_path_unsafe")
    except ExecutionDenied:
        raise
    except (OSError, ValueError, RuntimeError):
        raise ExecutionDenied("credential_path_unsafe") from None
    try:
        parent = path.parent.stat()
        if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) & 0o077:
            raise ExecutionDenied("credential_directory_permissions")
        # A FIFO/device must never block before the fd type can be rejected.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise ExecutionDenied("credential_missing") from None
    except OSError:
        raise ExecutionDenied("credential_unreadable") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ExecutionDenied("credential_file_unsafe")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise ExecutionDenied("credential_file_permissions")
        if info.st_size > max_bytes:
            raise ExecutionDenied("credential_size_limit")
        value = os.read(fd, max_bytes + 1)
        if len(value) > max_bytes:
            raise ExecutionDenied("credential_size_limit")
        return value
    except OSError:
        raise ExecutionDenied("credential_unreadable") from None
    finally:
        try:
            os.close(fd)
        except OSError:
            raise ExecutionDenied("credential_unreadable") from None


def key_text(raw: bytes) -> str:
    try:
        value = raw.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError:
        raise ExecutionDenied("credential_format") from None
    if (
        len(raw) > 16384
        or not value
        or value != value.strip()
        or any(char in value for char in ("\n", "\r", "\0"))
    ):
        raise ExecutionDenied("credential_format")
    return value


class CredentialLoader:
    """The environment variable first, else the named file (0600, in a 0700 folder)."""

    NAMES = {
        "deepseek": ("DEEPSEEK_API_KEY", "deepseek-api-key"),
        "tikhub": ("TIKHUB_API_KEY", "tikhub-api-key"),
        "doubao": ("DOUBAO_API_KEY", "doubao-api-key"),
        "tencent-id": ("TENCENT_SECRET_ID", "tencent-secret-id"),
        "tencent-key": ("TENCENT_SECRET_KEY", "tencent-secret-key"),
    }

    def __init__(self, environment: Mapping[str, str] | None = None):
        self.environment = os.environ if environment is None else environment

    def load(self, provider: str, *, mode: str = "real") -> Credential:
        if provider not in self.NAMES or mode != "real":
            raise ExecutionDenied("credential_provider_unknown")
        variable, filename = self.NAMES[provider]
        configured = self.environment.get(variable)
        if configured:
            return Credential(key_text(configured.encode()), variable)
        root = Path(self.environment.get(SECRET_ROOT_ENV) or DEFAULT_SECRET_ROOT)
        return Credential(key_text(secure_file(root / filename)), variable)


def project_credentials(environment: Mapping[str, str] | None = None) -> CredentialLoader:
    return CredentialLoader(environment)
