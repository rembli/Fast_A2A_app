"""Config store in the task store's Mongo database: collection ``business_agents``."""
from __future__ import annotations

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo.errors import DuplicateKeyError

from ..records import BusinessAgentRecord, VersionConflict


class MongoConfigStore:
    """Business agents in MongoDB, next to the tasks. Safe across replicas (conditional writes on ``version``)."""

    def __init__(self, database: AsyncIOMotorDatabase) -> None:
        self._agents = database["business_agents"]

    @classmethod
    def from_uri(cls, uri: str, database_name: str = "fast_a2a") -> "MongoConfigStore":
        """A stand-alone config store on its own client (usually :func:`config_store_for` is used)."""
        return cls(AsyncIOMotorClient(uri)[database_name])

    @staticmethod
    def _doc(record: BusinessAgentRecord) -> dict:
        return {"_id": record.id, "version": record.version, "record": record.to_dict()}

    async def get(self, id: str) -> BusinessAgentRecord | None:
        doc = await self._agents.find_one({"_id": id})
        return BusinessAgentRecord.from_dict(doc["record"]) if doc else None

    async def list(self) -> list[BusinessAgentRecord]:
        return [BusinessAgentRecord.from_dict(doc["record"]) async for doc in self._agents.find().sort("_id", 1)]

    async def put(self, record: BusinessAgentRecord, *, expected_version: int | None) -> BusinessAgentRecord:
        if expected_version is None:
            stored = record.with_version(1)
            try:
                await self._agents.insert_one(self._doc(stored))
            except DuplicateKeyError as exc:
                raise VersionConflict(f"business agent '{record.id}' already exists") from exc
            return stored
        stored = record.with_version(expected_version + 1)
        result = await self._agents.replace_one({"_id": record.id, "version": expected_version}, self._doc(stored))
        if result.matched_count != 1:
            raise VersionConflict(f"business agent '{record.id}' changed in the meantime")
        return stored

    async def delete(self, id: str, *, expected_version: int | None = None) -> bool:
        query = {"_id": id} if expected_version is None else {"_id": id, "version": expected_version}
        result = await self._agents.delete_one(query)
        if result.deleted_count == 1:
            return True
        if expected_version is not None and await self._agents.find_one({"_id": id}, {"_id": 1}):
            raise VersionConflict(f"business agent '{id}' changed in the meantime")
        return False
