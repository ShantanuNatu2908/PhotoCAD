"""Atomic generation-revision allocation (Issue #11).

`latest.version + 1` is not safe under concurrent requests. Every caller inserts a
pending row inside its own transaction and retries when the database rejects a
duplicate `(scan_session_id, version)`.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.tenancy import apply_tenant, scoped
from app.models.db_models import CadGeneration

_MAX_ATTEMPTS = 5


async def create_pending_generation(db: AsyncSession, scan_id: str) -> Any:
    """Inserts a new generation with a unique, sequential version for the scan."""
    for attempt in range(_MAX_ATTEMPTS):
        result = await db.execute(scoped(
            select(CadGeneration.version)
            .where(CadGeneration.scan_session_id == scan_id)
            .order_by(CadGeneration.version.desc()),
            CadGeneration,
        ))
        latest_version = result.scalars().first()
        version = int(latest_version) + 1 if latest_version is not None else 1

        generation = apply_tenant(CadGeneration(
            scan_session_id=scan_id,
            version=version,
            status="pending",
        ))
        db.add(generation)
        try:
            await db.commit()
            await db.refresh(generation)
            return generation
        except (IntegrityError, OperationalError) as exc:
            await db.rollback()
            if attempt == _MAX_ATTEMPTS - 1:
                raise HTTPException(
                    status_code=409,
                    detail="Could not allocate a unique generation version; retry the request",
                ) from exc
            await asyncio.sleep(0.01 * (attempt + 1))

    raise HTTPException(status_code=409, detail="Generation version allocation failed")  # pragma: no cover
