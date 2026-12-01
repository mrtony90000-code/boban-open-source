"""HTTPS operation registry and bounded, non-redirecting provider transport."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock
from uuid import NAMESPACE_URL, uuid5

import httpx

from .credentials import Credential
from .models import CallRequest, ExecutionDenied, OperationLimit
from .usage_log import record as record_usage

_provider_io = ContextVar("workbench_provider_io", default=False)


_factory_lock = Lock()


def _install_record_sanitizer():
    # A factory sees records from later lazy-created child loggers too. Install once and keep
    # task-local selection in ContextVar; never restore process-wide logging state per request.
    with _factory_lock:
        previous = logging.getLogRecordFactory()
        if getattr(previous, "_workbench_provider_sanitizer", False):
            return

        def factory(*args, **kwargs):
            record = previous(*args, **kwargs)
            if _provider_io.get() and (
                record.name == "httpx"
                or record.name == "httpcore"
                or record.name.startswith("httpcore.")
            ):
                record.msg = "Provider transport details withheld; use the scoped call ledger"
                record.args = ()
                record.exc_info = None
                record.exc_text = None
                record.stack_info = None
            return record

        factory._workbench_provider_sanitizer = True
        logging.setLogRecordFactory(factory)


@contextmanager
def quiet_provider_http():
    _install_record_sanitizer()
    token = _provider_io.set(True)
    try:
        yield
    finally:
        _provider_io.reset(token)


@dataclass(frozen=True)
class Endpoint:
    provider: str
    operation: str
    host: str
    path: str
    method: str
    credential_header: str | None = None
    bearer: bool = False
    websocket: bool = False

    @property
    def url(self):
        return "https://" + self.host + self.path


class EndpointRegistry:
    """Code-owned exact paths, never URLs supplied in a run manifest or external payload."""

    def __init__(self):
        self._items = {
            ("deepseek", "chat.completions"): Endpoint(
                "deepseek",
                "chat.completions",
                "api.deepseek.com",
                "/chat/completions",
                "POST",
                "Authorization",
                True,
            ),
            ("doubao", "asr.flash"): Endpoint(
                "doubao",
                "asr.flash",
                "openspeech.bytedance.com",
                "/api/v3/auc/bigmodel/recognize/flash",
                "POST",
                "X-Api-Key",
            ),
            ("doubao", "asr.stream"): Endpoint(
                "doubao",
                "asr.stream",
                "openspeech.bytedance.com",
                "/api/v3/sauc/bigmodel_async",
                "WS",
                "X-Api-Key",
                websocket=True,
            ),
        }

    def resolve(self, provider: str, operation: str) -> Endpoint:
        try:
            return self._items[(provider, operation)]
        except KeyError:
            raise ExecutionDenied("endpoint_unregistered") from None


@dataclass(frozen=True)
class RawResponse:
    status: int
    body: bytes = field(repr=False)
    headers: dict[str, str] = field(repr=False)

    def json(self):
        try:
            return json.loads(self.body)
        except (ValueError, UnicodeError):
            raise ExecutionDenied("provider_json_invalid") from None


class GuardedTransport:
    # ``send(on_chunk=…)`` hands each raw response chunk on as it arrives (the
    # whole body is still returned, under the same limits).
    supports_chunks = True
    SAFE_HEADERS = {
        "content-type",
        "retry-after",
        "x-request-id",
        "x-tt-logid",
        "x-api-status-code",
    }

    def __init__(
        self,
        registry: EndpointRegistry,
        *,
        mode: str,
        fixture_transport: httpx.AsyncBaseTransport | None = None,
    ):
        if mode not in ("fixture", "real"):
            raise ExecutionDenied("transport_mode_invalid")
        if mode == "real" and fixture_transport is not None:
            raise ExecutionDenied("real_transport_override")
        if mode == "fixture" and not isinstance(fixture_transport, httpx.MockTransport):
            raise ExecutionDenied("fixture_requires_mock_transport")
        self.registry, self.mode, self.fixture_transport = registry, mode, fixture_transport

    def preflight(self, request: CallRequest, limit: OperationLimit):
        request.validate(limit)
        endpoint = self.registry.resolve(request.provider, request.operation)
        if endpoint.credential_header is None:
            raise ExecutionDenied("provider_auth_schema_unregistered")
        if endpoint.method == "GET" and request.body:
            raise ExecutionDenied("get_request_body_forbidden")
        if endpoint.websocket:
            from .streaming_transport import request_audio

            request_audio(request)
            if self.mode != "real":
                raise ExecutionDenied("asr_stream_fixture_transport_required")
        return endpoint

    async def send(
        self,
        request: CallRequest,
        credential: Credential,
        limit: OperationLimit,
        *,
        remaining: Callable[[], float],
        attempt_id: str,
        on_chunk: Callable[[bytes], None] | None = None,
    ) -> RawResponse:
        endpoint = self.preflight(request, limit)
        seconds = min(float(limit.timeout_seconds), remaining())
        if seconds <= 0:
            raise ExecutionDenied("run_deadline")
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Content-Type": "application/json",
            endpoint.credential_header: ("Bearer " if endpoint.bearer else "") + credential.value,
        }
        headers.update(dict(request.headers))
        if request.provider == "doubao":
            headers["X-Api-Request-Id"] = str(uuid5(NAMESPACE_URL, "boban:" + attempt_id))

        async def perform():
            if endpoint.websocket:
                from .streaming_transport import send_doubao_stream

                return await send_doubao_stream(
                    request, headers, limit, remaining=remaining, seconds=seconds,
                    on_update=getattr(self, "stream_update", None),
                )
            async with httpx.AsyncClient(
                transport=self.fixture_transport,
                trust_env=False,
                follow_redirects=False,
                verify=True,
                timeout=httpx.Timeout(seconds),
            ) as client:
                async with client.stream(
                    endpoint.method,
                    endpoint.url,
                    headers=headers,
                    content=request.body,
                ) as response:
                    if 300 <= response.status_code < 400:
                        raise ExecutionDenied("provider_redirect_rejected")
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise ExecutionDenied("compressed_response_unsupported")
                    if response.headers.get("content-length"):
                        try:
                            size = int(response.headers["content-length"])
                        except ValueError:
                            raise ExecutionDenied("response_length_invalid") from None
                        if size < 0 or size > limit.max_response_bytes:
                            raise ExecutionDenied("response_size_limit")
                    chunks, size = [], 0
                    async for chunk in response.aiter_raw():
                        if remaining() <= 0:
                            raise ExecutionDenied("run_deadline")
                        size += len(chunk)
                        if size > limit.max_response_bytes:
                            raise ExecutionDenied("response_size_limit")
                        chunks.append(chunk)
                        if on_chunk is not None:
                            on_chunk(chunk)
                    safe = {
                        key: value
                        for key, value in response.headers.items()
                        if key in self.SAFE_HEADERS and len(value) <= 512
                    }
                    return RawResponse(response.status_code, b"".join(chunks), safe)

        outcome = "unexpected"
        try:
            with quiet_provider_http():
                result = await asyncio.wait_for(perform(), timeout=seconds)
            outcome = getattr(result, "status", "ok")
            return result
        except (TimeoutError, httpx.TimeoutException):
            outcome = "transport_timeout"
            raise ExecutionDenied("transport_timeout") from None
        except httpx.HTTPError:
            outcome = "transport_error"
            # Exception strings commonly contain URLs; expose only a stable code.
            raise ExecutionDenied("transport_error") from None
        except ExecutionDenied as error:
            outcome = error.code
            raise
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            if self.mode == "real":
                record_usage(request.provider, request.operation, outcome)
