"""config_stores — where business agents are kept.

A config store is its own component with its own protocol (:class:`ConfigStore`), but it runs on the
**database of the task store**: the same SQLite file and writer lock, Postgres pool, Redis client or
Mongo database. :func:`config_store_for` builds the matching one from a task store, which is what
:func:`~fast_a2a_app.mount_business_agents` does unless it is given a ``config_store``.

One module per backend, like the task stores:

* :class:`MemoryConfigStore`   — a dict; business agents are lost on restart (dev, tests, demos).
* :class:`SqliteConfigStore`   — table ``a2a_business_agents`` in the task store's SQLite file.
* :class:`PostgresConfigStore` — table ``a2a_business_agents`` (jsonb) on the task store's pool.
* :class:`RedisConfigStore`    — hash ``a2a:business_agent:{id}`` + set ``a2a:business_agents``.
* :class:`MongoConfigStore`    — collection ``business_agents`` in the task store's database.

Records never expire. Every write is conditional on the version the writer read, so two replicas
cannot overwrite each other's changes (:class:`VersionConflict`).
"""
from __future__ import annotations

from typing import Protocol

from ..records import BusinessAgentRecord, VersionConflict
from .memory import MemoryConfigStore
from .mongo import MongoConfigStore
from .postgres import PostgresConfigStore
from .redis import RedisConfigStore
from .sqlite import SqliteConfigStore


class ConfigStore(Protocol):
    """Persistence of business agents. Implement it to keep them somewhere else."""

    async def get(self, id: str) -> BusinessAgentRecord | None:
        """The record, or ``None``."""
        ...

    async def list(self) -> list[BusinessAgentRecord]:
        """Every record, ordered by id."""
        ...

    async def put(self, record: BusinessAgentRecord, *, expected_version: int | None) -> BusinessAgentRecord:
        """Write ``record`` and return it with its new version.

        ``expected_version=None`` creates the record and fails if it exists; a number updates it only
        if the stored version is exactly that. A lost race raises :class:`VersionConflict`.
        """
        ...

    async def delete(self, id: str, *, expected_version: int | None = None) -> bool:
        """Remove the record; ``False`` if it did not exist. With ``expected_version``, only that
        version is removed (:class:`VersionConflict` otherwise)."""
        ...


def config_store_for(task_store) -> ConfigStore:
    """The config store that runs on ``task_store``'s database (connection, pool, client)."""
    from ...server.task_stores import (
        MemoryTaskStore,
        MongoTaskStore,
        PostgresTaskStore,
        RedisTaskStore,
        SqliteTaskStore,
    )

    if isinstance(task_store, SqliteTaskStore):
        return SqliteConfigStore(task_store.connection, lock=task_store.write_lock)
    if isinstance(task_store, PostgresTaskStore):
        return PostgresConfigStore(task_store.pool)
    if isinstance(task_store, RedisTaskStore):
        return RedisConfigStore(task_store.client)
    if isinstance(task_store, MongoTaskStore):
        return MongoConfigStore(task_store.database)
    if isinstance(task_store, MemoryTaskStore) or task_store is None:
        return MemoryConfigStore()
    raise TypeError(
        f"No config store for {type(task_store).__name__}; pass config_store= to mount_business_agents "
        "(any object implementing the ConfigStore protocol)."
    )


__all__ = [
    "BusinessAgentRecord",
    "ConfigStore",
    "MemoryConfigStore",
    "MongoConfigStore",
    "PostgresConfigStore",
    "RedisConfigStore",
    "SqliteConfigStore",
    "VersionConflict",
    "config_store_for",
]
