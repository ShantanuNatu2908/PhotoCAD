"""CORS, blur gate, project-id and JWT validation hardening tests."""

from __future__ import annotations

import asyncio
import uuid

import jwt
from fastapi.testclient import TestClient

from app.core.database import init_db
from app.core.security import decode_token
from app.main import app

asyncio.run(init_db())
client = TestClient(app)
SECRET = "photocad-hardening-test-secret-32-bytes"


def _token(tenant: str, audience: str | None = None) -> str:
    claims: dict[str, object] = {
        "sub": f"user-{tenant}",
        "tenant_id": tenant,
        "iat": 1_700_000_000,
        "exp": 4_100_000_000,
    }
    if audience:
        claims["aud"] = audience
    return jwt.encode(claims, SECRET, algorithm="HS256")


def _headers(tenant: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(tenant)}"}


def test_cors_rejects_unlisted_origin_preflight() -> None:
    response = client.options(
        "/api/projects",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 400
    assert response.headers.get("access-control-allow-origin") is None


def test_blur_gate_cannot_be_overridden_by_client() -> None:
    scan_id = client.post(
        "/api/scans",
        json={"project_id": f"proj_blur_{uuid.uuid4().hex[:8]}"},
    ).json()["scan_id"]
    response = client.post(
        f"/api/scans/{scan_id}/views/front/confirm",
        json={
            "blur_score": 12.0,
            "width_px": 640,
            "height_px": 480,
            "manual_override": True,
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "rejected_blur"
    assert response.json()["is_sharp"] is False


def test_foreign_project_id_returns_404_without_creating_a_project(monkeypatch) -> None:
    monkeypatch.setenv("JWT_SECRET", SECRET)
    created = client.post(
        "/api/projects",
        json={"name": f"Owner project {uuid.uuid4().hex[:8]}"},
        headers=_headers("owner-tenant"),
    )
    assert created.status_code == 200
    project_id = created.json()["id"]

    denied = client.post(
        "/api/scans",
        json={"project_id": project_id},
        headers=_headers("other-tenant"),
    )
    assert denied.status_code == 404

    assert client.get(f"/api/projects/{project_id}", headers=_headers("owner-tenant")).status_code == 200


def test_jwt_audience_is_verified_when_configured(monkeypatch) -> None:
    monkeypatch.setenv("JWT_SECRET", SECRET)
    monkeypatch.setenv("JWT_AUDIENCE", "photocad-api")
    assert decode_token(_token("aud-tenant", audience="photocad-api"))["tenant_id"] == "aud-tenant"

    from fastapi import HTTPException

    try:
        decode_token(_token("aud-tenant", audience="wrong-api"))
    except HTTPException as exc:
        assert exc.status_code == 401
    else:
        raise AssertionError("A wrong audience must be rejected")


def test_websocket_accepts_query_token_when_auth_is_enabled(monkeypatch) -> None:
    monkeypatch.setenv("JWT_SECRET", SECRET)
    created = client.post(
        "/api/projects",
        json={"name": f"WS project {uuid.uuid4().hex[:8]}"},
        headers=_headers("ws-tenant"),
    )
    scan_id = client.post(
        "/api/scans",
        json={"project_id": created.json()["id"]},
        headers=_headers("ws-tenant"),
    ).json()["scan_id"]

    token = _token("ws-tenant")
    with client.websocket_connect(f"/ws/v1/scans/{scan_id}?access_token={token}"):
        pass
