"""``/api/admin/*`` routes and the ``/admin`` page. Only there when user login is on.

Every route except ``auth/sms/send`` and ``auth/verify`` needs a valid ``boban_admin`` session;
without one the answer is the plain 404 of an unknown path (any method, any sub-path), so the
console does not reveal itself. Writes need the ``super``/``support`` role listed in the
contract and a one-time ``X-Admin-Confirm`` token. Every operation lands in ``admin_audit``.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from fastapi import Depends, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from ..brand import brand
from .admin_auth import CONFIRM_HEADER, COOKIE, Admin, AdminAuth, AdminError
from .admin_queries import AdminQueries
from .errors import IdentityError
from .service import Client, IdentityService, ip_prefix, normalize_phone

log = logging.getLogger("workbench.entertainment.identity.admin")

STATIC = Path(__file__).with_name("admin_static")
PAGE_FILES = {"admin.js": "text/javascript", "admin.css": "text/css"}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
)
PUBLIC = ("/api/admin/auth/sms/send", "/api/admin/auth/verify")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SmsSend(Strict):
    phone: str = Field(max_length=32)
    captcha_id: str | None = Field(default=None, max_length=64)
    captcha_answer: str | None = Field(default=None, max_length=16)


class Verify(Strict):
    challenge_id: str = Field(max_length=64)
    phone: str = Field(max_length=32)
    code: str = Field(max_length=16)
    totp: str = Field(max_length=16)


class Totp(Strict):
    totp: str = Field(max_length=16)


class Empty(Strict):
    pass


class Reason(Strict):
    reason: str = Field(max_length=200)


class Revoke(Strict):
    session_ref: str | None = Field(default=None, max_length=32)
    reason: str = Field(max_length=200)


class Search(Strict):
    phone: str | None = Field(default=None, max_length=32)
    user_id: str | None = Field(default=None, max_length=32)
    account: str | None = Field(default=None, max_length=40)


class Bind(Strict):
    user_id: str = Field(max_length=32)
    basis: str = Field(max_length=32)
    note: str = Field(max_length=500)


class DeletionExecute(Strict):
    reason: str = Field(max_length=200)
    confirm_text: str = Field(max_length=16)


class NotFound(Exception):
    """Answered exactly like an unknown path."""


class AdminGate:
    """Before routing: ``/api/admin/*`` (except the two login routes) needs a valid admin
    session, otherwise the plain 404 of an unknown path (no 405/422 hints either). Adds CSP and
    frame denial to ``/admin`` and ``/api/admin/*`` whatever produced the answer."""

    def __init__(self, app, auth: AdminAuth):
        self.app = app
        self.auth = auth

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if not (path == "/admin" or path.startswith(("/admin/", "/api/admin/"))):
            return await self.app(scope, receive, send)

        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() not in (b"content-security-policy", b"x-frame-options")
                ]
                headers += [
                    (b"content-security-policy", CSP.encode()),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"x-robots-tag", b"noindex, nofollow"),
                ]
                message = {**message, "headers": headers}
            await send(message)

        if path.startswith("/api/admin/") and path not in PUBLIC:
            admin = self.auth.session(Request(scope).cookies.get(COOKIE))
            if admin is None:
                response = JSONResponse({"error": "not_found"}, status_code=404)
                return await response(scope, receive, wrapped)
            scope.setdefault("state", {})["admin"] = admin
        await self.app(scope, receive, wrapped)


async def current_admin(request: Request) -> Admin:
    admin = getattr(request.state, "admin", None)  # set by AdminGate
    if not isinstance(admin, Admin):
        raise NotFound()
    return admin


ADMIN = Depends(current_admin)


def _clean(value: str) -> str:
    return " ".join(value.split())[:500]


def _reason(value: str | None) -> str:
    if not value or not 2 <= len(value) <= 500:
        raise AdminError("reason_required")
    return value


def install_admin_routes(app, identity: IdentityService, *, secure: bool) -> None:
    auth = AdminAuth(identity)
    queries = AdminQueries(identity)
    app.state.admin_auth = auth

    def client(request: Request) -> Client:
        return Client(
            host=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
            client_id=None,
        )

    def actor(admin: Admin, request: Request) -> dict:
        return {"kind": "admin", "id": admin.admin_id, "ip_prefix": ip_prefix(client(request).host)}

    def audit(admin: Admin, request: Request, action: str, **fields) -> None:
        identity.audit.append(
            "admin",
            admin_id=admin.admin_id,
            action=action,
            ip_prefix=ip_prefix(client(request).host),
            **fields,
        )

    def require(admin: Admin, *roles: str) -> None:
        if admin.role not in roles:
            raise AdminError("admin_forbidden")

    async def guarded(
        request: Request,
        admin: Admin,
        roles: tuple[str, ...],
        action: str,
        run,
        *,
        target_kind: str,
        target_id: str | None,
        reason: str | None,
        detail: dict | None = None,
    ):
        """Role -> confirm token -> operation -> audit (denied, failed and ok all recorded)."""
        try:
            require(admin, *roles)
            _reason(reason)
            auth.consume_confirm(admin, request.headers.get(CONFIRM_HEADER))
        except AdminError as error:
            audit(
                admin,
                request,
                action,
                target_kind=target_kind,
                target_id=target_id,
                reason=reason,
                detail={**(detail or {}), "result": "denied", "code": error.code},
            )
            raise
        try:
            result = await run()
        except Exception as error:  # noqa: BLE001 - recorded, then re-raised unchanged
            audit(
                admin,
                request,
                action,
                target_kind=target_kind,
                target_id=target_id,
                reason=reason,
                detail={
                    **(detail or {}),
                    "result": "failed",
                    "code": getattr(error, "code", None) or "unexpected_error",
                },
            )
            raise
        audit(
            admin,
            request,
            action,
            target_kind=target_kind,
            target_id=target_id,
            reason=reason,
            detail={**(detail or {}), "result": "ok", **(result or {})},
        )
        if action in (
            "user_disable",
            "workspace_bind",
            "workspace_unbind",
            "phone_reveal",
            "deletion_execute",
            "deletion_retry",
            "deletion_abort",
        ):
            log.warning(
                "admin_alert action=%s admin=%s target=%s", action, admin.admin_id, target_id
            )

    @app.exception_handler(NotFound)
    async def not_found(request, error):
        return JSONResponse({"error": "not_found"}, status_code=404)

    # -- page ----------------------------------------------------------------------

    @app.get("/admin")
    async def admin_page():
        return Response(
            brand((STATIC / "admin.html").read_text(encoding="utf-8")),
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/admin/{name}")
    async def admin_asset(name: str):
        if name not in PAGE_FILES:
            raise NotFound()
        return FileResponse(
            STATIC / name,
            media_type=PAGE_FILES[name] + "; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    # -- login ---------------------------------------------------------------------

    @app.post("/api/admin/auth/sms/send")
    async def sms_send(request: Request, body: SmsSend):
        # In a thread: waiting for the SMS service must not hold up live sessions.
        return await asyncio.to_thread(
            auth.send_code,
            body.phone,
            client(request),
            captcha_id=body.captcha_id,
            captcha_answer=body.captcha_answer,
        )

    @app.post("/api/admin/auth/verify")
    async def verify(request: Request, body: Verify):
        token, admin = auth.verify(
            body.challenge_id, body.phone, body.code, body.totp, client(request)
        )
        response = JSONResponse(
            {"admin_id": admin.admin_id, "role": admin.role, "phone_masked": admin.phone_masked}
        )
        # Browser-session cookie (no Max-Age); the server enforces idle 30 min / absolute 8 h.
        response.set_cookie(
            COOKIE, token, httponly=True, secure=secure, samesite="strict", path="/api/admin"
        )
        return response

    @app.post("/api/admin/auth/logout")
    async def logout(request: Request, body: Empty, admin: Admin = ADMIN):
        auth.logout(admin, client(request))
        response = JSONResponse({"ok": True})
        response.delete_cookie(
            COOKIE, path="/api/admin", secure=secure, httponly=True, samesite="strict"
        )
        return response

    @app.get("/api/admin/me")
    async def me(admin: Admin = ADMIN):
        return {"admin_id": admin.admin_id, "role": admin.role, "phone_masked": admin.phone_masked}

    @app.post("/api/admin/confirm-token")
    async def confirm_token(request: Request, body: Totp, admin: Admin = ADMIN):
        result = auth.issue_confirm(admin, body.totp, client(request))
        return result

    # -- users ---------------------------------------------------------------------

    @app.get("/api/admin/users")
    async def users(
        sort: str = "created",
        status: str | None = None,
        cursor: str | None = None,
        admin: Admin = ADMIN,
    ):
        return queries.users(sort, status, cursor)

    def audited_read(admin, request, action, read, **fields):
        """Reads of personal data are audited, failures (probing) included."""
        try:
            result = read()
        except IdentityError as error:
            audit(admin, request, action, **fields, detail={"result": "failed", "code": error.code})
            raise
        return result

    def run_search(request, admin, phone, user_id, account):
        if phone:
            try:
                marker = identity.keys.phone_hash(normalize_phone(phone))[:12]
            except IdentityError:
                marker = "invalid"
            fields = {"by": "phone", "value": marker}
        elif user_id:
            fields = {"by": "user_id", "value": user_id[:32]}
        else:
            fields = {"by": "account", "value": (account or "")[:40]}
        try:
            result = queries.search(phone, user_id, account)
        except IdentityError as error:
            audit(
                admin,
                request,
                "user_search",
                detail={**fields, "result": "failed", "code": error.code},
            )
            raise
        audit(admin, request, "user_search", detail={**fields, "hits": len(result["users"])})
        return result

    @app.get("/api/admin/users/search")
    async def search(
        request: Request,
        phone: str | None = None,
        user_id: str | None = None,
        account: str | None = None,
        admin: Admin = ADMIN,
    ):
        return run_search(request, admin, phone, user_id, account)

    # Same search with the query in the body: the page uses this one so that a full phone
    # number never sits in a URL (proxy/access logs).
    @app.post("/api/admin/users/search")
    async def search_post(request: Request, body: Search, admin: Admin = ADMIN):
        return run_search(request, admin, body.phone, body.user_id, body.account)

    @app.get("/api/admin/users/{user_id}")
    async def user_detail(request: Request, user_id: str, admin: Admin = ADMIN):
        target = user_id[:64]
        result = audited_read(
            admin,
            request,
            "user_view",
            lambda: queries.user_detail(user_id),
            target_kind="user",
            target_id=target,
        )
        audit(admin, request, "user_view", target_kind="user", target_id=target)
        return result

    @app.post("/api/admin/users/{user_id}/disable")
    async def disable(request: Request, user_id: str, body: Reason, admin: Admin = ADMIN):
        reason = _clean(body.reason)

        async def run():
            detail = queries.user_detail(user_id)
            if any(w["status"] == "system" for w in detail["workspaces"]):
                raise IdentityError("system_workspace_protected")
            revoked = await identity.disable_user(user_id, reason, actor(admin, request))
            return {"revoked_sessions": revoked}

        await guarded(
            request,
            admin,
            ("super",),
            "user_disable",
            run,
            target_kind="user",
            target_id=user_id,
            reason=reason,
        )
        return {"ok": True}

    @app.post("/api/admin/users/{user_id}/enable")
    async def enable(request: Request, user_id: str, body: Reason, admin: Admin = ADMIN):
        reason = _clean(body.reason)

        async def run():
            queries.user_detail(user_id)
            identity.enable_user(user_id, reason, actor(admin, request))
            return {}

        await guarded(
            request,
            admin,
            ("super",),
            "user_enable",
            run,
            target_kind="user",
            target_id=user_id,
            reason=reason,
        )
        return {"ok": True}

    @app.post("/api/admin/users/{user_id}/sessions/revoke")
    async def revoke(request: Request, user_id: str, body: Revoke, admin: Admin = ADMIN):
        reason = _clean(body.reason)
        count = {}

        async def run():
            queries.user_detail(user_id)
            count["revoked"] = identity.revoke_sessions(
                user_id, body.session_ref, reason="admin", actor=actor(admin, request)
            )
            return {"revoked_sessions": count["revoked"]}

        await guarded(
            request,
            admin,
            ("super", "support"),
            "user_sessions_revoke",
            run,
            target_kind="user",
            target_id=user_id,
            reason=reason,
            detail={"session_ref": body.session_ref or "all"},
        )
        return {"ok": True, "revoked": count["revoked"]}

    @app.post("/api/admin/users/{user_id}/phone/reveal")
    async def reveal(request: Request, user_id: str, body: Reason, admin: Admin = ADMIN):
        reason = _clean(body.reason)
        found = {}

        async def run():
            queries.user_detail(user_id)
            found["phone"] = identity.reveal_phone(user_id)
            return {}

        await guarded(
            request,
            admin,
            ("super",),
            "phone_reveal",
            run,
            target_kind="user",
            target_id=user_id,
            reason=reason,
        )
        return {"phone": found["phone"][-11:]}

    # -- workspaces ----------------------------------------------------------------

    @app.get("/api/admin/workspaces")
    async def workspaces(
        status: str | None = None,
        cursor: str | None = None,
        admin: Admin = ADMIN,
    ):
        return queries.workspaces(status, cursor)

    @app.get("/api/admin/workspaces/{workspace_id}")
    async def workspace_detail(request: Request, workspace_id: str, admin: Admin = ADMIN):
        target = workspace_id[:64]
        result = audited_read(
            admin,
            request,
            "workspace_view",
            lambda: queries.workspace_detail(workspace_id),
            target_kind="workspace",
            target_id=target,
        )
        audit(admin, request, "workspace_view", target_kind="workspace", target_id=target)
        return result

    @app.post("/api/admin/workspaces/{workspace_id}/bind")
    async def bind(request: Request, workspace_id: str, body: Bind, admin: Admin = ADMIN):
        note = _clean(body.note)

        async def run():
            if body.basis not in ("admin_offline", "admin_control_proof"):
                raise IdentityError("invalid_request")
            owner = queries.owner_of(workspace_id)
            identity.bind_workspace(owner, body.user_id, body.basis, note, actor(admin, request))
            return {}

        await guarded(
            request,
            admin,
            ("super",),
            "workspace_bind",
            run,
            target_kind="workspace",
            target_id=workspace_id,
            reason=note,
            detail={"user_id": body.user_id[:32], "basis": body.basis[:32]},
        )
        return {"ok": True}

    @app.post("/api/admin/workspaces/{workspace_id}/unbind")
    async def unbind(request: Request, workspace_id: str, body: Reason, admin: Admin = ADMIN):
        reason = _clean(body.reason)

        async def run():
            owner = queries.owner_of(workspace_id)
            identity.unbind_workspace(owner, reason, actor(admin, request))
            return {}

        await guarded(
            request,
            admin,
            ("super",),
            "workspace_unbind",
            run,
            target_kind="workspace",
            target_id=workspace_id,
            reason=reason,
        )
        return {"ok": True}

    # -- account deletions (list, progress; super executes / retries) ----------------------

    @app.get("/api/admin/deletions")
    async def deletions(request: Request, state: str | None = None, admin: Admin = ADMIN):
        result = identity.deletion.list(state)
        audit(admin, request, "deletion_list", detail={"state": (state or "open")[:16]})
        return result

    @app.get("/api/admin/deletions/{deletion_id}")
    async def deletion_detail(request: Request, deletion_id: str, admin: Admin = ADMIN):
        target = deletion_id[:64]
        result = audited_read(
            admin,
            request,
            "deletion_view",
            lambda: identity.deletion.detail(deletion_id),
            target_kind="deletion",
            target_id=target,
        )
        audit(admin, request, "deletion_view", target_kind="deletion", target_id=target)
        return result

    @app.post("/api/admin/deletions/{deletion_id}/abort")
    async def deletion_abort(
        request: Request, deletion_id: str, body: Reason, admin: Admin = ADMIN
    ):
        """Back to the to-delete list, only while nothing has been deleted yet."""
        reason = _clean(body.reason)
        outcome = {}

        async def run():
            outcome.update(identity.deletion.abort(deletion_id))
            return {}

        await guarded(
            request,
            admin,
            ("super",),
            "deletion_abort",
            run,
            target_kind="deletion",
            target_id=deletion_id[:64],
            reason=reason,
        )
        return {"ok": True, **outcome}

    @app.post("/api/admin/deletions/{deletion_id}/execute")
    async def deletion_execute(
        request: Request, deletion_id: str, body: DeletionExecute, admin: Admin = ADMIN
    ):
        reason = _clean(body.reason)
        outcome = {}

        async def run():
            # Typed confirmation (first 8 characters of the id) on top of role + TOTP token.
            outcome.update(
                identity.deletion.execute(deletion_id, admin.admin_id, body.confirm_text)
            )
            return {}

        await guarded(
            request,
            admin,
            ("super",),
            "deletion_execute",
            run,
            target_kind="deletion",
            target_id=deletion_id[:64],
            reason=reason,
        )
        return {"ok": True, **outcome}

    @app.post("/api/admin/deletions/{deletion_id}/retry")
    async def deletion_retry(
        request: Request, deletion_id: str, body: Reason, admin: Admin = ADMIN
    ):
        reason = _clean(body.reason)
        outcome = {}

        async def run():
            outcome.update(identity.deletion.retry(deletion_id))
            return {}

        await guarded(
            request,
            admin,
            ("super",),
            "deletion_retry",
            run,
            target_kind="deletion",
            target_id=deletion_id[:64],
            reason=reason,
        )
        return {"ok": True, **outcome}

    # -- usage, sms, audit ---------------------------------------------------------

    @app.get("/api/admin/usage")
    async def usage(
        request: Request,
        group: str = "user",
        period: str = "day",
        admin: Admin = ADMIN,
    ):
        params = request.query_params
        return queries.usage(group, period, params.get("from"), params.get("to"))

    @app.get("/api/admin/sms/stats")
    async def sms_stats(date: str | None = None, admin: Admin = ADMIN):
        return queries.sms_stats(date)

    @app.get("/api/admin/audit")
    async def audit_list(
        request: Request,
        table: str = "admin",
        admin_id: str | None = None,
        cursor: str | None = None,
        admin: Admin = ADMIN,
    ):
        params = request.query_params
        return queries.audit(table, params.get("from"), params.get("to"), admin_id, cursor)

    @app.get("/api/admin/audit/verify")
    async def audit_verify(request: Request, table: str = "admin", admin: Admin = ADMIN):
        if table not in ("admin", "user"):
            raise IdentityError("invalid_request")
        result = identity.audit.verify(table)
        audit(
            admin,
            request,
            "audit_verify",
            target_kind="audit",
            target_id=table,
            detail=result,
        )
        return result

    # Anything else under /api/admin: the same 404 as an unknown path, for every method, so a
    # wrong method on a real route never answers 405 to someone without a session.
    @app.api_route(
        "/api/admin/{rest:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def admin_fallback(rest: str):
        raise NotFound()

    app.add_middleware(AdminGate, auth=auth)
