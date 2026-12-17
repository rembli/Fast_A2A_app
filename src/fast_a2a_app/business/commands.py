"""Chat commands for business agents, answered before the agent's ``invoke`` runs.

* ``/create <id> [key=value ...]`` — foundational endpoint; the caller becomes the owner.
* ``/config [<id>]``               — the effective config (defaults marked); ``groups_see``.
* ``/settings <key> [value]``      — business agent endpoint; owner / ``groups_manage``; no value = default.
* ``/delete <id>``                 — foundational endpoint; owner / ``groups_manage``.
* ``/agents``                      — the business agents the caller may see.

They run on the same :class:`BusinessAgentService` as the Library routes. Anything else (including
``/help`` and the agent's own commands) goes to the agent unchanged.
"""
from __future__ import annotations

import json
import shlex
from typing import Any

from ..auth import Caller
from .context import BusinessAgent
from .service import BusinessAgentService, ServiceError
from .settings import ConfigError

COMMANDS = ("/create", "/config", "/settings", "/delete", "/agents")
HELP = (
    "Business agents:\n"
    "- `/create <id> [key=value ...]` create a business agent (you become its owner)\n"
    "- `/config [<id>]` show a configuration\n"
    "- `/settings <key> [value]` change a setting of this business agent (no value: back to the default)\n"
    "- `/delete <id>` delete a business agent\n"
    "- `/agents` list the business agents you can see"
)


def is_command(text: str) -> bool:
    word = (text or "").strip().split(maxsplit=1)[0:1]
    return bool(word) and word[0].lower() in COMMANDS


def _fmt(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def coerce(service: BusinessAgentService, key: str, raw: str) -> Any:
    """A command argument converted to the type the schema declares for ``key``."""
    props = service.settings.schema.get("properties") or {}
    if props and key not in props and service.settings.schema.get("additionalProperties") is False:
        raise ConfigError(f"Unknown setting '{key}'. Settings: {', '.join(sorted(props))}.")
    kind = (props.get(key) or {}).get("type")
    kinds = kind if isinstance(kind, list) else [kind]
    try:
        if "boolean" in kinds:
            lowered = raw.strip().lower()
            if lowered in ("true", "yes", "on", "1"):
                return True
            if lowered in ("false", "no", "off", "0"):
                return False
            raise ValueError
        if "integer" in kinds:
            return int(raw)
        if "number" in kinds:
            return float(raw)
        if "array" in kinds:
            return [p.strip() for p in raw.split(",") if p.strip()]
        if "object" in kinds:
            return json.loads(raw)
    except ValueError as exc:
        raise ConfigError(f"'{raw}' is not a valid {'/'.join(k for k in kinds if k)} for {key}.") from exc
    return raw


def describe(service: BusinessAgentService, agent_id: str | None, value: dict[str, Any]) -> str:
    defaults = service.defaults()
    props = service.settings.schema.get("properties") or {}
    keys = list(props) + [k for k in value if k not in props]
    lines = [f"Configuration of `{agent_id}`:" if agent_id else "Defaults of new business agents:"]
    for key in keys:
        if key in value:
            lines.append(f"- {key}: {_fmt(value[key])}")
        elif key in defaults:
            lines.append(f"- {key}: {_fmt(defaults[key])} (default)")
        else:
            lines.append(f"- {key}: (not set)")
    return "\n".join(lines) if len(lines) > 1 else lines[0] + " (no settings)"


async def handle(service: BusinessAgentService, text: str, caller: Caller, scoped: BusinessAgent | None) -> str | None:
    """The reply to a business-agent command, or ``None`` when ``text`` is not one."""
    if not is_command(text):
        return None
    try:
        args = shlex.split(text.strip())
    except ValueError:
        args = text.strip().split()
    name, args = args[0].lower(), args[1:]
    try:
        return await _run(service, name, args, caller, scoped)
    except (ServiceError, ConfigError) as exc:
        return f"{name}: {getattr(exc, 'detail', None) or exc}"


async def _run(service, name: str, args: list[str], caller: Caller, scoped: BusinessAgent | None) -> str:
    base = service.base()
    if name in ("/create", "/delete", "/agents") and scoped is not None:
        return f"{name} works on the foundational agent only; this endpoint is the business agent `{scoped.id}`."
    if name in ("/create", "/settings", "/delete") and (name != "/settings" or args):
        service.require_user(caller)
    if name == "/create":
        if not args:
            return "Usage: /create <id> [key=value ...]"
        agent_id, value = args[0], {}
        for pair in args[1:]:
            key, sep, raw = pair.partition("=")
            if not sep or not key:
                return f"/create: '{pair}' is not key=value."
            value[key] = coerce(service, key, raw)
        record, _ = await service.save(agent_id, {"businessConfig": {"business_config_value": value}}, caller, base=base)
        return (f"Created business agent `{record.id}` (owner {service.owner_of(record) or 'unknown'}).\n"
                f"Endpoint: {base}/{record.id}/a2a\n\n" + describe(service, record.id, record.business_config_value))
    if name == "/config":
        agent_id = args[0] if args else (scoped.id if scoped else None)
        if agent_id is None:
            return describe(service, None, {})
        record = await service.get_for(agent_id, caller, "see")
        return describe(service, record.id, record.business_config_value)
    if name == "/settings":
        if scoped is None:
            return "/settings works on a business agent's endpoint (`/{id}/a2a`); create one with /create."
        if not args:
            return describe(service, scoped.id, scoped.record.business_config_value) + "\n\nUsage: /settings <key> [value]"
        key, raw = args[0], " ".join(args[1:])
        record = await service.get_for(scoped.id, caller, "manage")
        value = dict(record.business_config_value)
        if raw == "":
            value.pop(key, None)
        else:
            value[key] = coerce(service, key, raw)
        record = await service.set_value(scoped.id, value, caller)
        return f"Saved.\n\n" + describe(service, record.id, record.business_config_value)
    if name == "/delete":
        if len(args) != 1:
            return "Usage: /delete <id>"
        await service.delete(args[0], caller)
        return f"Deleted business agent `{args[0]}`."
    # /agents
    records = await service.visible(caller)
    if not records:
        return "No business agents you can see. Create one with /create <id>."
    return "Business agents:\n" + "\n".join(
        f"- `{r.id}` {r.agent_card.get('name') or ''} (owner {service.owner_of(r) or 'unknown'}) {base}/{r.id}/a2a"
        for r in records)
