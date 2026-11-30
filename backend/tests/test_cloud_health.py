"""
Tests for PhotoCAD Cloud Tier Diagnostics Service
Document ID: PCAD-SAD-002 / Issue #13
"""

from __future__ import annotations

import asyncio
import sqlite3

import httpx

from app.core import cloud_config
from app.core.cloud_config import CloudHealthService
from app.core.config import settings

_R2_ENV = (
    "CLOUDFLARE_R2_ACCOUNT_ID",
    "CLOUDFLARE_R2_ACCESS_KEY_ID",
    "CLOUDFLARE_R2_SECRET_ACCESS_KEY",
    "CLOUDFLARE_R2_BUCKET_NAME",
)


def _configure_fake_r2(monkeypatch) -> None:
    monkeypatch.setenv("CLOUDFLARE_R2_ACCOUNT_ID", "testaccount")
    monkeypatch.setenv("CLOUDFLARE_R2_ACCESS_KEY_ID", "test-access-key")
    monkeypatch.setenv("CLOUDFLARE_R2_SECRET_ACCESS_KEY", "test-secret-key")
    monkeypatch.setenv("CLOUDFLARE_R2_BUCKET_NAME", "photocad-test")


def test_database_connectivity():
    res = asyncio.run(CloudHealthService.check_database())
    assert res["status"] in {"connected", "degraded", "error"}
    assert "tier" in res


def test_database_uses_path_from_database_url(monkeypatch, tmp_path) -> None:
    db_path = tmp_path / "custom-location.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE probe (id INTEGER)")
    monkeypatch.setattr(
        settings,
        "DATABASE_URL",
        f"sqlite+aiosqlite:///{db_path.as_posix()}",
    )

    res = asyncio.run(CloudHealthService.check_database())

    assert res["status"] == "connected"
    assert res["path"] == str(db_path)


def test_r2_missing_credentials_are_not_reported_as_connected(monkeypatch) -> None:
    for key in _R2_ENV:
        monkeypatch.delenv(key, raising=False)

    res = asyncio.run(CloudHealthService.check_r2_storage())

    assert res["status"] == "not_configured"


def test_r2_bad_credentials_are_reported_as_error(monkeypatch) -> None:
    _configure_fake_r2(monkeypatch)
    captured: dict[str, str] = {}

    def fake_head(url: str, **kwargs) -> httpx.Response:
        captured["url"] = str(url)
        return httpx.Response(403)

    monkeypatch.setattr(cloud_config.httpx, "head", fake_head)

    res = asyncio.run(CloudHealthService.check_r2_storage())

    assert res["status"] == "error"
    assert res["http_status"] == 403
    assert "credentials" in res["message"].lower()
    assert captured["url"].startswith("https://testaccount.r2.cloudflarestorage.com/photocad-test")
    assert "X-Amz-Signature=" in captured["url"]


def test_r2_unreachable_service_are_reported_as_error(monkeypatch) -> None:
    _configure_fake_r2(monkeypatch)

    def fake_head(url: str, **kwargs) -> httpx.Response:
        raise httpx.ConnectError("network unreachable")

    monkeypatch.setattr(cloud_config.httpx, "head", fake_head)

    res = asyncio.run(CloudHealthService.check_r2_storage())

    assert res["status"] == "error"
    assert "network unreachable" in res["message"]


def test_full_cloud_diagnostics():
    report = asyncio.run(CloudHealthService.get_full_diagnostics())
    assert "status" in report
    assert "cloud_tiers" in report
    assert "database_supabase" in report["cloud_tiers"]
    assert "cache_redis_upstash" in report["cloud_tiers"]
    assert "storage_cloudflare_r2" in report["cloud_tiers"]
    assert "compute_modal_gpu" in report["cloud_tiers"]


def test_full_diagnostics_propagates_tier_errors(monkeypatch) -> None:
    async def fake_r2() -> dict[str, str]:
        return {"status": "error", "message": "bad credentials"}

    monkeypatch.setattr(CloudHealthService, "check_r2_storage", staticmethod(fake_r2))

    report = asyncio.run(CloudHealthService.get_full_diagnostics())

    assert report["status"] == "error"
    assert report["cloud_tiers"]["storage_cloudflare_r2"]["status"] == "error"
