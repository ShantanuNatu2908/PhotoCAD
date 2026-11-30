"""Tenant-checked asset downloads replacing the public `/storage` mount."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_asset_tenant
from app.core.tenancy import find_owned
from app.models.db_models import CadGeneration, ScanSession

router = APIRouter(prefix="/assets", tags=["Assets"], dependencies=[Depends(get_asset_tenant)])

_MEDIA_TYPES = {
    ".png": "image/png",
    ".ply": "application/octet-stream",
    ".step": "application/step",
    ".stp": "application/step",
    ".stl": "model/stl",
    ".dxf": "application/dxf",
    ".py": "text/x-python",
    ".json": "application/json",
}


def _allowed_directories() -> dict[str, Path]:
    return {
        "uploads": settings.UPLOADS_DIR,
        "processed_edges": settings.PROCESSED_DIR,
        "cad_exports": settings.EXPORTS_DIR,
    }


def _resolve_asset_path(kind: str, owner_id: str, filename: str) -> Path | None:
    directories = _allowed_directories()
    if kind not in directories:
        return None

    base = directories[kind]
    relative = Path(filename)
    if relative.is_absolute() or ".." in relative.parts:
        return None

    # Generation exports are stored flat as {generation_id}.{ext}; point clouds
    # are stored under {scan_id}/fused_cloud.ply. Support both canonical shapes.
    candidates = [base / owner_id / relative]
    if kind == "cad_exports":
        candidates.append(base / relative)

    for candidate in candidates:
        resolved = candidate.resolve()
        root = base.resolve()
        if resolved.is_relative_to(root) and resolved.is_file():
            return resolved
    return None


@router.get("/{kind}/{owner_id}/{filename:path}")
async def download_owned_asset(
    kind: str,
    owner_id: str,
    filename: str,
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    """Streams an asset only after verifying the requesting tenant owns it."""
    if kind in ("uploads", "processed_edges"):
        owner = await find_owned(db, ScanSession, owner_id)
    elif kind == "cad_exports":
        owner = await find_owned(db, CadGeneration, owner_id)
        if owner is None:
            owner = await find_owned(db, ScanSession, owner_id)
    else:
        owner = None

    if owner is None:
        raise HTTPException(status_code=404, detail="Asset not found")

    asset_path = _resolve_asset_path(kind, owner_id, filename)
    if asset_path is None:
        raise HTTPException(status_code=404, detail="Asset not found")

    return FileResponse(
        path=asset_path,
        media_type=_MEDIA_TYPES.get(asset_path.suffix.lower(), "application/octet-stream"),
        filename=asset_path.name,
    )
