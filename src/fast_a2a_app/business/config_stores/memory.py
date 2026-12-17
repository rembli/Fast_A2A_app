"""In-process config store. Business agents are lost on restart: dev, tests and demos only."""
from __future__ import annotations

import asyncio

from ..records import BusinessAgentRecord, VersionConflict


class MemoryConfigStore:
    """Business agents in a dict, guarded by one lock (single process)."""

    def __init__(self) -> None:
        self._records: dict[str, BusinessAgentRecord] = {}
        self._lock = asyncio.Lock()

    async def get(self, id: str) -> BusinessAgentRecord | None:
        return self._records.get(id)

    async def list(self) -> list[BusinessAgentRecord]:
        return [self._records[k] for k in sorted(self._records)]

    async def put(self, record: BusinessAgentRecord, *, expected_version: int | None) -> BusinessAgentRecord:
        async with self._lock:
            current = self._records.get(record.id)
            if expected_version is None:
                if current is not None:
                    raise VersionConflict(f"business agent '{record.id}' already exists")
                stored = record.with_version(1)
            else:
                if current is None or current.version != expected_version:
                    raise VersionConflict(f"business agent '{record.id}' changed in the meantime")
                stored = record.with_version(expected_version + 1)
            self._records[record.id] = stored
            return stored

    async def delete(self, id: str, *, expected_version: int | None = None) -> bool:
        async with self._lock:
            current = self._records.get(id)
            if current is None:
                return False
            if expected_version is not None and current.version != expected_version:
                raise VersionConflict(f"business agent '{id}' changed in the meantime")
            del self._records[id]
            return True
