"""One bounded DeepSeek Flash call per invocation for prelive ops; the controller owns budget."""

from __future__ import annotations

import asyncio
import time
from uuid import uuid4

from workbench.execution import ExecutionDenied
from workbench.execution.credentials import project_credentials
from workbench.execution.models import OperationLimit
from workbench.providers.deepseek.spec import FlashSpec, strict_json

from .prelive_ops import OpsError, canonical, fit_plan, fit_turn
from .workspace_reset import WorkspaceResetError, check_lease

FITTERS = {"OpsTurn": fit_turn, "PlanOutput": fit_plan}


class OpsEngine:
    def __init__(self, store, providers, limits, credential_loader=None):
        self.store, self.providers, self.limits = store, providers, limits
        self.credential_loader = credential_loader

    async def generate(
        self,
        owner,
        *,
        instruction,
        context,
        sources,
        output_model,
        max_tokens,
        revision,
        lease,
        timeout_seconds=None,
    ):
        """Returns {"output": dict, "usage": dict|None, "elapsed_ms": int}; raises OpsError."""
        started = time.monotonic()
        telemetry = {"usage": None, "actual_requests": 0}
        try:
            check_lease(self.store, lease)
            encoded = canonical(context)
            if len(encoded) > self.limits["max_input_chars"]:
                raise OpsError("ops_input_limit", status=422)
            request = (
                FlashSpec(
                    revision=revision,
                    mode="offline",
                    thinking="disabled",
                    instruction=instruction,
                    context=encoded,
                    allowed_evidence_ids=tuple(sources),
                    output_model=output_model,
                    max_tokens=max_tokens,
                )
                .freeze()
                .request
            )
            timeout = timeout_seconds or self.limits["timeout_seconds"]
            limit = OperationLimit(
                provider="deepseek",
                operation=request.operation,
                max_calls=1,
                max_request_bytes=300000,
                max_response_bytes=300000,
                timeout_seconds=timeout,
                max_output_tokens=max_tokens,
            )
            request.validate(limit)
            credential = (
                self.credential_loader()
                if self.credential_loader
                else project_credentials().load("deepseek", mode="real")
            )
            check_lease(self.store, lease)
            telemetry["actual_requests"] = None  # unknown until the transport returns
            try:
                raw = await asyncio.wait_for(
                    self.providers.transport.send(
                        request,
                        credential,
                        limit,
                        attempt_id=uuid4().hex,
                        remaining=lambda: max(0, timeout - (time.monotonic() - started)),
                    ),
                    timeout=timeout,
                )
            except TimeoutError:
                raise OpsError("ops_model_timeout") from None
            telemetry["actual_requests"] = 1
            if raw.status != 200:
                raise OpsError("ops_model_rejected")
            payload = raw.json()
            usage = payload.get("usage") if isinstance(payload, dict) else None
            if isinstance(usage, dict):
                telemetry["usage"] = {
                    k: usage[k]
                    for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                    if type(usage.get(k)) is int
                }
            choices = payload.get("choices") if isinstance(payload, dict) else None
            if not isinstance(choices, list) or len(choices) != 1:
                raise OpsError("ops_model_envelope_invalid")
            choice = choices[0]
            if choice.get("finish_reason") != "stop":
                raise OpsError("ops_model_incomplete")
            message = choice.get("message") or {}
            if not isinstance(message.get("content"), str) or message.get("tool_calls"):
                raise OpsError("ops_model_output_invalid")
            try:
                raw_output = strict_json(message["content"])
                fit = FITTERS.get(output_model.__name__)
                output = output_model.model_validate(
                    fit(raw_output) if fit else raw_output
                ).model_dump()
            except Exception:
                raise OpsError("ops_model_output_invalid") from None
            return {
                **telemetry,
                "output": output,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
        except (asyncio.CancelledError, WorkspaceResetError) as error:
            error.telemetry = telemetry
            raise
        except Exception as cause:
            if isinstance(cause, OpsError):
                error = cause
            elif isinstance(cause, ExecutionDenied) and "limit" in str(cause):
                error = OpsError("ops_input_limit", status=422)
            else:
                error = OpsError("ops_model_failed")
            error.telemetry = {**telemetry, "elapsed_ms": int((time.monotonic() - started) * 1000)}
            raise error from None
