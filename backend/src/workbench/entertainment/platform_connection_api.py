"""Exact extension ingress and ordinary owner-authenticated connection routes."""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

from fastapi import Request
from pydantic import ValidationError
from starlette.responses import FileResponse

from .errors.response import PublicJSONResponse as JSONResponse
from .platform_connection_models import (
    EXTENSION_VERSION,
    INGEST_PATH,
    CancelAttempt,
    ConnectionError,
    CreateAttempt,
    Disconnect,
    Ingest,
    strict_json,
)
from .workspace_reset import WorkspaceResetError

SAFE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def error_response(error, headers=None):
    return JSONResponse(
        {"error": {"code": error.code, "message": error.message}},
        status_code=error.status,
        headers={**SAFE_HEADERS, **(headers or {})},
    )


async def body_model(request, model, maximum):
    headers = request.headers
    if (
        len(headers.getlist("content-type")) != 1
        or headers.get("content-type") != "application/json"
    ):
        raise ConnectionError("connection_json_required", 415)
    if headers.getlist("content-encoding"):
        raise ConnectionError("connection_encoding_rejected", 415)
    lengths = headers.getlist("content-length")
    if len(lengths) > 1 or (
        lengths and (not lengths[0].isdigit() or len(lengths[0]) > 12 or int(lengths[0]) > maximum)
    ):
        raise ConnectionError("connection_body_limit", 413)
    data = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(data) + len(chunk) > maximum:
                    raise ConnectionError("connection_body_limit", 413)
                data.extend(chunk)
        return model.model_validate(strict_json(bytes(data)))
    except ValidationError:
        raise ConnectionError() from None
    except TimeoutError:
        raise ConnectionError("connection_body_timeout", 408) from None
    finally:
        data.clear()


class ConnectionIngressMiddleware:
    def __init__(self, app, *, service):
        self.app, self.service = app, service

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") != INGEST_PATH:
            return await self.app(scope, receive, send)
        request, cors = Request(scope, receive), {}
        try:
            headers = request.headers
            if not self.service.enabled:
                raise ConnectionError("connection_verification_disabled", 409)
            site = urlsplit(self.service.origin)
            if scope.get("scheme") != site.scheme or headers.getlist("host") != [site.netloc]:
                raise ConnectionError("connection_origin_rejected", 403)
            extension = "chrome-extension://" + self.service.extension.extension_id
            if headers.getlist("origin") != [extension]:
                raise ConnectionError("connection_origin_rejected", 403)
            cors = {"Access-Control-Allow-Origin": extension, "Vary": "Origin"}
            if request.method == "OPTIONS":
                if headers.getlist("access-control-request-method") != ["POST"] or headers.getlist(
                    "access-control-request-headers"
                ) != ["content-type"]:
                    raise ConnectionError("connection_preflight_rejected", 403)
                response = JSONResponse(
                    None,
                    status_code=200,
                    headers={
                        **SAFE_HEADERS,
                        **cors,
                        "Access-Control-Allow-Methods": "POST",
                        "Access-Control-Allow-Headers": "Content-Type",
                    },
                )
            elif request.method == "POST":
                model = await body_model(request, Ingest, 32768)
                value = await self.service.ingest(model)
                model = None
                response = JSONResponse(value, status_code=202, headers={**SAFE_HEADERS, **cors})
            else:
                raise ConnectionError("connection_method_rejected", 405)
        except ConnectionError as error:
            response = error_response(error, cors)
        except WorkspaceResetError as error:
            response = error_response(error, cors)
        await response(scope, receive, send)


def install_routes(app, service):
    @app.get("/connection-assistant/{file_path:path}")
    async def extension_package(file_path: str):
        extension = service.extension
        target = (
            extension.verified_package()
            if extension is not None and file_path == extension.package.name
            else None
        )
        if target is None:
            return JSONResponse({"error": "not_found"}, status_code=404, headers=SAFE_HEADERS)
        return FileResponse(
            target,
            media_type="application/zip",
            filename=f"boban-douyin-{EXTENSION_VERSION}.zip",
            headers=SAFE_HEADERS,
        )

    prefix = "/api/entertainment/accounts/{account_id}/connections/douyin"

    @app.exception_handler(ConnectionError)
    async def connection_error(_request, error):
        return error_response(error)

    @app.get(prefix)
    async def status(account_id: str, request: Request):
        return service.read(request.state.owner, account_id)

    @app.post(prefix + "/attempts")
    async def create(account_id: str, request: Request):
        model = await body_model(request, CreateAttempt, 8192)
        return service.create(request.state.owner, account_id, model)

    @app.get(prefix + "/attempts/{attempt_id}")
    async def attempt(account_id: str, attempt_id: str, request: Request):
        return service.read(request.state.owner, account_id, attempt_id)

    @app.post(prefix + "/attempts/{attempt_id}/cancel")
    async def cancel(account_id: str, attempt_id: str, request: Request):
        model = await body_model(request, CancelAttempt, 8192)
        return service.cancel(request.state.owner, account_id, attempt_id, model)

    @app.post(prefix + "/disconnect")
    async def disconnect(account_id: str, request: Request):
        model = await body_model(request, Disconnect, 8192)
        return service.disconnect(request.state.owner, account_id, model)

    @app.post(prefix + "/check")
    async def check_connection(account_id: str, request: Request):
        model = await body_model(request, Disconnect, 8192)
        return await service.check(request.state.owner, account_id, model)

    app.add_middleware(ConnectionIngressMiddleware, service=service)
