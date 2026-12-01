"""Front-end failure reports.

The web client reports failures that never reach the server on their own — a page chunk that
did not load, a render crash, the boot page's "页面没有加载出来" — so they show up in the same
``BOBAN_ERR`` log as server errors (``kind=client``) and ``error_log`` can count them by code.

Only bounded, code-owned fields are accepted; free text is redacted and cut short. Nothing a
viewer typed is sent. The body is at most ``MAX_BYTES``; a malformed or oversized body is
dropped without a log line (so it cannot flood the log around the rate limit). Each device may
report at most ``PER_MINUTE`` lines a minute. A code the catalog does not know is logged as
``BB-SYS-8000`` with the reported code alongside, never at a higher level. The answer is always
204, so the client never retries.
"""

from __future__ import annotations

import re
import time
from collections import defaultdict, deque

from fastapi import Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors.catalog import RESERVED, entries, fixed
from .errors.render import log_error, redact

PER_MINUTE = 30
MAX_BYTES = 16 * 1024
MAX_DEVICES = 2000
FALLBACK = "BB-SYS-8000"
_CODE = r"^BB-[A-Z]{3}-\d{4}$"
_TRACE = r"^[A-Fa-f0-9]{6,32}$"
_LEGACY = r"^[a-z][a-z0-9_]{0,63}$"


class ClientReport(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: str = Field(pattern=_CODE)
    trace_id: str = Field(pattern=_TRACE)
    legacy: str | None = Field(default=None, pattern=_LEGACY)
    page: str | None = Field(default=None, max_length=40)
    asset: str | None = Field(default=None, max_length=160)
    message: str | None = Field(default=None, max_length=400)
    at: str | None = Field(default=None, max_length=40)


class ClientReports(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reports: list[ClientReport] = Field(max_length=10)


def _clean(value: str | None, limit: int) -> str | None:
    if not value:
        return None
    return redact(re.sub(r"\s+", " ", value), limit=limit) or None


def _known_codes() -> frozenset:
    return frozenset({row["public_code"] for row in entries()} | set(RESERVED))


def install_routes(app) -> None:
    recent: dict[str, deque] = defaultdict(deque)
    known = _known_codes()

    def allowed(owner: str) -> bool:
        now = time.monotonic()
        if len(recent) > MAX_DEVICES:  # forget quiet devices so the table stays small
            for key in [k for k, v in recent.items() if not v or now - v[-1] > 60]:
                del recent[key]
        seen = recent[owner or "-"]
        while seen and now - seen[0] > 60:
            seen.popleft()
        if len(seen) >= PER_MINUTE:
            return False
        seen.append(now)
        return True

    @app.post("/api/entertainment/client-errors", status_code=204)
    async def client_errors(request: Request):
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_BYTES:
            return Response(status_code=204)
        raw = await request.body()
        try:
            if len(raw) > MAX_BYTES:
                raise ValueError("too large")
            body = ClientReports.model_validate_json(raw)
        except (ValueError, ValidationError):
            return Response(status_code=204)
        owner = getattr(request.state, "owner", None) or ""
        agent = _clean(request.headers.get("user-agent"), 160)
        for report in body.reports:
            if not allowed(owner):
                break
            registered = report.code in known
            log_error(
                fixed(report.code if registered else FALLBACK, report.legacy or ""),
                trace_id=report.trace_id.upper(),
                status=None,
                kind="client",
                scope=request.scope,
                orig_message=_clean(report.message, 200),
                extra={
                    "client_page": _clean(report.page, 40),
                    "client_asset": _clean(report.asset, 160),
                    "client_at": _clean(report.at, 40),
                    "ua": agent,
                    "client_code": None if registered else report.code,
                },
            )
        return Response(status_code=204)
