"""The stored business agent: one record per id, versioned for optimistic concurrency."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import Any


class VersionConflict(Exception):
    """A conditional write lost: the record was created, changed or deleted in the meantime."""


def utc_now() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class BusinessAgentRecord:
    """One business agent as the config store keeps it.

    ``business_config_value`` is what the AI Hub (or ``/create``) stored, without schema defaults.
    ``agent_card`` holds the public card overrides (``name``, ``description``, ``iconUrl``, ``skills``,
    ``capabilities``, ``defaultInputModes``, ``defaultOutputModes``); ``extended_card`` the ``owner``
    and the ``acl`` (``groups_manage`` / ``groups_use`` / ``groups_see``). ``version`` starts at 1 and
    grows by one with every write; the config store sets it.
    """

    id: str
    business_config_value: dict[str, Any] = field(default_factory=dict)
    agent_card: dict[str, Any] = field(default_factory=dict)
    extended_card: dict[str, Any] = field(default_factory=dict)
    version: int = 0
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str = ""

    @property
    def owner(self) -> str:
        return str(self.extended_card.get("owner") or "")

    def with_version(self, version: int) -> "BusinessAgentRecord":
        return replace(self, version=version)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), separators=(",", ":"), sort_keys=True)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BusinessAgentRecord":
        known = {f: data[f] for f in cls.__dataclass_fields__ if f in data}
        return cls(**known)

    @classmethod
    def from_json(cls, text: str | bytes) -> "BusinessAgentRecord":
        return cls.from_dict(json.loads(text))
