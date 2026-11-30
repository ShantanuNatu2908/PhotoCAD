"""Tenant-safe asset serving and state-file exposure regression tests."""

from __future__ import annotations

import asyncio
import uuid

import jwt
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import init_db
from app.main import app

asyncio.run(init_db())
client = TestClient(app)
SECRET = "photocad-asset-test-secret-with-32-bytes"


def _headers(tenant: str) -> dict[str, str]:
    token = jwt.encode(
        {
            "sub": f"user-{tenant}",
            "tenant_id": tenant,
            "iat": 1_700_000_000,
            "exp": 4_100_000_000,
        },
        SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def test_public_storage_mount_no_longer_exposes_state_files() -> None:
    assert client.get("/storage/photocad.db").status_code == 404
    assert client.get("/storage/checkpoints.json").status_code == 404
    assert client.get("/storage/uploads/anything/front.png").status_code == 404


def test_asset_download_is_private_to_owner(monkeypatch) -> None:
    monkeypatch.setenv("JWT_SECRET", SECRET)
    project_name = f"Asset tenant {uuid.uuid4().hex[:8]}"
    assert client.post(
        "/api/projects",
        json={"name": project_name, "unit": "mm"},
        headers=_headers("asset-owner"),
    ).status_code == 200
    # Project ids are server-generated; fetch the created id from the tenant listing.
    project = next(
        item for item in client.get("/api/projects", headers=_headers("asset-owner")).json()
        if item["name"] == project_name
    )
    scan_id = client.post(
        "/api/scans",
        json={"project_id": project["id"]},
        headers=_headers("asset-owner"),
    ).json()["scan_id"]

    asset = settings.UPLOADS_DIR / scan_id / "front.png"
    asset.parent.mkdir(parents=True, exist_ok=True)
    asset.write_bytes(b"\x89PNG\r\n\x1a\nasset-isolation-test")

    owner = client.get(
        f"/api/assets/uploads/{scan_id}/front.png",
        headers=_headers("asset-owner"),
    )
    assert owner.status_code == 200
    assert owner.content.startswith(b"\x89PNG")

    foreign = client.get(
        f"/api/assets/uploads/{scan_id}/front.png",
        headers=_headers("asset-other"),
    )
    assert foreign.status_code == 404

    token = _headers("asset-owner")["Authorization"].removeprefix("Bearer ")
    via_query = client.get(f"/api/assets/uploads/{scan_id}/front.png?access_token={token}")
    assert via_query.status_code == 200
