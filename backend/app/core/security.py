"""
PhotoCAD optional JWT auth and tenant resolution (auth-multitenancy.skill.md).

When no JWT secret/JWKS endpoint is configured the API stays in explicit
local-developer bypass mode (`tenant_id = "public"`). Configuring a secret or a
JWKS URL turns on enforcement for every REST route and WebSocket handshake.
"""

from __future__ import annotations

import os
from contextvars import ContextVar
from typing import Any, AsyncGenerator, Dict, Optional

import jwt
from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect, status
from jwt.types import Options

PUBLIC_TENANT = "public"
_TENANT_CONTEXT: ContextVar[str] = ContextVar("photocad_tenant_id", default=PUBLIC_TENANT)
_JWKS_CLIENTS: Dict[str, Any] = {}


def _clean_env(name: str) -> str:
    """Reads an env var while ignoring empty values and example placeholders."""
    value = os.getenv(name, "").strip()
    return value if value and "your-" not in value else ""


def auth_enabled() -> bool:
    """True when a JWT secret or JWKS endpoint has been configured."""
    return bool(
        _clean_env("JWT_SECRET")
        or _clean_env("SUPABASE_JWT_SECRET")
        or _clean_env("JWT_JWKS_URL")
    )


def _secret() -> str:
    return _clean_env("JWT_SECRET") or _clean_env("SUPABASE_JWT_SECRET")


def _algorithms() -> list[str]:
    raw = _clean_env("JWT_ALGORITHMS") or "HS256"
    return [item.strip() for item in raw.split(",") if item.strip()]


def _jwks_client() -> Any | None:
    url = _clean_env("JWT_JWKS_URL")
    if not url:
        return None
    if url not in _JWKS_CLIENTS:
        from jwt import PyJWKClient

        _JWKS_CLIENTS[url] = PyJWKClient(url)
    return _JWKS_CLIENTS[url]


def tenant_from_claims(claims: Dict[str, Any]) -> str:
    """Derives tenant scope only from verified claims, never from request bodies."""
    metadata = claims.get("app_metadata") or {}
    candidate = (
        claims.get("tenant_id")
        or claims.get("organization_id")
        or metadata.get("tenant_id")
        or claims.get("sub")
        or PUBLIC_TENANT
    )
    tenant = str(candidate).strip()
    return tenant or PUBLIC_TENANT


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired bearer token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def decode_token(token: str) -> Dict[str, Any]:
    """Validates signature, expiry, and configured issuer/audience claims."""
    options: Options = {}
    kwargs: Dict[str, Any] = {}
    audience = _clean_env("JWT_AUDIENCE")
    if audience:
        kwargs["audience"] = audience
    else:
        options["verify_aud"] = False

    issuer = _clean_env("JWT_ISSUER")
    if issuer:
        kwargs["issuer"] = issuer

    client = _jwks_client()
    if client is not None:
        key: Any = client.get_signing_key_from_jwt(token).key
    else:
        key = _secret()
        if not key:
            raise _unauthorized()

    try:
        return jwt.decode(token, key, algorithms=_algorithms(), options=options, **kwargs)
    except jwt.PyJWTError as exc:
        raise _unauthorized() from exc


def bearer_token(headers: Any, query_params: Any | None = None) -> Optional[str]:
    """Accepts `Authorization: Bearer <token>`, or `access_token` for assets/WS."""
    raw = headers.get("authorization") or headers.get("Authorization") or ""
    if isinstance(raw, str):
        parts = raw.strip().split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1]
    if query_params is not None:
        query_token = query_params.get("access_token") or ""
        if isinstance(query_token, str) and query_token.strip():
            return query_token.strip()
    return None


async def get_current_tenant(request: Request) -> AsyncGenerator[str, None]:
    """FastAPI dependency that sets and then resets the request tenant context."""
    tenant = PUBLIC_TENANT
    if auth_enabled():
        token = bearer_token(request.headers)
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Not authenticated",
                headers={"WWW-Authenticate": "Bearer"},
            )
        tenant = tenant_from_claims(decode_token(token))
    context_token = _TENANT_CONTEXT.set(tenant)
    try:
        yield tenant
    finally:
        _TENANT_CONTEXT.reset(context_token)


async def get_asset_tenant(request: Request) -> AsyncGenerator[str, None]:
    """Tenant resolver for asset URLs, which cannot set an Authorization header."""
    tenant = PUBLIC_TENANT
    if auth_enabled():
        token = bearer_token(request.headers, request.query_params)
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Not authenticated",
                headers={"WWW-Authenticate": "Bearer"},
            )
        tenant = tenant_from_claims(decode_token(token))
    context_token = _TENANT_CONTEXT.set(tenant)
    try:
        yield tenant
    finally:
        _TENANT_CONTEXT.reset(context_token)


def current_tenant() -> str:
    """Returns the tenant scope for the current request/task."""
    return _TENANT_CONTEXT.get()


async def authenticate_websocket(websocket: WebSocket) -> str:
    """Authenticates a WS handshake before `accept()`, preventing data leaks."""
    tenant = PUBLIC_TENANT
    if auth_enabled():
        token = bearer_token(websocket.headers, websocket.query_params)
        if not token:
            await websocket.close(code=1008, reason="Authentication required")
            raise WebSocketDisconnect(code=1008)
        try:
            tenant = tenant_from_claims(decode_token(token))
        except HTTPException as exc:
            await websocket.close(code=1008, reason=str(exc.detail))
            raise WebSocketDisconnect(code=1008) from exc
    _TENANT_CONTEXT.set(tenant)
    return tenant
