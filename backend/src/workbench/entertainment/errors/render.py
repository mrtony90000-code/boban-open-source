"""The one error exit of the 播伴AI app.

``ErrorExitMiddleware`` is the outermost user middleware.  For every HTTP request it

* adopts or creates the 追踪号 and returns it as ``X-Request-ID`` on every response;
* rewrites every error response (status >= 400) — whichever handler, middleware or framework
  default produced it — into ``{"error": {code, message, public_code, trace_id, retryable,
  action, ...}}``, keeping the old ``code`` and any sibling fields;
* replaces any message that is not plain neutral Chinese with the catalog default;
* writes one ``BOBAN_ERR {json}`` line per error and a ``BOBAN_REQ`` line for writes,
  failures and slow requests;
* turns an uncaught exception into ``500 BB-SYS-9000`` (with the trace id header) and logs the
  stack inside the same JSON line, instead of letting it reach the server's default 500.

Raw causes (exception text, upstream status, hostnames) go to the log only, redacted.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any

from . import trace
from .catalog import (
    CATEGORIES,
    PUBLIC_CODE,
    UNCAUGHT,
    Entry,
    fixed,
    lookup,
)
from .public_text import VENDOR_PATTERN
from .routes import module_for

ERR_LOG = logging.getLogger("boban.errors")
CST = timezone(timedelta(hours=8))
SLOW_MS = 2000
CAUSE_LIMIT = 2048
NOT_FOUND_MESSAGE = "没有找到要读取的内容，请刷新页面后重试。"
SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
]

# List B: technical text that must never be shown as a message.
_TECHNICAL = re.compile(
    r"[A-Za-z]+_[A-Za-z_]+|https?://|\b\d{1,3}(?:\.\d{1,3}){3}\b|HTTP ?\d{3}|Traceback|"
    r"Exception|Error:|errno",
)
_CJK = re.compile(r"[一-鿿]")
# Legacy codes that carry upstream detail (e.g. media_http_403) are normalised.
_UPSTREAM_CODE = re.compile(r"media_http_\d{3}")


def public_text(message: Any, fallback: str, user_text: tuple[str, ...] = ()) -> str:
    """Neutral Chinese sentence or the fallback (vendor list A + technical list B).

    Only the template is checked: ``user_text`` (nicknames etc. interpolated into the
    message) is removed before checking, so 「小鱼Flash」 does not replace the sentence.
    """
    if not isinstance(message, str):
        return fallback
    template = message
    for part in user_text:
        if isinstance(part, str) and part:
            template = template.replace(part, "")
    if (
        message.strip()
        and len(message) <= 300
        and _CJK.search(template)
        and not VENDOR_PATTERN.search(template)
        and not _TECHNICAL.search(template)
    ):
        return message
    return fallback


# Credential-shaped values in any notation: k=v, k: v, 'k': 'v', "k":"v", (b"k", b"v").
# Over-redaction is fine here; the log keeps class name and codes.
_SECRET_KEYS = (
    r"[\w-]*(?:secret|token|passw|api[_-]?key|private[_-]?key|access[_-]?key)[\w-]*|"
    r"authorization|proxy-authorization|x-api-key|sessionid\w*|session_id|sid_\w+|ssid_\w+|"
    r"uid_tt\w*|ttwid|passport\w*|odin_tt|ms_?token|s_v_web_id|csrf\w*|d_ticket|n_mh|"
    r"multi_sids|toutiao_sso\w*|__ac_\w+|a_bogus|x-bogus|signature|sign"
)
_SECRET = re.compile(
    r"(?i)(b?[\"']?(?:" + _SECRET_KEYS + r")[\"']?)(\s*(?:[=:]|,)\s*b?[\"']?)"
    r"(?:bearer\s+|basic\s+)?[^\s;,&\"')}\]]+"
)
# A whole Cookie header / cookie value: everything up to the closing quote or end of line.
_COOKIE = re.compile(r"(?i)(b?[\"']?(?:set-)?cookie[\"']?\s*(?:[=:]|,)\s*b?[\"']?)[^\"'\n]*")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
_BARE_KEY = re.compile(r"\b(sk|pk|ak)-[A-Za-z0-9_-]{12,}")
# Any URL-ish token with a query string (signed CDN links, rtmp, bare host[:port]/path): drop it.
_URL_QUERY = re.compile(
    r"([A-Za-z][\w+.-]*://[^\s?#\"']+|[\w.-]+\.[a-z]{2,}(?::\d+)?/[^\s?#\"']*)\?[^\s\"']*"
)


def redact(text: str, limit: int = CAUSE_LIMIT) -> str:
    from .logging_setup import redact_personal

    text = redact_personal(text)
    text = _URL_QUERY.sub(r"\1?(query removed)", text)
    text = _COOKIE.sub(r"\1(removed)", text)
    text = _BEARER.sub(r"\1 (removed)", text)
    text = _BARE_KEY.sub(r"\1-(removed)", text)
    text = _SECRET.sub(r"\1\2(removed)", text)
    return text[:limit]


def redact_cause(error: BaseException) -> str:
    """Class name and text of an exception and its *visible* chain (honours ``from None``)."""
    parts, seen, current = [], set(), error
    while current is not None and id(current) not in seen and len(parts) < 4:
        seen.add(id(current))
        text = str(current)
        parts.append(type(current).__name__ + (": " + text if text else ""))
        if current.__cause__ is not None:
            current = current.__cause__
        elif not current.__suppress_context__:
            current = current.__context__
        else:
            break
    return redact(" <- ".join(parts))


def validation_fields(error) -> str:
    """Field paths and error types only: the rejected input may be user text or a Cookie."""
    try:
        issues = error.errors()
    except Exception:  # noqa: BLE001
        return type(error).__name__
    return (
        type(error).__name__
        + " "
        + ",".join(
            ".".join(str(part) for part in issue.get("loc", ())) + ":" + str(issue.get("type"))
            for issue in issues[:10]
        )
    )


def _private_path(scope) -> bool:
    """The streamer's own platform connection: never log exception text there."""
    path = scope.get("path", "")
    return "/connections/douyin" in path or path.startswith("/extension/")


