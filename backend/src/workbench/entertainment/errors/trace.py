"""追踪号 (trace id): 12 upper-case hex digits; the page shows the first 6.

The browser generates one per request and sends it as ``X-Request-ID``; the server adopts it
only when it matches exactly, otherwise makes its own.  The current id lives in a contextvar
(for log lines) and in ``scope["state"]`` (for the outermost error handler).
"""

from __future__ import annotations

import contextvars
import logging
import re
import secrets

TRACE_HEADER = "x-request-id"
TRACE_FORMAT = re.compile(r"[0-9A-F]{12}")
_current: contextvars.ContextVar[str | None] = contextvars.ContextVar("boban_trace", default=None)


def new_trace_id() -> str:
    return secrets.token_hex(6).upper()


def adopt(value: str | None) -> str:
    return value if isinstance(value, str) and TRACE_FORMAT.fullmatch(value) else new_trace_id()


def current() -> str | None:
    return _current.get()


def bind(trace_id: str | None) -> contextvars.Token:
    return _current.set(trace_id)


def reset(token: contextvars.Token) -> None:
    _current.reset(token)


class TraceFilter(logging.Filter):
    """Adds ``rid`` (current trace id or ``-``) to every record for the log format."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "rid"):
            record.rid = _current.get() or "-"
        return True
