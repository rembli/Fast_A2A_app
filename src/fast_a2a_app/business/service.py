"""The one service behind the Library routes and the chat commands: validation, access, versions, records.

Both entry points call the same methods, so a change made over HTTP and one made with ``/settings``
pass the same checks and produce the same record.
"""
from __future__ import annotations

import inspect
import logging
import re
from typing import Any, Callable

from a2a.types import AgentCard

from ..auth import Caller, apply_agent_card_security
from . import access
from .cards import (agent_card_patch, base_from_card, card_json, copy_card, extended_patch, merge_cards,
                    scoped_card)
from .context import BusinessAgent
from .records import BusinessAgentRecord, VersionConflict, utc_now
from .settings import ACL_KEYS, BusinessAgents, ConfigError

log = logging.getLogger(__name__)

ID_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
_ID = re.compile(rf"^{ID_PATTERN}$")
# Paths of the app itself; never a business agent id. The first segment of every other route is added.
RESERVED_IDS = frozenset({"a2a", ".well-known", "api", "health", "ready", "docs", "redoc", "openapi.json", "uploads",
                          "sandbox", "static", "assets", "default"})
PAYLOAD_KEYS = {"extendedAgentCard", "agentCard", "businessConfig"}


class ServiceError(Exception):
    status = 400

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class BadRequest(ServiceError):
    status = 400


class Unauthorized(ServiceError):
    status = 401


class Forbidden(ServiceError):
    status = 403


class NotFound(ServiceError):
    status = 404


class Conflict(ServiceError):
    status = 409


def who(caller: Caller) -> str:
    return caller.user_email or caller.app_id or caller.display