def note_cause(request_or_scope, error: BaseException, *, chain: bool = True) -> None:
    """Remember why this request failed, for the BOBAN_ERR line (never for the response)."""
    from pydantic import ValidationError

    scope = getattr(request_or_scope, "scope", request_or_scope)
    if isinstance(error, ValidationError):
        cause = validation_fields(error)
    elif not chain or _private_path(scope):
        cause = type(error).__name__
    else:
        cause = redact_cause(error)
    code = getattr(error, "code", None)
    if isinstance(code, str):
        cause += f" code={code}"
    state = scope.setdefault("state", {})
    state["boban_error_cause"] = cause
    user_text = getattr(error, "user_text", ())
    if user_text:
        state["boban_user_text"] = tuple(user_text)


def short_hash(prefix: str, value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return prefix + ":" + hashlib.sha256(value.encode()).hexdigest()[:8]


def _state(scope) -> dict:
    state = scope.setdefault("state", {})
    return state if isinstance(state, dict) else {}


def _owner(scope) -> str | None:
    return short_hash("o", _state(scope).get("owner"))


def _account(scope) -> str | None:
    params = scope.get("path_params") or {}
    return short_hash("a", params.get("key") or params.get("account_id"))


def _route(scope) -> str:
    route = scope.get("route")
    return getattr(route, "path", None) or "(unrouted)"


def log_error(
    entry: Entry,
    *,
    trace_id: str,
    status: int | None,
    kind: str,
    scope: dict | None = None,
    legacy: str | None = None,
    cause: str | None = None,
    orig_message: str | None = None,
    stack: str | None = None,
    elapsed_ms: int | None = None,
    origin_trace_id: str | None = None,
    extra: dict | None = None,
) -> None:
    line = {
        "rid": trace_id,
        "code": entry.public_code,
        "legacy": legacy if legacy is not None else entry.legacy,
        "status": status,
        "kind": kind,
    }
    if scope is not None:
        line.update(
            method=scope.get("method"),
            route=_route(scope),
            owner=_owner(scope),
            account=_account(scope),
        )
    line.update(
        ms=elapsed_ms,
        cause=cause,
        orig_message=redact(orig_message) if orig_message else None,
        origin_rid=origin_trace_id,
        unregistered=not entry.registered or None,
        ts=datetime.now(CST).isoformat(timespec="milliseconds"),
    )
    if extra:
        line.update(extra)
    if stack:
        # Keep the innermost frames (the end of the traceback), escaped inside this one line.
        line["stack"] = redact(stack, limit=len(stack) + 1)[-8192:]
    level = (
        logging.ERROR
        if entry.category == 9
        else logging.WARNING
        if entry.category in (5, 6) or not entry.registered
        else logging.INFO
    )
    payload = json.dumps(
        {k: v for k, v in line.items() if v is not None},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    ERR_LOG.log(level, "BOBAN_ERR %s", payload, extra={"rid": trace_id})


def error_fields(entry: Entry, message: str, trace_id: str) -> dict:
    return {
        "message": message,
        "public_code": entry.public_code,
        "trace_id": trace_id,
        "retryable": entry.retryable,
        "action": entry.action,
    }


def failure_payload(
    module: str, legacy: str, *, status: int = 409, message: str | None = None, cause=None
) -> dict:
    """Background-failure object: new trace id, logged once."""
    entry = lookup(module, legacy, status)
    trace_id = trace.new_trace_id()
    text = public_text(message, entry.default_message)
    log_error(
        entry,
        trace_id=trace_id,
        status=None,
        kind="job",
        legacy=legacy,
        cause=redact_cause(cause) if isinstance(cause, BaseException) else cause,
        origin_trace_id=trace.current(),
    )
    return {
        **error_fields(entry, text, trace_id),
        "at": datetime.now(CST).isoformat(timespec="seconds"),
    }


def stream_error_fields(module: str, legacy: Any, message: Any) -> dict:
    """Error fields for an ``event: error`` inside a 200 stream (assistant SSE)."""
    legacy = legacy if isinstance(legacy, str) else "stream_error"
    entry = lookup(module, legacy, 409)
    trace_id = trace.current() or trace.new_trace_id()
    text = public_text(message, entry.default_message)
    log_error(
        entry,
        trace_id=trace_id,
        status=200,
        kind="sse",
        legacy=legacy,
        orig_message=message if isinstance(message, str) and message != text else None,
    )
    return error_fields(entry, text, trace_id)


def _legacy_from(status: int, body: Any) -> tuple[dict, dict, str]:
    """(whole payload, error object, legacy code) for any error body shape."""
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        error = dict(body["error"])
        code = error.get("code")
        return dict(body), error, code if isinstance(code, str) else "unknown"
    if isinstance(body, dict) and isinstance(body.get("error"), str):
        payload = {k: v for k, v in body.items() if k != "error"}
        return payload, {"code": body["error"]}, body["error"]
    legacy = {
        401: "session_required",
        404: "not_found",
        405: "method_not_allowed",
        413: "body_too_large",
        500: "internal_error",
    }.get(status, "http_error")
    return {}, {"code": legacy}, legacy


def render_error_body(scope: dict, status: int, raw: bytes, content_type: str) -> bytes:
    trace_id = _state(scope).get("trace_id") or trace.new_trace_id()
    body: Any = None
    if "json" in content_type:
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            body = None
    payload, error, legacy = _legacy_from(status, body)
    original_legacy = legacy
    if _UPSTREAM_CODE.fullmatch(legacy):
        legacy = "media_unavailable"
    explicit = error.get("public_code")
    module = module_for(scope)
    entry = (
        fixed(explicit, legacy)
        if isinstance(explicit, str) and PUBLIC_CODE.fullmatch(explicit)
        else lookup(module, legacy, status)
    )
    state = _state(scope)
    default = (
        NOT_FOUND_MESSAGE if status == 404 and legacy == "not_found" else entry.default_message
    )
    message = public_text(error.get("message"), default, state.get("boban_user_text", ()))
    original_message = error.get("message")
    error.update(code=legacy, **error_fields(entry, message, trace_id))
    payload["error"] = error
    cause = state.get("boban_error_cause")
    if original_legacy != legacy:
        cause = f"legacy={original_legacy} " + (cause or "")
    state["boban_error_logged"] = True
    log_error(
        entry,
        trace_id=trace_id,
        status=status,
        kind="http",
        scope=scope,
        legacy=legacy,
        cause=cause,
        orig_message=original_message if original_message != message else None,
        elapsed_ms=int((time.monotonic() - state.get("boban_started", time.monotonic())) * 1000),
    )
    return json.dumps(payload, ensure_ascii=False).encode()


def _cause_and_stack(scope: dict, error: BaseException) -> tuple[str, str]:
    """Redacted cause and stack; on private connection paths only class name and frames."""
    if _private_path(scope):
        frames = "".join(traceback.format_tb(error.__traceback__))
        return type(error).__name__, frames + type(error).__name__
    return redact_cause(error), "".join(traceback.format_exception(error))


def uncaught_body(scope: dict, error: BaseException) -> bytes:
    state = _state(scope)
    trace_id = state.get("trace_id") or trace.new_trace_id()
    entry = fixed(UNCAUGHT, "internal_error")
    state["boban_error_logged"] = True
    cause, stack = _cause_and_stack(scope, error)
    log_error(
        entry,
        trace_id=trace_id,
        status=500,
        kind="http",
        scope=scope,
        legacy="internal_error",
        cause=cause,
        stack=stack,
        elapsed_ms=int((time.monotonic() - state.get("boban_started", time.monotonic())) * 1000),
    )
    error_obj = {"code": "internal_error", **error_fields(entry, CATEGORIES[9][2], trace_id)}
    return json.dumps({"error": error_obj}, ensure_ascii=False).encode()


_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
REQ_LOG = logging.getLogger("boban.requests")


class ErrorExitMiddleware:
    """Outermost ASGI middleware; see the module docstring."""

    def __init__(self, app, access_log: bool = True):
        self.app = app
        self.access_log = access_log

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        incoming = None
        for name, value in scope.get("headers", []):
            if name == b"x-request-id":
                incoming = value.decode("latin-1")
                break
        trace_id = trace.adopt(incoming)
        state = _state(scope)
        state["trace_id"] = trace_id
        state["boban_started"] = time.monotonic()
        token = trace.bind(trace_id)
        rid_header = (b"x-request-id", trace_id.encode())
        started = False
        held: dict | None = None
        parts: list[bytes] = []
        status_seen = 0

        async def emit_start(message):
            nonlocal started
            started = True
            await send(message)

        async def wrapped(message):
            nonlocal held, status_seen
            if message["type"] == "http.response.start":
                status_seen = message["status"]
                headers = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"
                ]
                headers.append(rid_header)
                message = {**message, "headers": headers}
                ctype = dict((k.lower(), v) for k, v in headers).get(b"content-type", b"")
                if status_seen >= 400 and not ctype.startswith(
                    (b"text/event-stream", b"text/html", b"audio/", b"video/", b"image/")
                ):
                    held = message
                    return
                await emit_start(message)
                return
            if message["type"] == "http.response.body" and held is not None:
                parts.append(message.get("body", b""))
                if message.get("more_body", False):
                    return
                ctype = dict((k.lower(), v) for k, v in held["headers"]).get(b"content-type", b"")
                body = render_error_body(
                    scope, held["status"], b"".join(parts), ctype.decode("latin-1")
                )
                headers = [
                    (k, v)
                    for k, v in held["headers"]
                    if k.lower() not in (b"content-length", b"content-type")
                ]
                headers += [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ]
                start = {**held, "headers": headers}
                held = None
                await emit_start(start)
                await send({"type": "http.response.body", "body": body, "more_body": False})
                return
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        except Exception as error:  # noqa: BLE001 - this is the last line of defence
            if started:
                # Streaming already began: only log, then close.
                if not state.get("boban_error_logged"):
                    # Starlette re-wraps a handled exception raised after the response started
                    # ("Caught handled exception, but response already started"): look inside.
                    original = error
                    while original.__cause__ is not None and type(original) is RuntimeError:
                        original = original.__cause__
                    legacy = getattr(original, "code", None)
                    if type(original).__name__ == "WorkspaceResetError" and isinstance(legacy, str):
                        # The workspace was reset mid-stream: expected, not an internal fault.
                        entry, cause, stack = lookup("SYS", legacy, 409), redact_cause(error), None
                    else:
                        legacy = "stream_interrupted"
                        entry = fixed(UNCAUGHT, legacy)
                        cause, stack = _cause_and_stack(scope, error)
                    log_error(
                        entry,
                        trace_id=trace_id,
                        status=status_seen,
                        kind="http",
                        scope=scope,
                        legacy=legacy,
                        cause=cause,
                        stack=stack,
                    )
                return
            status_seen = 500
            body = uncaught_body(scope, error)
            await send(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                        (b"cache-control", b"no-store"),
                        *SECURITY_HEADERS,
                        rid_header,
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body, "more_body": False})
        finally:
            trace.reset(token)
            if self.access_log:
                elapsed = int((time.monotonic() - state["boban_started"]) * 1000)
                slow = elapsed > SLOW_MS and not state.get("boban_stream")  # held open on purpose
                if scope.get("method") in _WRITE_METHODS or status_seen >= 400 or slow:
                    REQ_LOG.info(
                        "BOBAN_REQ %s",
                        json.dumps(
                            {
                                "rid": trace_id,
                                "status": status_seen,
                                "ms": elapsed,
                                "method": scope.get("method"),
                                "route": _route(scope),
                            },
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        extra={"rid": trace_id},
                    )
