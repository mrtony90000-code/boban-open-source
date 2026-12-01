"""Streamed DeepSeek chat for the assistant.

Same endpoint, model, credential loading and usage line as the rest of the product
(``execution.transport``): code-owned URL, no redirects, no proxy env, provider HTTP logs
withheld, the key only in the Authorization header, one ``boban_provider_call`` line per
real outbound call. The body is streamed (SSE) so the page can show the answer as it comes.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable

import httpx

from workbench.execution.transport import EndpointRegistry, quiet_provider_http
from workbench.execution.usage_log import record as record_usage

from .assistant import MODEL, AssistantError

OPERATION = "chat.completions"
USAGE_OPERATION = "chat.completions.assistant"
MAX_RESPONSE_BYTES = 2_000_000
MAX_REQUEST_BYTES = 400_000


def request_body(messages, max_tokens, tools=None, tool_choice=None):
    body = {
        "model": MODEL,
        "thinking": {"type": "disabled"},
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": messages,
    }
    if tools:
        body["tools"] = tools
        if tool_choice:
            body["tool_choice"] = tool_choice
    return body


MAX_TOOL_CALLS = 4
MAX_TOOL_ARGUMENT_CHARS = 8000


class AssistantEngine:
    """``stream(messages, max_tokens=, timeout=, tools=)`` yields {"delta": str} then one
    {"done": …}. With tools, a round that ends in tool calls reports them in ``done`` as
    ``tool_calls`` ([{id, name, arguments}]); the caller runs them and calls again."""

    def __init__(
        self,
        *,
        credential_loader: Callable | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        record_real_usage: bool = True,
    ):
        self.credential_loader = credential_loader
        self.transport = transport  # httpx.MockTransport in tests only
        self.record_real_usage = record_real_usage and transport is None
        self.endpoint = EndpointRegistry().resolve("deepseek", OPERATION)

    def _credential(self):
        if self.credential_loader:
            return self.credential_loader()
        from workbench.execution.credentials import project_credentials

        return project_credentials().load("deepseek", mode="real")

    async def stream(
        self, messages, *, max_tokens, timeout, tools=None, tool_choice=None
    ) -> AsyncIterator[dict]:
        body = json.dumps(
            request_body(messages, max_tokens, tools, tool_choice),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        if len(body) > MAX_REQUEST_BYTES:
            raise AssistantError("assistant_text_too_long", status=422)
        credential = self._credential()
        headers = {
            "Accept": "text/event-stream",
            "Accept-Encoding": "identity",
            "Content-Type": "application/json",
            self.endpoint.credential_header: "Bearer " + credential.value,
        }
        started = time.monotonic()
        deadline = started + timeout
        outcome = "unexpected"
        sent = False
        finish, usage, size = None, None, 0
        calls = {}  # index -> {"id", "name", "arguments"}
        try:
            with quiet_provider_http():
                async with httpx.AsyncClient(
                    transport=self.transport,
                    trust_env=False,
                    follow_redirects=False,
                    verify=True,
                    timeout=httpx.Timeout(timeout, read=min(60.0, float(timeout))),
                ) as client:
                    # No asyncio.timeout around a yielding block: a deadline is checked per
                    # line, and httpx bounds connect/read stalls.
                    sent = True
                    async with client.stream(
                        "POST", self.endpoint.url, headers=headers, content=body
                    ) as response:
                        outcome = response.status_code
                        if response.status_code != 200:
                            await response.aread()
                            raise AssistantError("assistant_model_failed", status=502)
                        if (
                            response.headers.get("content-encoding", "identity").lower()
                            != "identity"
                        ):
                            raise AssistantError("assistant_model_failed", status=502)
                        async for line in response.aiter_lines():
                            if time.monotonic() > deadline:
                                raise TimeoutError
                            size += len(line) + 1
                            if size > MAX_RESPONSE_BYTES:
                                raise AssistantError("assistant_model_failed", status=502)
                            line = line.strip()
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data)
                            except ValueError:
                                continue
                            if isinstance(chunk.get("usage"), dict):
                                usage = {
                                    k: v
                                    for k, v in chunk["usage"].items()
                                    if type(v) is int
                                    and k
                                    in (
                                        "prompt_tokens",
                                        "completion_tokens",
                                        "total_tokens",
                                        "prompt_cache_hit_tokens",
                                        "prompt_cache_miss_tokens",
                                    )
                                }
                            for choice in chunk.get("choices") or []:
                                delta = choice.get("delta") or {}
                                content = delta.get("content")
                                if isinstance(content, str) and content:
                                    yield {"delta": content}
                                for part in delta.get("tool_calls") or []:
                                    _merge_call(calls, part)
                                if choice.get("finish_reason"):
                                    finish = choice["finish_reason"]
            done = {
                "done": True,
                "finish_reason": finish,
                "usage": usage,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
            if calls:
                done["tool_calls"] = [calls[i] for i in sorted(calls) if calls[i]["name"]][
                    :MAX_TOOL_CALLS
                ]
            yield done
        except AssistantError as error:
            error.sent = sent
            raise
        except (TimeoutError, httpx.TimeoutException):
            outcome = "transport_timeout"
            error = AssistantError("assistant_model_timeout", status=504)
            error.sent = sent
            raise error from None
        except httpx.HTTPError:
            outcome = "transport_error"
            # Exception strings may carry URLs; expose only a stable code.
            error = AssistantError("assistant_model_failed", status=502)
            error.sent = sent
            raise error from None
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            if self.record_real_usage and sent:
                record_usage("deepseek", USAGE_OPERATION, outcome)


def _merge_call(calls, part):
    """Fold one streamed tool-call fragment into ``calls`` (bounded)."""
    if not isinstance(part, dict):
        return
    index = part.get("index")
    if type(index) is not int or index < 0 or index >= MAX_TOOL_CALLS:
        return
    slot = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
    if isinstance(part.get("id"), str) and part["id"]:
        slot["id"] = part["id"][:80]
    function = part.get("function") or {}
    if isinstance(function.get("name"), str) and function["name"]:
        slot["name"] = function["name"][:60]
    if isinstance(function.get("arguments"), str):
        if len(slot["arguments"]) + len(function["arguments"]) <= MAX_TOOL_ARGUMENT_CHARS:
            slot["arguments"] += function["arguments"]
