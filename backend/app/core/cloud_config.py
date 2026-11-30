"""
PhotoCAD - Cloud Foundation Connectors & Health Diagnostics
Document ID: PCAD-SAD-002 (Zero-Heat Cloud-First Architecture)

Monitors connection health to:
1. Supabase (PostgreSQL 16 + pgvector)
2. Upstash / Redis 8.0+ (ARQ & LangGraph Checkpoints)
3. Cloudflare R2 (S3-Compatible Binary Blob Storage)
4. Modal Serverless GPU (NVIDIA L4 Cloud Compute)

Every configured tier is probed with a real request. Missing optional
credentials are reported as `not_configured`, never as a successful connection.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path
from time import perf_counter
from typing import Any, Dict
from urllib.parse import unquote

import httpx
from sqlalchemy import text

from app.core.cloud_auth import (
    detect_active_pipeline_engines,
    is_modal_configured,
    set_modal_deploy_cache,
)
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.services.r2_storage import R2StorageService


def _sqlite_path_from_url(url: str) -> Path:
    """Extracts the database file path from DATABASE_URL (Issue #13)."""
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if url.startswith(prefix):
            raw = unquote(url[len(prefix):]).split("?", 1)[0]
            path = Path(raw)
            if not path.is_absolute():
                path = (settings.BASE_DIR / path).resolve()
            return path
    raise ValueError(f"Unsupported SQLite DATABASE_URL: {url}")


class CloudHealthService:
    """Verifies connectivity to all 4 managed cloud tiers."""

    @staticmethod
    async def check_database() -> Dict[str, Any]:
        """Tests relational database (Supabase PostgreSQL / SQLite fallback) connectivity."""
        started = perf_counter()
        try:
            if "sqlite" in settings.DATABASE_URL:
                db_path = _sqlite_path_from_url(settings.DATABASE_URL)
                if not db_path.exists():
                    return {
                        "tier": "Warm (Relational & pgvector)",
                        "engine": "SQLite (Local Dev Fallback)",
                        "status": "error",
                        "path": str(db_path),
                        "message": "SQLite database file does not exist",
                        "latency_ms": round((perf_counter() - started) * 1000, 2),
                    }
                uri = f"{db_path.resolve().as_uri()}?mode=ro"
                conn = sqlite3.connect(uri, uri=True, timeout=2.0)
                try:
                    val = conn.execute("SELECT 1").fetchone()[0]
                finally:
                    conn.close()
                return {
                    "tier": "Warm (Relational & pgvector)",
                    "engine": "SQLite (Local Dev Fallback)",
                    "path": str(db_path),
                    "status": "connected" if val == 1 else "degraded",
                    "latency_ms": round((perf_counter() - started) * 1000, 2),
                }

            async with AsyncSessionLocal() as session:
                val = (await session.execute(text("SELECT 1"))).scalar()
            return {
                "tier": "Warm (Relational & pgvector)",
                "engine": "PostgreSQL (Supabase)",
                "status": "connected" if val == 1 else "degraded",
                "latency_ms": round((perf_counter() - started) * 1000, 2),
            }
        except Exception as exc:
            return {
                "tier": "Warm (Relational & pgvector)",
                "status": "error",
                "message": str(exc),
                "latency_ms": round((perf_counter() - started) * 1000, 2),
            }

    @staticmethod
    async def check_redis() -> Dict[str, Any]:
        """Tests Redis connectivity (Upstash / Redis Cloud)."""
        redis_url = os.getenv("REDIS_URL", "")
        base = {
            "tier": "Hot (ARQ Queue & Checkpoints)",
            "provider": "Upstash / Redis Cloud",
        }
        if not redis_url or "your-endpoint" in redis_url:
            return {
                **base,
                "status": "not_configured",
                "note": "Provide REDIS_URL in .env for production cluster connectivity.",
            }

        started = perf_counter()
        try:
            import redis.asyncio as aioredis

            client = aioredis.from_url(
                redis_url,
                socket_timeout=2,
                socket_connect_timeout=2,
            )
            try:
                await client.ping()
            finally:
                await client.aclose()
            return {
                **base,
                "status": "connected",
                "latency_ms": round((perf_counter() - started) * 1000, 2),
            }
        except Exception as exc:
            return {
                **base,
                "status": "error",
                "message": str(exc),
                "latency_ms": round((perf_counter() - started) * 1000, 2),
            }

    @staticmethod
    async def check_r2_storage() -> Dict[str, Any]:
        """Probes Cloudflare R2 with a real signed HEAD bucket request (Issue #13)."""
        storage = R2StorageService()
        base = {
            "tier": "Cold (Binary Blobs: .PNG, .PLY, .STEP, .STL)",
            "provider": "Cloudflare R2 (S3-Compatible)",
            "bucket": storage.bucket,
        }
        if not storage.is_r2_configured:
            return {
                **base,
                "status": "not_configured",
                "note": "Provide CLOUDFLARE_R2_ACCOUNT_ID, ACCESS_KEY_ID and SECRET_ACCESS_KEY in .env.",
            }

        def _head_bucket() -> int:
            url = storage.generate_presigned_url("", method="HEAD", expires_in=60)
            response = httpx.head(url, timeout=5.0, follow_redirects=False)
            return int(response.status_code)

        started = perf_counter()
        try:
            status_code = await asyncio.wait_for(asyncio.to_thread(_head_bucket), timeout=6.0)
            latency_ms = round((perf_counter() - started) * 1000, 2)
            if 200 <= status_code < 300:
                return {**base, "status": "connected", "http_status": status_code, "latency_ms": latency_ms}
            reason = (
                "Invalid or unauthorized R2 credentials"
                if status_code in (401, 403)
                else f"R2 bucket request failed with HTTP {status_code}"
            )
            return {
                **base,
                "status": "error",
                "http_status": status_code,
                "message": reason,
                "latency_ms": latency_ms,
            }
        except Exception as exc:
            return {
                **base,
                "status": "error",
                "message": f"R2 request failed: {exc}",
                "latency_ms": round((perf_counter() - started) * 1000, 2),
            }

    @staticmethod
    async def check_modal_gpu() -> Dict[str, Any]:
        """Tests Modal Serverless Cloud GPU health function."""
        base = {
            "tier": "Compute (Serverless Cloud GPU)",
            "provider": "Modal (NVIDIA L4 / A10G)",
            "target_gpu": "NVIDIA L4 (FP16 / BF16)",
        }
        if not is_modal_configured():
            return {
                **base,
                "status": "not_configured",
                "note": "Run 'modal setup' or set MODAL_TOKEN_ID/MODAL_TOKEN_SECRET in .env to run live SAM 2.1 + Open3D GPU.",
            }

        def _probe_modal() -> Dict[str, Any]:
            import modal
            try:
                fn = modal.Function.from_name("photocad-gpu", "run_full_cv_pipeline")
            except AttributeError:
                fn = modal.Function.lookup("photocad-gpu", "run_full_cv_pipeline")  # type: ignore[attr-defined]
            fn.hydrate()
            return {"deployed_app": "photocad-gpu", "function": "run_full_cv_pipeline"}

        try:
            res = await asyncio.wait_for(asyncio.to_thread(_probe_modal), timeout=5.0)
            set_modal_deploy_cache(True)
            return {
                **base,
                "provider": "Modal (NVIDIA L4 BF16)",
                "status": "connected",
                "remote_telemetry": res,
            }
        except Exception as exc:
            set_modal_deploy_cache(False)
            return {
                **base,
                "status": "not_deployed",
                "note": (
                    "Modal tokens loaded, but 'photocad-gpu' is not deployed. "
                    "Add a billing card at modal.com/settings/billing (free $30/mo credit) and run `modal deploy gpu_workers/modal_app.py`."
                ),
                "message": str(exc),
            }

    @classmethod
    async def get_full_diagnostics(cls) -> Dict[str, Any]:
        """Runs diagnostics across all 4 cloud tiers concurrently."""
        db_res, redis_res, r2_res, gpu_res = await asyncio.gather(
            cls.check_database(),
            cls.check_redis(),
            cls.check_r2_storage(),
            cls.check_modal_gpu(),
        )

        tiers = [db_res, redis_res, r2_res, gpu_res]
        statuses = [tier.get("status") for tier in tiers]
        if any(status == "error" for status in statuses):
            overall = "error"
        elif all(status == "connected" for status in statuses):
            overall = "healthy"
        elif any(status == "not_deployed" for status in statuses):
            overall = "partial"
        elif any(status == "not_configured" for status in statuses):
            overall = "local_fallback"
        else:
            overall = "degraded"

        return {
            "status": overall,
            "architecture": "Zero-Heat Cloud-First (PCAD-SAD-002)",
            "active_engines": detect_active_pipeline_engines(
                modal_deployed=gpu_res.get("status") == "connected"
            ),
            "cloud_tiers": {
                "database_supabase": db_res,
                "cache_redis_upstash": redis_res,
                "storage_cloudflare_r2": r2_res,
                "compute_modal_gpu": gpu_res,
            },
        }
