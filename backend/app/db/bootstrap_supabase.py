"""
Build the full schema on an empty Postgres (Supabase) database. Safe to re-run.

    cd backend
    python -m app.db.bootstrap_supabase

Reads DATABASE_URL from backend/.env. Creates the ORM tables (models.py) plus the indexes DDL.sql adds,
runs every ensure_*_schema, then enables RLS on all public tables. The backend connects as `postgres`, which
bypasses RLS; with RLS on and no policies, Supabase's public Data API (anon/authenticated) sees nothing.
"""
import asyncio

from sqlalchemy import text

from app.db.database import AsyncSessionLocal, engine
from app.db import models  # noqa: F401  (registers the ORM tables on Base)
from app.db.database import Base
from app.db.desk_schema import ensure_desk_schema
from app.db.epochs_schema import ensure_epochs_schema
from app.db.gf_schema import ensure_gf_schema
from app.db.goforge_schema import ensure_goforge_schema
from app.db.model_artifacts_schema import ensure_model_artifacts_schema
from app.db.radar_schema import ensure_radar_schema

# Partial/sorted indexes from DDL.sql that models.py does not declare
EXTRA_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_tokens_status_launch ON tokens (status, launched_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_tokens_pending_poll ON tokens (last_polled_at) WHERE status = 'pending'",
    "CREATE INDEX IF NOT EXISTS idx_tokens_crossed ON tokens (crossed_10k_at DESC) WHERE crossed_10k_at IS NOT NULL",
]

ENABLE_RLS_ALL = """
DO $$
DECLARE t record;
BEGIN
    FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t.tablename);
    END LOOP;
END $$;
"""


def server_default_statements(dialect) -> list[str]:
    """ALTER ... SET DEFAULT for every ORM server_default. create_all skips tables that already exist,
    and raw-SQL INSERTs (wallet sync, seeders) rely on these defaults for NOT NULL columns."""
    compiler = dialect.ddl_compiler(dialect, None)
    out = []
    for table in Base.metadata.sorted_tables:
        for col in table.columns:
            if col.server_default is not None:
                out.append(f'ALTER TABLE {table.name} ALTER COLUMN {col.name} '
                           f'SET DEFAULT {compiler.get_column_default_string(col)}')
    return out


async def main() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        for stmt in EXTRA_INDEXES + server_default_statements(conn.dialect):
            await conn.execute(text(stmt))
    print("ORM tables + indexes + defaults: ok")

    # Order matters: desk_schema puts a trigger on golem_trade_decisions, which epochs_schema creates
    for ensure in (ensure_epochs_schema, ensure_desk_schema, ensure_goforge_schema, ensure_gf_schema,
                   ensure_radar_schema, ensure_model_artifacts_schema):
        async with AsyncSessionLocal() as db:
            await ensure(db)
        print(f"{ensure.__name__}: ok")

    async with engine.begin() as conn:
        await conn.execute(text(ENABLE_RLS_ALL))
        tables = (await conn.execute(text(
            "SELECT tablename, rowsecurity FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        ))).all()
    off = [t for t, rls in tables if not rls]
    print(f"{len(tables)} tables in public, RLS off on: {off or 'none'}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
