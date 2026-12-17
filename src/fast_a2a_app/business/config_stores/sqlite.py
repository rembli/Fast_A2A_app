"""Config store in the task store's SQLite file: table ``a2a_business_agents``.

It shares the task store's ``aiosqlite`` connection **and its write lock**, so both components keep
SQLite's single-writer rule and their statements never interleave inside one transaction.
"""
from __future__ import annotations

import asyncio

import aiosqlite

from ..records import BusinessAgentRecord, VersionConflict

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS a2a_business_agents (
    id          TEXT PRIMARY KEY,
    version     INTEGER NOT NULL,
    record_json TEXT NOT NULL
);
"""


class SqliteConfigStore:
    """Business agents in SQLite, next to the tasks."""

    def __init__(self, connection: aiosqlite.Connection, *, lock: asyncio.Lock | None = None) -> None:
        self._db = connection
        self._lock = lock or asyncio.Lock()
        self._schema_ready = False

    @classmethod
    async def from_path(cls, path: str) -> "SqliteConfigStore":
        """A stand-alone config store on its own connection (usually :func:`config_store_for` is used)."""
        store = cls(await aiosqlite.connect(path))
        await store.ensure_schema()
        return store

    async def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        async with self._lock:
            if not self._schema_ready:
                await self._db.executescript(_SCHEMA_SQL)
                await self._db.commit()
                self._schema_ready = True

    async def get(self, id: str) -> BusinessAgentRecord | None:
        await self.ensure_schema()
        async with self._db.execute("SELECT record_json FROM a2a_business_agents WHERE id = ?", (id,)) as cursor:
            row = await cursor.fetchone()
        return BusinessAgentRecord.from_json(row[0]) if row else None

    async def list(self) -> list[BusinessAgentRecord]:
        await self.ensure_schema()
        async with self._db.execute("SELECT record_json FROM a2a_business_agents ORDER BY id") as cursor:
            rows = await cursor.fetchall()
        return [BusinessAgentRecord.from_json(r[0]) for r in rows]

    async def put(self, record: BusinessAgentRecord, *, expected_version: int | None) -> BusinessAgentRecord:
        await self.ensure_schema()
        async with self._lock:
            if expected_version is None:
                stored = record.with_version(1)
                cursor = await self._db.execute(
                    "INSERT OR IGNORE INTO a2a_business_agents (id, version, record_json) VALUES (?, ?, ?)",
                    (stored.id, stored.version, stored.to_json()),
                )
            else:
                stored = record.with_version(expected_version + 1)
                cursor = await self._db.execute(
                    "UPDATE a2a_business_agents SET version = ?, record_json = ? WHERE id = ? AND version = ?",
                    (stored.version, stored.to_json(), stored.id, expected_version),
                )
            changed = cursor.rowcount
            await self._db.commit()
        if changed != 1:
            raise VersionConflict(
                f"business agent '{record.id}' " + ("already exists" if expected_version is None else "changed in the meantime")
            )
        return stored

    async def delete(self, id: str, *, expected_version: int | None = None) -> bool:
        await self.ensure_schema()
        async with self._lock:
            if expected_version is None:
                cursor = await self._db.execute("DELETE FROM a2a_business_agents WHERE id = ?", (id,))
                removed = cursor.rowcount
                await self._db.commit()
                return removed == 1
            cursor = await self._db.execute(
                "DELETE FROM a2a_business_agents WHERE id = ? AND version = ?", (id, expected_version))
            removed = cursor.rowcount
            await self._db.commit()
            if removed == 1:
                return True
            async with self._db.execute("SELECT 1 FROM a2a_business_agents WHERE id = ?", (id,)) as c:
                exists = await c.fetchone()
        if exists:
            raise VersionConflict(f"business agent '{id}' changed in the meantime")
        return False
