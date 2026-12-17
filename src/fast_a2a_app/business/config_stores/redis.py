"""Config store on the task store's Redis client.

Each record is a hash ``a2a:business_agent:{id}`` (``version``, ``record``); the set
``a2a:business_agents`` lists the ids. Writes are a Lua check-and-set on ``version``, so they are
atomic across replicas. No TTL: business agents live until deleted.
"""
from __future__ import annotations

import redis.asyncio as aioredis

from ..records import BusinessAgentRecord, VersionConflict

_INDEX = "a2a:business_agents"

# KEYS: record key, index key. ARGV: expected version ("" = create), new version, record json, id.
_PUT = """
local current = redis.call('HGET', KEYS[1], 'version')
if ARGV[1] == '' then
  if current then return 0 end
else
  if current ~= ARGV[1] then return 0 end
end
redis.call('HSET', KEYS[1], 'version', ARGV[2], 'record', ARGV[3])
redis.call('SADD', KEYS[2], ARGV[4])
return 1
"""

# KEYS: record key, index key. ARGV: expected version ("" = any), id. Returns 1 removed, 0 missing, -1 conflict.
_DELETE = """
local current = redis.call('HGET', KEYS[1], 'version')
if not current then return 0 end
if ARGV[1] ~= '' and current ~= ARGV[1] then return -1 end
redis.call('DEL', KEYS[1])
redis.call('SREM', KEYS[2], ARGV[2])
return 1
"""


def _key(id: str) -> str:
    return f"a2a:business_agent:{id}"


class RedisConfigStore:
    """Business agents in Redis, next to the tasks. Safe across replicas (Lua check-and-set)."""

    def __init__(self, client: aioredis.Redis) -> None:
        self._r = client

    @classmethod
    def from_url(cls, url: str) -> "RedisConfigStore":
        """A stand-alone config store on its own client (usually :func:`config_store_for` is used)."""
        return cls(aioredis.from_url(url, decode_responses=True))

    async def get(self, id: str) -> BusinessAgentRecord | None:
        text = await self._r.hget(_key(id), "record")
        return BusinessAgentRecord.from_json(text) if text else None

    async def list(self) -> list[BusinessAgentRecord]:
        ids = sorted(_text(i) for i in await self._r.smembers(_INDEX))
        records = []
        for id in ids:
            record = await self.get(id)
            if record is not None:
                records.append(record)
        return records

    async def put(self, record: BusinessAgentRecord, *, expected_version: int | None) -> BusinessAgentRecord:
        stored = record.with_version(1 if expected_version is None else expected_version + 1)
        ok = await self._r.eval(
            _PUT, 2, _key(record.id), _INDEX,
            "" if expected_version is None else str(expected_version), str(stored.version), stored.to_json(), record.id,
        )
        if int(ok) != 1:
            raise VersionConflict(
                f"business agent '{record.id}' " + ("already exists" if expected_version is None else "changed in the meantime")
            )
        return stored

    async def delete(self, id: str, *, expected_version: int | None = None) -> bool:
        result = int(await self._r.eval(
            _DELETE, 2, _key(id), _INDEX, "" if expected_version is None else str(expected_version), id))
        if result < 0:
            raise VersionConflict(f"business agent '{id}' changed in the meantime")
        return result == 1


def _text(value) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)
