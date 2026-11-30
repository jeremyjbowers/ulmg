# ABOUTME: ASGI app exposing ULMG MCP over HTTPS Streamable HTTP.
# ABOUTME: Authenticates with OwnerAPIToken Bearer headers (no OAuth discovery).
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from ulmg import models
from ulmg.mcp_app.context import (
    reset_current_owner,
    reset_current_token,
    set_current_owner,
    set_current_token,
)
from ulmg.mcp_app.db import db_sync
from ulmg.mcp_app.tools import build_mcp

logger = logging.getLogger(__name__)


class StaffOnlyMiddleware:
    """Refuse a club manager. This server is the ULMG staff debug tool set."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        from ulmg.mcp_app.context import get_current_owner

        owner = get_current_owner()
        user = owner.user if owner is not None else None
        if user is None or not (user.is_staff or user.is_superuser):
            body = b'{"error":"Forbidden","detail":"ULMG staff only"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


class OwnerBearerMiddleware:
    """
    Require Authorization: Bearer ulmg_… for MCP HTTP traffic.
    Intentionally does NOT advertise OAuth resource_metadata (avoids client
    OAuth discovery loops). Plain Bearer realm only.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        auth = headers.get("authorization", "")
        raw = None
        if auth.lower().startswith("bearer "):
            raw = auth[7:].strip()
        if not raw:
            raw = headers.get("x-ulmg-token", "").strip() or None

        token = await db_sync(models.OwnerAPIToken.authenticate, raw)
        if token is None:
            body = b'{"error":"Unauthorized","detail":"Valid ULMG API token required"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b'Bearer realm="ulmg"'),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        owner_token = set_current_owner(token.owner)
        api_token = set_current_token(token)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_current_token(api_token)
            reset_current_owner(owner_token)


class SlashlessMcpMiddleware:
    """
    Serve Streamable HTTP at /mcp as well as /mcp/.

    Starlette Mount matches /mcp/ and /mcp/<rest>, not the exact path /mcp.
    Claude and Codex post to the URL as typed. An internal rewrite keeps the
    request body here; a redirect would drop the handshake.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope.get("path")
            rewritten = {"/mcp": "/mcp/", "/mcp/staff": "/mcp/staff/"}.get(path)
            if rewritten is not None:
                scope["path"] = rewritten
                raw = scope.get("raw_path")
                if raw == path.encode():
                    scope["raw_path"] = rewritten.encode()
        await self.app(scope, receive, send)


async def mcp_health(request: Request) -> Response:
    return JSONResponse(
        {
            "service": "ulmg-mcp",
            "phase": 1,
            "auth": "bearer",
            "transport": "streamable-http",
            "writes": [
                "wishlist",
                "lineup",
                "rotation",
                "bullpen",
                "computer_manager",
                "roster_move",
            ],
        }
    )


def create_mcp_http_app(*, toolset: str = "manager") -> Starlette:
    """
    Streamable HTTP MCP at `/`.

    The default toolset is the club manager, mounted at `/mcp`.
    toolset="staff" is the ULMG staff debug server, mounted at `/mcp/staff`.

    Clients connect with Authorization: Bearer ulmg_…
    """
    mcp = build_mcp(mode="local", toolset=toolset)
    mcp.settings.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=False,
    )
    mcp.settings.streamable_http_path = "/"
    mcp.settings.stateless_http = True
    mcp.settings.json_response = True

    inner = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app: Starlette):
        async with inner.router.lifespan_context(inner):
            yield

    middleware = [Middleware(OwnerBearerMiddleware)]
    if toolset == "staff":
        middleware.append(Middleware(StaffOnlyMiddleware))
    return Starlette(
        routes=[
            Route("/health", endpoint=mcp_health, methods=["GET"]),
            Mount("/", app=inner),
        ],
        middleware=middleware,
        lifespan=lifespan,
    )


def create_site_asgi_application(django_asgi_app: ASGIApp) -> Starlette:
    """Compose Django + the manager MCP and the staff debug MCP under one host."""
    manager_app = create_mcp_http_app(toolset="manager")
    staff_app = create_mcp_http_app(toolset="staff")

    @asynccontextmanager
    async def lifespan(app: Starlette):
        async with manager_app.router.lifespan_context(manager_app):
            async with staff_app.router.lifespan_context(staff_app):
                yield

    return Starlette(
        routes=[
            Mount("/mcp/staff", app=staff_app),
            Mount("/mcp", app=manager_app),
            Mount("/", app=django_asgi_app),
        ],
        middleware=[Middleware(SlashlessMcpMiddleware)],
        lifespan=lifespan,
    )