class BusinessAgentService:
    def __init__(self, settings: BusinessAgents, config_store, root_card: AgentCard, *, auth_settings=None,
                 reserved: Callable[[], set[str]] | None = None) -> None:
        from jsonschema.validators import validator_for

        self.settings = settings
        self.store = config_store
        self._auth_settings = auth_settings
        self._root_card = root_card
        self._reserved = reserved or (lambda: set())
        self._validator = validator_for(settings.schema)(settings.schema)

    # ── cards and views ────────────────────────────────────────────────────────
    @property
    def auth_on(self) -> bool:
        return access.auth_enabled(self._auth_settings)

    @property
    def root_card(self) -> AgentCard:
        """The foundational card as callers see it: security stamped, extended card advertised."""
        card = apply_agent_card_security(copy_card(self._root_card), self._auth_settings)
        card.capabilities.extended_agent_card = True
        return card

    def base(self, request_base: str = "") -> str:
        return (self.settings.base_url or base_from_card(self._root_card) or request_base or "").rstrip("/")

    def schema(self) -> dict[str, Any]:
        return dict(self.settings.schema)

    def defaults(self) -> dict[str, Any]:
        props = self.settings.schema.get("properties") or {}
        return {k: p["default"] for k, p in props.items() if isinstance(p, dict) and "default" in p}

    def effective_config(self, record: BusinessAgentRecord | None) -> dict[str, Any]:
        return {**self.defaults(), **(record.business_config_value if record else {})}

    def owner_of(self, record: BusinessAgentRecord | None) -> str:
        return (record.owner if record else "") or self.settings.owner

    def acl_of(self, record: BusinessAgentRecord | None) -> dict[str, list[str]]:
        acl = {k: list(self.settings.acl.get(k) or []) for k in ACL_KEYS}
        if record:
            acl.update({k: list(v) for k, v in (record.extended_card.get("acl") or {}).items() if k in ACL_KEYS})
        return acl

    def scoped_a2a_card(self, record: BusinessAgentRecord, base: str) -> AgentCard:
        return scoped_card(self.root_card, record, f"{base}/{record.id}/a2a/")

    def public_card(self, record: BusinessAgentRecord | None, base: str) -> dict[str, Any]:
        if record is None:
            return card_json(self.root_card, base)
        return card_json(self.scoped_a2a_card(record, base), f"{base}/{record.id}")

    def extended_extra(self, record: BusinessAgentRecord | None, base: str) -> dict[str, Any]:
        """What the authenticated extended card adds: the base ``url``, ``owner`` and ``acl``."""
        url = f"{base}/{record.id}" if record else base
        return {"url": url, "owner": self.owner_of(record), "acl": self.acl_of(record)}

    def view(self, record: BusinessAgentRecord, base: str) -> BusinessAgent:
        return BusinessAgent(id=record.id, config=self.effective_config(record), owner=self.owner_of(record),
                             acl=self.acl_of(record), card=self.public_card(record, base), record=record)

    def resource(self, record: BusinessAgentRecord, base: str) -> dict[str, Any]:
        return {
            "extendedAgentCard": {"owner": self.owner_of(record), "acl": self.acl_of(record)},
            "agentCard": self.public_card(record, base),
            "businessConfig": {"business_config_schema": self.schema(),
                               "business_config_value": dict(record.business_config_value)},
        }

    # ── ids and access ─────────────────────────────────────────────────────────
    def is_reserved(self, id: str) -> bool:
        return id in RESERVED_IDS or id in self._reserved()

    def check_id(self, id: str) -> None:
        if not _ID.match(id or "") or self.is_reserved(id):
            raise BadRequest("Business agent ids are letters, digits, '-' and '_', 1-128 characters, and must not "
                             "be a path of the agent itself.")

    async def allowed(self, caller: Caller, level: str, record: BusinessAgentRecord | None) -> bool:
        return await access.allowed(caller, level, owner=self.owner_of(record), acl=self.acl_of(record),
                                    settings=self.settings, enabled=self.auth_on)

    async def require(self, caller: Caller, level: str, record: BusinessAgentRecord | None) -> None:
        if await self.allowed(caller, level, record):
            return
        if caller.is_anonymous:
            raise Unauthorized("Sign in to do this.")
        name = f"'{record.id}'" if record else "the foundational agent"
        raise Forbidden(f"You may not {level} {name}; ask its owner ({self.owner_of(record) or 'unknown'}).")

    def require_identity(self, caller: Caller) -> None:
        if self.auth_on and caller.is_anonymous:
            raise Unauthorized("Creating or changing a business agent needs a signed-in caller.")

    async def get(self, id: str) -> BusinessAgentRecord | None:
        if not _ID.match(id or ""):
            return None
        return await self.store.get(id)

    async def get_for(self, id: str, caller: Caller, level: str) -> BusinessAgentRecord:
        record = await self.get(id)
        if record is None:
            raise NotFound(f"Business agent not found: {id}")
        await self.require(caller, level, record)
        return record

    async def visible(self, caller: Caller) -> list[BusinessAgentRecord]:
        return [r for r in await self.store.list() if await self.allowed(caller, "see", r)]

    # ── writes ─────────────────────────────────────────────────────────────────
    async def check_value(self, value: Any, caller: Caller) -> dict[str, Any]:
        """Schema check, then the agent's ``validate``; returns the value to store."""
        if not isinstance(value, dict):
            raise ConfigError("businessConfig.business_config_value must be an object.")
        errors = sorted(self._validator.iter_errors(value), key=lambda e: list(e.absolute_path))
        if errors:
            first = errors[0]
            where = ".".join(str(p) for p in first.absolute_path)
            raise ConfigError(f"{where + ': ' if where else ''}{first.message}")
        if self.settings.validate is not None:
            result = self.settings.validate(dict(value), caller)
            if inspect.isawaitable(result):
                result = await result
            if result is not None:
                value = result
        return dict(value)

    async def save(self, id: str, payload: Any, caller: Caller, *, base: str,
                   if_match: int | None = None) -> tuple[BusinessAgentRecord, bool]:
        """Create or update from a Library payload. Validates everything before writing anything."""
        self.check_id(id)
        if not isinstance(payload, dict) or not payload:
            raise BadRequest("The body must be a non-empty object.")
        unknown = set(payload) - PAYLOAD_KEYS
        if unknown:
            raise BadRequest(f"Unknown field(s): {', '.join(sorted(unknown))}.")
        self.require_identity(caller)
        existing = await self.store.get(id)
        if if_match is not None and (existing is None or existing.version != if_match):
            raise Conflict(f"Business agent '{id}' changed in the meantime (If-Match {if_match}); read it again.")
        if existing is not None:
            await self.require(caller, "manage", existing)
        try:
            agent = agent_card_patch(payload.get("agentCard"), root=self.root_card, scoped_url=f"{base}/{id}")
            extended = extended_patch(payload.get("extendedAgentCard"))
            value = None
            bc = payload.get("businessConfig")
            if bc is not None:
                if not isinstance(bc, dict) or "business_config_value" not in bc:
                    raise ConfigError("businessConfig.business_config_value is required.")
                value = await self.check_value(bc["business_config_value"], caller)
            elif existing is None:
                raise ConfigError("businessConfig.business_config_value is required to create a business agent.")
        except ConfigError as exc:
            log.warning("business agent '%s': rejected update from %s: %s", id, who(caller), exc)
            raise BadRequest(str(exc)) from exc
        if existing is None:
            extended.setdefault("owner", caller.user_email or self.settings.owner)
            if self.settings.max_agents is not None and len(await self.store.list()) >= self.settings.max_agents:
                raise BadRequest(f"This agent allows at most {self.settings.max_agents} business agents.")
        card, ext = merge_cards(existing, agent, extended)
        now = utc_now()
        record = BusinessAgentRecord(
            id=id,
            business_config_value=value if value is not None else dict(existing.business_config_value),
            agent_card=card, extended_card=ext,
            version=existing.version if existing else 0,
            created_at=existing.created_at if existing else now,
            created_by=existing.created_by if existing else who(caller),
            updated_at=now, updated_by=who(caller),
        )
        try:
            stored = await self.store.put(record, expected_version=existing.version if existing else None)
        except VersionConflict as exc:
            raise Conflict(f"Business agent '{id}' changed in the meantime; read it again.") from exc
        log.info("business agent '%s' %s by %s (version %d; config %s, card %s, extended %s)", id,
                 "created" if existing is None else "updated", who(caller), stored.version,
                 "set" if value is not None else "kept", sorted(agent), sorted(extended))
        return stored, existing is None

    async def set_value(self, id: str, value: dict[str, Any], caller: Caller) -> BusinessAgentRecord:
        """Replace the config value of an existing business agent (used by ``/settings``)."""
        record, _ = await self.save(id, {"businessConfig": {"business_config_value": value}}, caller,
                                    base=self.base())
        return record

    async def delete(self, id: str, caller: Caller, *, if_match: int | None = None) -> None:
        self.require_identity(caller)
        record = await self.get_for(id, caller, "manage")
        if if_match is not None and record.version != if_match:
            raise Conflict(f"Business agent '{id}' changed in the meantime (If-Match {if_match}); read it again.")
        try:
            if not await self.store.delete(id, expected_version=record.version):
                raise NotFound(f"Business agent not found: {id}")
        except VersionConflict as exc:
            raise Conflict(f"Business agent '{id}' changed in the meantime; read it again.") from exc
        log.info("business agent '%s' deleted by %s", id, who(caller))
        if self.settings.on_deleted is not None:
            result = self.settings.on_deleted(id)
            if inspect.isawaitable(result):
                await result

    async def handle_command(self, text: str, caller: Caller, business_agent=None) -> str | None:
        """The reply to a business-agent chat command (``/create``, ``/config``, ...), or ``None`` when
        ``text`` is not one. For agents that run the commands themselves (``BusinessAgents(commands=False)``)."""
        from . import commands

        return await commands.handle(self, text, caller, business_agent)

    def require_user(self, caller: Caller) -> None:
        """Chat changes need a signed-in user (or an administrator). An app token is not enough: a chat
        bridge calls with its own token on behalf of anyone in the room."""
        if self.auth_on and not caller.is_user and not access.is_admin(caller, self.settings):
            raise Unauthorized("Changing business agents from the chat needs a signed-in user.")
