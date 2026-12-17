"""Config store on the task store's Postgres pool: table ``a2a_business_agents`` (jsonb)."""
from __future__ import annotations

import asyncpg

from ..records import BusinessAgentRecord, VersionConflict

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS a2a_business_agents (
    id          TEXT PRIMARY KEY,
    version     INTEGER NOT NULL,
    record_json JSONB NOT NULL
);
"""


class PostgresConfigStore:
    """Business agents in Postgres, next to the tasks. Safe across replicas (conditional writes)."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool
        self._schema_ready = False

    @classmethod
    async def from_dsn(cls, dsn: str) -> "PostgresConfigStore":
        """A stand-alone config store on its own pool (usually :func:`config_store_for` is used)."""
        store = cls(await asyncpg.create_pool(dsn))
        await store.ensure_schema()
        return store

    async def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        async with self._pool.acquire() as connection:
            await connection.execute(_SCHEMA_SQL)
        self._schema_ready = True

    async def get(self, id: str) -> BusinessAgentRecord | None:
        await self.ensure_schema()
        async with self._pool.acquire() as connection:
            text = await connection.fetchval("SELECT record_json::text FROM a2a_business_agents WHERE id = $1", id)
        return BusinessAgentRecord.from_json(text) if text else None

    async def list(self) -> list[BusinessAgentRecord]:
        await self.ensure_schema()
        async with self._pool.acquire() as connection:
            rows = await connection.fetch("SELECT record_json::text AS r FROM a2a_business_agents ORDER BY id")
        return [BusinessAgentRecord.from_json(row["r"]) for row in rows]

    async def put(self, record: BusinessAgentRecord, *, expected_version: int | None) -> BusinessAgentRecord:
        await self.ensure_schema()
        async with self._pool.acquire() as connection:
            if expected_version is None:
                stored = record.with_version(1)
                status = await connection.execute(
                    "INSERT INTO a2a_business_agents (id, version, record_json) VALUES ($1, $2, $3::jsonb) "
                    "ON CONFLICT (id) DO NOTHING",
                    stored.id, stored.version, stored.to_json(),
                )
            else:
                stored = record.with_version(expected_version + 1)
                status = await connection.execute(
                    "UPDATE a2a_business_agents SET version = $1, record_json = $2::jsonb WHERE id = $3 AND version = $4",
                    stored.version, stored.to_json(), stored.id, expected_version,
                )
        if not status.endswith(" 1"):  # "INSERT 0 1" / "UPDATE 1"
            raise VersionConflict(
                f"business agent '{record.id}' " + ("already exists" if expected_version is None else "changed in the meantime")
            )
        return stored

    async def delete(self, id: str, *, expected_version: int | None = None) -> bool:
        await self.ensure_schema()
        async with self._pool.acquire() as connection:
            if expected_version is None:
                status = await connection.execute("DELETE FROM a2a_business_agents WHERE id = $1", id)
                return status == "DELETE 1"
            status = await connection.execute(
                "DELETE FROM a2a_business_agents WHERE id = $1 AND version = $2", id, expected_version)
            if status == "DELETE 1":
                return True
            exists = await connection.fetchval("SELECT 1 FROM a2a_business_agents WHERE id = $1", id)
        if exists:
            raise VersionConflict(f"business agent '{id}' changed in the meantime")
        return False
