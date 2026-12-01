"""Server logging: application logs reach journald with level, logger and 追踪号.

Before this, the app had no logging configuration: WARNING and above went out as bare text and
INFO was dropped.  Uvicorn's own loggers and its access log are left as they are.
"""

from __future__ import annotations

import logging
import re
import sys

from .trace import TraceFilter

FORMAT = "%(levelname)s %(name)s rid=%(rid)s %(message)s"
_installed = False

# Mainland mobile numbers (optionally +86/86) not embedded in a longer digit run, and
# verification codes / session tokens written as key=value.
_PHONE = re.compile(r"(?<![\d])(?:\+?86[\s-]?)?1[3-9]\d(?:[\s-]?\d){8}(?!\d)")
_CODE = re.compile(
    r"(?i)\b(code|sms_code|captcha_answer|totp)([\"']?\s*[=:]\s*[\"']?)\d{4,8}(?!\d)"
)
_TOKEN = re.compile(
    r"(?i)\b(boban_session|boban_admin|boban_auth_client)([\"']?\s*[=:]\s*[\"']?)[\w-]{8,}"
)


def redact_personal(text: str) -> str:
    """Phone numbers -> 1xx****xxxx; code/token values removed. Safe on any log text."""
    text = _PHONE.sub("1xx****xxxx", text)
    text = _CODE.sub(r"\1\2(removed)", text)
    return _TOKEN.sub(r"\1\2(removed)", text)


class PersonalDataFilter(logging.Filter):
    """Rewrites every record's final message through ``redact_personal`` (and its traceback)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        cleaned = redact_personal(message)
        if cleaned != message:
            record.msg, record.args = cleaned, None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact_personal(record.exc_text)
        return True


class _CurrentStderr(logging.StreamHandler):
    """Writes to whatever ``sys.stderr`` is at emit time (journald under systemd).

    ``create_app`` installs this once per process; test runners swap ``sys.stderr`` per test, so
    holding the stream object from install time would write to a closed capture file.
    """

    def __init__(self):
        super().__init__(sys.stderr)

    @property
    def stream(self):
        return sys.stderr

    @stream.setter
    def stream(self, _value):
        pass


def configure_logging() -> None:
    """Install the handler once per process; safe to call from every ``create_app``.

    Called from ``create_app`` so it takes effect however the server is started (the release
    keeps the previous ``scripts/run_entertainment.py``).  Records still propagate: the server
    has no root handler (uvicorn configures only its own loggers), so nothing is printed twice,
    and test log capture keeps working.
    """
    global _installed
    if _installed:
        return
    handler = _CurrentStderr()
    handler.setFormatter(logging.Formatter(FORMAT))
    handler.addFilter(TraceFilter())
    handler.addFilter(PersonalDataFilter())
    for name in ("workbench", "boban"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
    _installed = True
