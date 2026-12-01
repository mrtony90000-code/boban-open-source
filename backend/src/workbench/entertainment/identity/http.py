"""HTTP routes of the identity layer: ``/api/auth/*`` and the claim routes."""

from __future__ import annotations

import asyncio
import secrets

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .errors import IdentityError
from .service import Client, IdentityService

SESSION_COOKIE = "boban_session"
CLIENT_COOKIE = "boban_auth_client"
SESSION_MAX_AGE = 90 * 86400


class SmsSend(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    phone: str = Field(max_length=32)
    captcha_id: str | None = Field(default=None, max_length=64)
    captcha_answer: str | None = Field(default=None, max_length=16)


class Consent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    terms: str = Field(max_length=32)
    privacy: str = Field(max_length=32)
    agreed: bool


class SmsVerify(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    challenge_id: str = Field(max_length=64)
    phone: str = Field(max_length=32)
    code: str = Field(max_length=16)
    consent: Consent | None = None


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DeletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    challenge_id: str = Field(max_length=64)
    code: str = Field(max_length=16)
    confirmed: bool


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workspace_id: str = Field(max_length=64)
    confirmed: bool


def identity_error_response(error: IdentityError) -> JSONResponse:
    body = {"code": error.code, "message": error.message}
    if error.details:
        body["details"] = error.details
    return JSONResponse({"error": body}, status_code=error.status)


def install_identity_routes(app, identity: IdentityService, *, secure: bool, device_cookie: str):
    def client(request: Request) -> Client:
        value = request.cookies.get(CLIENT_COOKIE)
        if not (isinstance(value, str) and len(value) == 32 and value.isalnum()):
            value = None
        return Client(
            host=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
            client_id=value,
        )

    def ensure_client_cookie(request: Request, response, *, rotate: bool = False):
        if rotate or client(request).client_id is None:
            response.set_cookie(
                CLIENT_COOKIE,
                secrets.token_hex(16),
                httponly=True,
                secure=secure,
                samesite="strict",
                path="/api/auth",
                max_age=31536000,
            )

    def clear_session(response):
        response.delete_cookie(
            SESSION_COOKIE, path="/api", secure=secure, httponly=True, samesite="strict"
        )

    def auth_of(request: Request):
        return request.state.auth

    @app.get("/api/auth/legal/{kind}")
    async def legal_doc(kind: str):
        """登录页「《用户协议》《隐私政策》」的正文（纯文本）。"""
        return JSONResponse(identity.legal_doc(kind))

    @app.get("/api/auth/captcha")
    async def captcha(request: Request):
        response = JSONResponse(identity.captcha_new(client(request)))
        ensure_client_cookie(request, response)
        return response

    @app.post("/api/auth/sms/send")
    async def sms_send(request: Request, body: SmsSend):
        # In a thread: waiting for the SMS service must not hold up live sessions.
        result = await asyncio.to_thread(
            identity.send_code,
            body.phone,
            client(request),
            captcha_id=body.captcha_id,
            captcha_answer=body.captcha_answer,
        )
        response = JSONResponse(result)
        ensure_client_cookie(request, response)
        return response

    @app.post("/api/auth/sms/verify")
    async def sms_verify(request: Request, body: SmsVerify):
        token, result = identity.verify_login(
            body.challenge_id,
            body.phone,
            body.code,
            body.consent.model_dump() if body.consent else None,
            client(request),
            old_token=request.cookies.get(SESSION_COOKIE),
        )
        response = JSONResponse(result)
        response.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            secure=secure,
            samesite="strict",
            path="/api",
            max_age=SESSION_MAX_AGE,
        )
        ensure_client_cookie(request, response, rotate=True)
        return response

    @app.post("/api/auth/logout")
    async def logout(request: Request, body: Empty):
        # Always available: a session still valid after a switch back to off can end.
        revoked = identity.logout(request.cookies.get(SESSION_COOKIE), client(request))
        response = JSONResponse({"ok": True, "revoked": revoked})
        clear_session(response)
        return response

    @app.post("/api/auth/logout-all")
    async def logout_all(request: Request, body: Empty):
        # Always available: a session still valid after a switch back to off can end.
        revoked = identity.logout_all(request.cookies.get(SESSION_COOKIE), client(request))
        response = JSONResponse({"ok": True, "revoked": revoked})
        clear_session(response)
        return response

    @app.get("/api/auth/me")
    async def me(request: Request):
        identity._require_login()  # off -> login_disabled
        return identity.me(auth_of(request))

    # -- account deletion (requires a user session; off -> login_disabled) ----------

    @app.get("/api/auth/account/deletion")
    async def deletion_overview(request: Request):
        return identity.deletion.overview(auth_of(request))

    @app.post("/api/auth/account/deletion/code")
    async def deletion_code(request: Request, body: Empty):
        return await asyncio.to_thread(
            identity.deletion.send_code, auth_of(request), client(request)
        )

    @app.post("/api/auth/account/deletion")
    async def deletion_request(request: Request, body: DeletionRequest):
        if body.confirmed is not True:
            raise IdentityError("invalid_request", 422)
        return await identity.deletion.request(
            auth_of(request), body.challenge_id, body.code, client(request)
        )

    @app.post("/api/auth/account/deletion/cancel")
    async def deletion_cancel(request: Request, body: Empty):
        return identity.deletion.cancel(auth_of(request), client(request))

    @app.get("/api/entertainment/workspace/claim-check")
    async def claim_check(request: Request):
        return identity.claim_check(auth_of(request), client(request))

    def workspace_answer(owner, store, **extra):
        with store.connection() as db:
            row = db.execute(
                "SELECT epoch,phase FROM workspace_control WHERE owner=?", (owner,)
            ).fetchone()
        epoch, phase = (row[0], row[1]) if row else (0, "ready")
        response = JSONResponse(
            {
                "workspace_id": identity.workspace_id(owner),
                "workspace_epoch": epoch,
                "workspace_status": phase,
                **extra,
            }
        )
        response.headers["X-Workspace-Epoch"] = str(epoch)
        return response

    @app.post("/api/entertainment/workspace/claim")
    async def claim(request: Request, body: Claim):
        if body.confirmed is not True:
            raise IdentityError("invalid_request", 422)
        owner = identity.claim(auth_of(request), body.workspace_id, client(request))
        response = workspace_answer(owner, app.state.store)
        response.delete_cookie(
            device_cookie,
            path="/api/entertainment",
            secure=secure,
            httponly=True,
            samesite="strict",
        )
        return response

    @app.post("/api/entertainment/workspace/create")
    async def create(request: Request, body: Empty):
        owner, created = identity.create_workspace(auth_of(request), client(request))
        return workspace_answer(owner, app.state.store, created=created)


async def revocable_stream(body, identity: IdentityService, session_hash: str):
    """Pass a streaming body through until its login session is revoked.

    The body is iterated inline in the response task (its context variables, e.g. a quiet
    provider-log flag held across yields, stay valid). A watcher cancels that task when the
    session is revoked; the cancellation is absorbed here, the body closed, and one
    ``login_required`` error event sent. A client disconnect still cancels as before.
    """
    import asyncio

    from ..assistant_controller import sse

    revoked = identity.watch(session_hash)
    task = asyncio.current_task()
    fired = False
    in_body = False  # cancel only while waiting on the body, never inside the server's send

    async def watcher():
        nonlocal fired
        await revoked.wait()
        fired = True
        if in_body:
            task.cancel()

    guard = asyncio.create_task(watcher())
    iterator = body.__aiter__()
    try:
        try:
            while not fired:
                in_body = True
                try:
                    chunk = await iterator.__anext__()
                except StopAsyncIteration:
                    break
                finally:
                    in_body = False
                if fired:
                    break
                yield chunk
        except asyncio.CancelledError:
            if not fired:
                raise
            task.uncancel()
        finally:
            guard.cancel()
            identity.unwatch(session_hash, revoked)
        if fired:
            await body.aclose()
            yield sse("error", {"code": "login_required", "message": "请先登录。"})
    finally:
        await body.aclose()
