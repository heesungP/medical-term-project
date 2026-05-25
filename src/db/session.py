from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from src.config import settings
from src.db.models import Base

engine = create_async_engine(settings.database_url, future=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await _ensure_column(conn, "prescription", "kind", "VARCHAR(16) DEFAULT 'drug'")
        await _ensure_column(conn, "ingredient", "daily_amount", "VARCHAR(64)")


async def _ensure_column(conn, table: str, column: str, col_def: str) -> None:
    cols = await conn.exec_driver_sql(f"PRAGMA table_info({table})")
    col_names = {row[1] for row in cols.fetchall()}
    if column not in col_names:
        await conn.exec_driver_sql(
            f"ALTER TABLE {table} ADD COLUMN {column} {col_def}"
        )


@asynccontextmanager
async def get_session() -> AsyncIterator[AsyncSession]:
    session = SessionLocal()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()
