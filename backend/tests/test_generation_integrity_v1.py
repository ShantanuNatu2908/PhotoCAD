"""Data-integrity regressions: version allocation, durable telemetry, single-pass chamfer, Alembic."""

from __future__ import annotations

import asyncio
import io
import sqlite3
from pathlib import Path

import numpy as np
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.core.config import settings
from app.core.database import AsyncSessionLocal, init_db
from app.core.generation_versions import create_pending_generation
from app.main import app
from app.models.db_models import CadGeneration

asyncio.run(init_db())
client = TestClient(app)
BACKEND_DIR = Path(__file__).resolve().parents[1]
SIX_SIDES = ["front", "back", "left", "right", "top", "bottom"]


def _png() -> bytes:
    arr = np.full((240, 320, 3), 20, dtype=np.uint8)
    arr[50:190, 70:250] = [180, 200, 215]
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


def _prepare_scan() -> str:
    scan_id = client.post("/api/scans", json={"project_id": f"proj_integrity_{id(_png())}"}).json()["scan_id"]
    for side in SIX_SIDES:
        client.put(f"/api/scans/{scan_id}/views/{side}/upload", content=_png())
        client.post(f"/api/scans/{scan_id}/views/{side}/confirm", json={"blur_score": 185.0})
    client.post(f"/api/scans/{scan_id}/calibrate", json={
        "mode": "known_dimension",
        "reference_side": "front",
        "known_length_mm": 90.0,
        "point_a_px": [70.0, 120.0],
        "point_b_px": [250.0, 120.0],
    })
    return scan_id


def test_concurrent_version_allocation_produces_distinct_versions() -> None:
    scan_id = client.post("/api/scans", json={"project_id": "proj_version_race"}).json()["scan_id"]

    async def allocate() -> int:
        async with AsyncSessionLocal() as db:
            generation = await create_pending_generation(db, scan_id)
            return int(generation.version)  # type: ignore[arg-type]

    async def race() -> list[int]:
        return list(await asyncio.gather(allocate(), allocate()))

    versions = sorted(asyncio.run(race()))
    assert versions == [1, 2]


def test_validation_metrics_and_execution_mode_are_persisted() -> None:
    scan_id = _prepare_scan()
    generated = client.post(f"/api/scans/{scan_id}/generate").json()
    generation_id = generated["generation_id"]

    assert isinstance(generated["validation_metrics"], dict)
    assert generated["validation_metrics"]
    assert generated["execution_mode"] in ("zero_heat_ast_compiler", "modal_ocp_sandbox")
    assert generated["execution_is_real_cad"] == (generated["execution_mode"] == "modal_ocp_sandbox")

    async def read_from_new_session() -> tuple[dict, str]:
        async with AsyncSessionLocal() as db:
            row = await db.get(CadGeneration, generation_id)
            return dict(row.validation_metrics_json or {}), str(row.execution_mode or "")

    metrics, mode = asyncio.run(read_from_new_session())
    assert metrics
    assert mode == generated["execution_mode"]

    status = client.get(f"/api/generate/{generation_id}")
    assert status.status_code == 200
    assert status.json()["validation_metrics"]
    assert status.json()["execution_mode"] == mode


def test_preview_mode_is_labelled_when_modal_is_absent() -> None:
    scan_id = _prepare_scan()
    body = client.post(f"/api/scans/{scan_id}/generate").json()
    if body["execution_mode"] == "zero_heat_ast_compiler":
        assert body["execution_is_real_cad"] is False
        assert "Preview compiler" in body["execution_note"]
    else:
        assert body["execution_is_real_cad"] is True


def test_chamfer_finish_uses_one_pipeline_run() -> None:
    scan_id = _prepare_scan()
    result = client.post(f"/api/scans/{scan_id}/generate", json={"edge_finish": "chamfer"})
    assert result.status_code == 200
    body = result.json()
    assert body["revision"] == 1
    assert "CHAMFER_MM = 1.50" in body["code"]

    async def count_rows() -> int:
        from sqlalchemy import func, select

        from app.models.db_models import CadGeneration

        async with AsyncSessionLocal() as db:
            res = await db.execute(select(func.count()).select_from(CadGeneration).where(
                CadGeneration.scan_session_id == scan_id
            ))
            return int(res.scalar_one())

    assert asyncio.run(count_rows()) == 1


def _alembic_config(db_path: Path, script_location: Path) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(script_location))
    config.set_main_option("prepend_sys_path", str(BACKEND_DIR))
    return config


def test_alembic_upgrade_converges_fresh_and_legacy_databases(monkeypatch, tmp_path: Path) -> None:
    script_location = BACKEND_DIR / "alembic"
    fresh_path = tmp_path / "fresh.db"
    legacy_path = tmp_path / "legacy.db"

    # Legacy database: pre-telemetry schema with a duplicate revision number.
    with sqlite3.connect(legacy_path) as conn:
        conn.executescript(
            """
            CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, unit TEXT, created_at TEXT, updated_at TEXT);
            CREATE TABLE scan_sessions (id TEXT PRIMARY KEY, project_id TEXT, status TEXT, created_at TEXT);
            CREATE TABLE cad_generations (
                id TEXT PRIMARY KEY, scan_session_id TEXT, version INTEGER, status TEXT,
                created_at TEXT, error_log TEXT
            );
            INSERT INTO projects (id, name) VALUES ('p1', 'Legacy');
            INSERT INTO cad_generations (id, scan_session_id, version) VALUES ('old1', 's1', 1);
            INSERT INTO cad_generations (id, scan_session_id, version) VALUES ('old2', 's1', 1);
            """
        )

    original_url = settings.DATABASE_URL
    for db_path in (fresh_path, legacy_path):
        monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
        command.upgrade(_alembic_config(db_path, script_location), "head")
    monkeypatch.setattr(settings, "DATABASE_URL", original_url)

    def schema_snapshot(path: Path) -> tuple[dict[str, set[str]], set[str]]:
        engine = create_async_engine(f"sqlite+aiosqlite:///{path.as_posix()}")

        def inspect_sync(connection: object) -> tuple[dict[str, set[str]], set[str]]:
            i = inspect(connection)
            tables = {t: {c["name"] for c in i.get_columns(t)} for t in (
                "projects", "scan_sessions", "cad_generations"
            )}
            indexes = {idx["name"] for idx in i.get_indexes("cad_generations")}
            return tables, indexes

        async def read() -> tuple[dict[str, set[str]], set[str]]:
            async with engine.begin() as conn:
                return await conn.run_sync(inspect_sync)

        return asyncio.run(read())

    fresh_tables, fresh_indexes = schema_snapshot(fresh_path)
    legacy_tables, legacy_indexes = schema_snapshot(legacy_path)
    assert fresh_tables == legacy_tables
    assert "uq_cad_generations_scan_version" in fresh_indexes
    assert "uq_cad_generations_scan_version" in legacy_indexes
    assert {"validation_metrics_json", "execution_mode"} <= fresh_tables["cad_generations"]

    with sqlite3.connect(legacy_path) as conn:
        versions = [row[0] for row in conn.execute(
            "SELECT version FROM cad_generations WHERE scan_session_id = 's1' ORDER BY version"
        )]
    assert versions == [1, 2]
