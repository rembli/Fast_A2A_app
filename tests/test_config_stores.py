"""Config stores (0.17.0): one contract, five backends, each on its task store's database.

Postgres, Redis and Mongo run when their URL is set, else they are skipped:
``FA2A_TEST_POSTGRES_DSN``, ``FA2A_TEST_REDIS_URL``, ``FA2A_TEST_MONGO_URI``.
"""

import asyncio
import os
import uuid

import pytest
import pytest_asyncio
from a2a.types import Task, TaskState, TaskStatus

from fast_a2a_app.business.config_stores import (
    MemoryConfigStore,
    MongoConfigStore,
    PostgresConfigStore,
    RedisConfigStore,
    SqliteConfigStore,
    VersionConflict,
    config_store_for,
)
from fast_a2a_app.business.records import BusinessAgentRecord
from fast_a2a_app.server.task_stores import (
    MemoryTaskStore,
    MongoTaskStore,
    PostgresTaskStore,
    RedisTaskStore,
    SqliteTaskStore,
)

BACKENDS = ["memory", "sqlite", "postgres", "redis", "mongo"]


async def _task_store(kind):
    if kind == "memory":
        return MemoryTaskStore(), None
    if kind == "sqlite":
        store = await SqliteTaskStore.from_path(":memory:")
        return store, store.close
    if kind == "postgres":
        dsn = os.environ.get("FA2A_TEST_POSTGRES_DSN") or pytest.skip("FA2A_TEST_POSTGRES_DSN not set")
        store = await PostgresTaskStore.from_dsn(dsn)
        async with store.pool.acquire() as c:
            await c.execute("DROP TABLE IF EXISTS a2a_business_agents")
        return store, store.pool.close
    if kind == "redis":
        url = os.environ.get("FA2A_TEST_REDIS_URL") or pytest.skip("FA2A_TEST_REDIS_URL not set")
        store = RedisTaskStore.from_url(url)
        await store.client.flushdb()
        return store, store.client.aclose
    if kind == "mongo":
        uri = os.environ.get("FA2A_TEST_MONGO_URI") or pytest.skip("FA2A_TEST_MONGO_URI not set")
        store = await MongoTaskStore.from_uri(uri, database_name=f"fa2a_test_{uuid.uuid4().hex[:8]}")
        async def drop():
            await store._client.drop_database(store.database.name)
        return store, drop
    raise AssertionError(kind)


@pytest_asyncio.fixture(params=BACKENDS)
async def stores(request):
    task_store, close = await _task_store(request.param)
    yield task_store, config_store_for(task_store)
    if close:
        await close()


def _record(id="sales", **value):
    return BusinessAgentRecord(id=id, business_config_value=value or {"project": "p1"},
                               agent_card={"name": "Sales"}, extended_card={"owner": "boss@x", "acl": {"groups_use": ["*"]}},
                               created_by="boss@x")


def test_config_store_for_matches_the_backend():
    assert isinstance(config_store_for(MemoryTaskStore()), MemoryConfigStore)
    assert isinstance(config_store_for(None), MemoryConfigStore)
    with pytest.raises(TypeError):
        config_store_for(object())


@pytest.mark.asyncio
async def test_create_read_list(stores):
    _, cs = stores
    assert await cs.get("sales") is None and await cs.list() == []
    created = await cs.put(_record(), expected_version=None)
    assert created.version == 1
    got = await cs.get("sales")
    assert got == created and got.business_config_value == {"project": "p1"} and got.owner == "boss@x"
    await cs.put(_record("alpha"), expected_version=None)
    assert [r.id for r in await cs.list()] == ["alpha", "sales"]


@pytest.mark.asyncio
async def test_create_twice_conflicts(stores):
    _, cs = stores
    await cs.put(_record(), expected_version=None)
    with pytest.raises(VersionConflict):
        await cs.put(_record(project="other"), expected_version=None)
    assert (await cs.get("sales")).business_config_value == {"project": "p1"}


@pytest.mark.asyncio
async def test_update_needs_the_current_version(stores):
    _, cs = stores
    v1 = await cs.put(_record(), expected_version=None)
    v2 = await cs.put(_record(project="p2"), expected_version=v1.version)
    assert v2.version == 2 and (await cs.get("sales")).business_config_value == {"project": "p2"}
    with pytest.raises(VersionConflict):                                       # a stale writer loses
        await cs.put(_record(project="stale"), expected_version=v1.version)
    with pytest.raises(VersionConflict):                                       # an update needs a record
        await cs.put(_record("ghost"), expected_version=1)
    assert (await cs.get("sales")).version == 2


@pytest.mark.asyncio
async def test_concurrent_updates_one_wins(stores):
    _, cs = stores
    v1 = await cs.put(_record(), expected_version=None)
    results = await asyncio.gather(*(cs.put(_record(project=f"p{i}"), expected_version=v1.version) for i in range(5)),
                                   return_exceptions=True)
    wins = [r for r in results if isinstance(r, BusinessAgentRecord)]
    assert len(wins) == 1 and all(isinstance(r, VersionConflict) for r in results if r not in wins)
    assert (await cs.get("sales")) == wins[0]


@pytest.mark.asyncio
async def test_delete(stores):
    _, cs = stores
    v1 = await cs.put(_record(), expected_version=None)
    with pytest.raises(VersionConflict):
        await cs.delete("sales", expected_version=v1.version + 1)
    assert await cs.delete("sales", expected_version=v1.version) is True
    assert await cs.get("sales") is None and await cs.list() == []
    assert await cs.delete("sales") is False
    await cs.put(_record(), expected_version=None)                              # the id is free again
    assert await cs.delete("sales") is True


@pytest.mark.asyncio
async def test_shares_the_database_with_its_task_store(stores):
    """Tasks and business agents side by side on one connection, neither disturbing the other."""
    task_store, cs = stores
    task = Task(id="t1", context_id="c1", status=TaskStatus(state=TaskState.TASK_STATE_WORKING))
    await task_store.save(task)
    await asyncio.gather(cs.put(_record(), expected_version=None), task_store.save(task))
    assert (await task_store.get("t1")).id == "t1" and (await cs.get("sales")).version == 1
    await task_store.delete("t1")
    assert await cs.get("sales") is not None


@pytest.mark.asyncio
async def test_sqlite_survives_reopen(tmp_path):
    path = str(tmp_path / "a2a.db")
    store = await SqliteTaskStore.from_path(path)
    await config_store_for(store).put(_record(), expected_version=None)
    await store.close()
    again = await SqliteTaskStore.from_path(path)
    assert (await config_store_for(again).get("sales")).business_config_value == {"project": "p1"}
    await again.close()


def test_stand_alone_constructors_exist():
    assert all(hasattr(c, m) for c, m in ((SqliteConfigStore, "from_path"), (PostgresConfigStore, "from_dsn"),
                                          (RedisConfigStore, "from_url"), (MongoConfigStore, "from_uri")))
