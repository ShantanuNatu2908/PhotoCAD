"""Idempotent schema migrations shared by app startup and Alembic.

Having one implementation prevents `backend/app/core/database.py` startup DDL from
drifting away from `backend/migrations/*.sql` / Alembic revisions.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import inspect, text


def _table_exists(conn: Any, table: str) -> bool:
    return table in inspect(conn).get_table_names()


def _columns(conn: Any, table: str) -> set[str]:
    return {column["name"] for column in inspect(conn).get_columns(table)}


def _add_column(conn: Any, table: str, column: str, definition: str) -> None:
    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        return "'{}'"
    if isinstance(value, list):
        return "'[]'"
    return "'" + str(value).replace("'", "''") + "'"


def ensure_orm_columns(conn: Any, metadata: Any) -> None:
    """Adds every ORM column missing from a legacy table, using its declared default."""
    inspector = inspect(conn)
    existing_tables = set(inspector.get_table_names())
    for table_name, table in metadata.tables.items():
        if table_name not in existing_tables:
            continue  # create_all already created the whole table.
        existing_columns = {column["name"] for column in inspector.get_columns(table_name)}
        for column in table.columns:
            if column.name in existing_columns:
                continue
            column_type = column.type.compile(dialect=conn.dialect)
            default = None
            if column.server_default is not None:
                arg = column.server_default.arg
                default = getattr(arg, "text", None) or str(arg)
            elif column.default is not None and getattr(column.default, "is_scalar", False):
                default = _sql_literal(column.default.arg)

            ddl = f"ALTER TABLE {table_name} ADD COLUMN {column.name} {column_type}"
            if default is not None:
                ddl += f" DEFAULT {default}"
            if not column.nullable and default is not None and conn.dialect.name != "sqlite":
                ddl += " NOT NULL"
            conn.execute(text(ddl))


def ensure_scan_session_columns(conn: Any, dialect: str) -> None:
    """Adds Phase 3 scan columns to legacy SQLite databases."""
    if dialect != "sqlite" or not _table_exists(conn, "scan_sessions"):
        return
    existing = _columns(conn, "scan_sessions")
    migrations = {
        "status": "VARCHAR(32) DEFAULT 'capturing'",
        "calibration_json": "JSON",
        "geometry_report_json": "JSON",
        "ply_file": "VARCHAR(256)",
    }
    for column, definition in migrations.items():
        if column not in existing:
            _add_column(conn, "scan_sessions", column, definition)


def ensure_tenant_columns(conn: Any) -> None:
    """Adds tenant_id to legacy rows on SQLite and PostgreSQL."""
    for table in ("projects", "scan_sessions", "cad_generations"):
        if not _table_exists(conn, table):
            continue
        if "tenant_id" not in _columns(conn, table):
            _add_column(conn, table, "tenant_id", "VARCHAR(64) DEFAULT 'public' NOT NULL")
            conn.execute(text(f"UPDATE {table} SET tenant_id = 'public' WHERE tenant_id IS NULL"))
        try:
            conn.execute(text(
                f"CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id ON {table} (tenant_id)"
            ))
        except Exception:
            # Some engines reject IF NOT EXISTS; the column migration still succeeded.
            pass


def ensure_cad_generation_integrity(conn: Any) -> None:
    """Adds persisted telemetry columns and the unique (scan, version) constraint.

    Legacy rows with duplicate revisions are renumbered (newest duplicate gets the
    next free version) so the unique index can always be created without data loss.
    """
    if not _table_exists(conn, "cad_generations"):
        return

    existing = _columns(conn, "cad_generations")
    if "validation_metrics_json" not in existing:
        _add_column(conn, "cad_generations", "validation_metrics_json", "JSON")
    if "execution_mode" not in existing:
        _add_column(conn, "cad_generations", "execution_mode", "VARCHAR(64)")

    index_names = {index["name"] for index in inspect(conn).get_indexes("cad_generations")}
    if "uq_cad_generations_scan_version" in index_names:
        return

    seen: set[tuple[str, int]] = set()
    next_versions: dict[str, int] = {}
    rows = conn.execute(text(
        "SELECT id, scan_session_id, version FROM cad_generations "
        "ORDER BY scan_session_id, version, id"
    )).fetchall()
    for row in rows:
        key = (row.scan_session_id, row.version)
        if key in seen:
            if row.scan_session_id not in next_versions:
                next_versions[row.scan_session_id] = int(conn.execute(text(
                    "SELECT COALESCE(MAX(version), 0) FROM cad_generations WHERE scan_session_id = :sid"
                ), {"sid": row.scan_session_id}).scalar_one())
            next_versions[row.scan_session_id] += 1
            conn.execute(text(
                "UPDATE cad_generations SET version = :version WHERE id = :id"
            ), {"version": next_versions[row.scan_session_id], "id": row.id})
            seen.add((row.scan_session_id, next_versions[row.scan_session_id]))
        else:
            seen.add(key)

    conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_cad_generations_scan_version "
        "ON cad_generations (scan_session_id, version)"
    ))


def apply_all_sync(conn: Any, metadata: Any) -> None:
    """Brings any database (fresh or legacy) to the current ORM schema."""
    metadata.create_all(bind=conn)
    dialect = conn.dialect.name
    ensure_orm_columns(conn, metadata)
    ensure_scan_session_columns(conn, dialect)
    ensure_tenant_columns(conn)
    ensure_cad_generation_integrity(conn)
