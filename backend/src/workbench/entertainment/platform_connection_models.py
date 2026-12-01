"""Strict, secret-safe browser connection protocol. No runtime identity claims."""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .brand import brand

PROTOCOL = "boban-open-connect/1"
EXTENSION_VERSION = "1.0.0"
ExtensionVersion = Literal["1.0.0"]
INGEST_PATH = "/extension/v1/douyin/ingest"
CAPTURE_URL = "https://creator.douyin.com/"
SCOPE_VERSION = "creator-session-identity-v2"
# The consent text on the helper's confirmation page (extensions/boban-douyin/confirm.html).
# It names every use and every recipient of the login. Change this version whenever that
# text changes: a login saved under another version is never used.
CONSENT_VERSION = "open-connect-data-and-live-v1"
CREATOR_DATA_CONSENTS = {CONSENT_VERSION: "confirmation_page"}
OPERATION = "creator_identity_v1"
HANDLE_CONFLICT_MESSAGE = brand("页面抖音号与当前记录不一致，请切换官网账号或更新播伴AI里的账号资料。")
MAX_COOKIE = 16 * 1024
PENDING = ("awaiting_confirmation", "validating")


class ConnectionError(ValueError):
    def __init__(self, code="connection_invalid_request", status=400):
        self.code, self.status = code, status
        self.message = (
            HANDLE_CONFLICT_MESSAGE
            if code == "connection_handle_conflict"
            else (
                "当前验证方式无法确认账号归属，重复操作不会解决；"
                "请继续使用公开资料分析，等待连接功能完善。"
            )
            if code == "connection_identity_unavailable"
            else "连接验证暂未完成，请查看状态后重试。"
        )
        super().__init__(code)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class CreateAttempt(StrictModel):
    expected_account_revision: int = Field(ge=1)
    expected_fence_revision: int | None = Field(ge=0)
    extension_version: ExtensionVersion | None = None


class CancelAttempt(StrictModel):
    expected_fence_revision: int = Field(ge=0)


class Disconnect(StrictModel):
    expected_connection_id: str | None = Field(max_length=64)
    expected_fence_revision: int | None = Field(ge=0)
    expected_credential_revision: int | None = Field(ge=0)


class Preview(StrictModel):
    nickname: str | None = Field(max_length=128)
    handle: str | None = Field(max_length=128)
    profile_url: str | None = Field(max_length=512)

    @field_validator("nickname", "handle", "profile_url")
    @classmethod
    def safe_text(cls, value):
        if value is not None and (
            not value.strip() or any(unicodedata.category(c) == "Cc" for c in value)
        ):
            raise ValueError("invalid_preview")
        return value

    @field_validator("profile_url")
    @classmethod
    def safe_url(cls, value):
        if value is None:
            return value
        parsed = urlsplit(value)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("invalid_preview")
        if value == CAPTURE_URL:
            return value
        if not re.fullmatch(r"https://www\.douyin\.com/user/[A-Za-z0-9_-]{1,200}/?", value):
            raise ValueError("invalid_preview")
        return value


class Ingest(StrictModel):
    protocol: Literal[PROTOCOL]
    extension_version: ExtensionVersion
    scope_version: Literal[SCOPE_VERSION]
    consent_version: Literal[CONSENT_VERSION]
    attempt_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    capability: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$", repr=False)
    preview: Preview | None
    cookie: str = Field(min_length=1, max_length=MAX_COOKIE, repr=False)

    @field_validator("cookie")
    @classmethod
    def valid_cookie(cls, value):
        if len(value.encode("utf-8")) > MAX_COOKIE or any(
            unicodedata.category(c) == "Cc" for c in value
        ):
            raise ValueError("invalid_cookie")
        parts = value.split("; ")
        if len(parts) > 64:
            raise ValueError("invalid_cookie")
        for part in parts:
            name, sep, val = part.partition("=")
            if (
                not sep
                or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
                or ";" in val
                or len((name + val).encode("utf-8")) > 4096
            ):
                raise ValueError("invalid_cookie")
        return value


def scope(purpose="connect_verified"):
    return dict(
        purpose=purpose,
        version=SCOPE_VERSION,
        consent_version=CONSENT_VERSION,
        capture_url=CAPTURE_URL,
        cookie_policy="url_matching_set_v1",
        operation=OPERATION,
    )


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate_key")
            result[key] = value
        return result

    try:
        return json.loads(
            raw.decode("utf-8") if isinstance(raw, bytes) else raw,
            object_pairs_hook=pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("constant")),
        )
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ConnectionError() from None


def visible_handle_conflict(recorded, observed):
    return (
        isinstance(recorded, str)
        and isinstance(observed, str)
        and bool(recorded.strip())
        and bool(observed.strip())
        and recorded.strip() != observed.strip()
    )
