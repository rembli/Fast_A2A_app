"""Cards of the foundational agent and of business agents, and validation of the AI Hub's ``agentCard`` /
``extendedAgentCard`` updates.

A business agent's card is the foundational card with the record's overrides laid over it (a copy; the
foundational card is never changed): ``name``, ``description``, ``iconUrl``, ``skills`` (a selection of
the foundational catalogue; skills tagged ``default`` are always in), ``capabilities.streaming``,
``capabilities.extensions``, ``defaultInputModes``, ``defaultOutputModes``. Its interfaces point at
``{base}/{id}/a2a/``. The ``url`` the AI Hub reads is the base without ``/a2a``: ``{base}/{id}``.
"""
from __future__ import annotations

from typing import Any

from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.types import AgentCard, AgentExtension

from .records import BusinessAgentRecord
from .settings import ACL_KEYS, ConfigError

TEXT_LIMITS = {"name": 100, "description": 1000, "iconUrl": 500}
AGENT_CARD_KEYS = set(TEXT_LIMITS) | {"url", "skills", "capabilities", "defaultInputModes", "defaultOutputModes"}
_EXTENSION_KEYS = {"uri", "description", "required", "params"}


def copy_card(card: AgentCard) -> AgentCard:
    out = AgentCard()
    out.CopyFrom(card)
    return out


def base_from_card(card: AgentCard) -> str | None:
    """The base URL a card's first interface implies (``…/a2a/`` without ``/a2a/``), or ``None``."""
    for interface in card.supported_interfaces:
        url = interface.url.rstrip("/")
        if url.endswith("/a2a"):
            return url[: -len("/a2a")]
    return None


def default_skill_ids(card: AgentCard) -> list[str]:
    return [s.id for s in card.skills if "default" in s.tags]


def scoped_card(root: AgentCard, record: BusinessAgentRecord, endpoint_url: str) -> AgentCard:
    """The A2A card of one business agent: ``root`` with the record's overrides, served at ``endpoint_url``."""
    card = copy_card(root)
    over = record.agent_card
    card.name = over.get("name") or f"{root.name} ({record.id})"
    if over.get("description"):
        card.description = over["description"]
    if over.get("iconUrl"):
        card.icon_url = over["iconUrl"]
    if "skills" in over:
        wanted = set(over["skills"]) | set(default_skill_ids(root))
        kept = [s for s in root.skills if s.id in wanted]  # ids no longer in the catalogue drop out
        del card.skills[:]
        card.skills.extend(kept)
    caps = over.get("capabilities") or {}
    if "streaming" in caps:
        card.capabilities.streaming = bool(caps["streaming"]) and root.capabilities.streaming
    if "extensions" in caps:
        del card.capabilities.extensions[:]
        card.capabilities.extensions.extend(AgentExtension(**_extension_kwargs(e)) for e in caps["extensions"])
    for key, attr in (("defaultInputModes", "default_input_modes"), ("defaultOutputModes", "default_output_modes")):
        if key in over:
            field = getattr(card, attr)
            del field[:]
            field.extend(over[key])
    for interface in card.supported_interfaces:
        interface.url = endpoint_url
    if not card.supported_interfaces:
        card.supported_interfaces.add(url=endpoint_url, protocol_binding="JSONRPC")
    return card


def _extension_kwargs(ext: dict) -> dict:
    from google.protobuf.struct_pb2 import Struct

    kwargs = {k: ext[k] for k in ("uri", "description", "required") if k in ext}
    if ext.get("params") is not None:
        params = Struct()
        params.update(ext["params"])
        kwargs["params"] = params
    return kwargs


def card_json(card: AgentCard, url: str) -> dict[str, Any]:
    """The card as the Library serves it: A2A JSON plus ``url``, the base the AI Hub appends ``/a2a`` to."""
    data = agent_card_to_dict(card)
    data["url"] = url
    return data


def acl_list(value: Any, key: str) -> list[str]:
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(g, str) for g in items):
        raise ConfigError(f"extendedAgentCard.acl.{key} must be a list of group ids.")
    return [g.strip() for g in items if g.strip()]


def extended_patch(data: Any) -> dict[str, Any]:
    """A validated ``extendedAgentCard`` update: ``owner`` and ``acl`` (per key; ``null`` keeps a key)."""
    if data is None:
        return {}
    if not isinstance(data, dict) or set(data) - {"owner", "acl"}:
        raise ConfigError("extendedAgentCard must be an object with only owner and acl.")
    out: dict[str, Any] = {}
    if data.get("owner") is not None:
        if not isinstance(data["owner"], str):
            raise ConfigError("extendedAgentCard.owner must be a string.")
        if data["owner"].strip():
            out["owner"] = data["owner"].strip()
    acl = data.get("acl")
    if acl is not None:
        if not isinstance(acl, dict) or set(acl) - set(ACL_KEYS):
            raise ConfigError(f"extendedAgentCard.acl must be an object with only {', '.join(ACL_KEYS)}.")
        out["acl"] = {k: acl_list(v, k) for k, v in acl.items() if v is not None}
    return out


def agent_card_patch(data: Any, *, root: AgentCard, scoped_url: str) -> dict[str, Any]:
    """A validated ``agentCard`` update. Text fields: an empty string removes the override. Lists
    (``skills``, modes, extensions) replace the saved value; ``[]`` is an explicit empty choice."""
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError("agentCard must be an object.")
    unknown = set(data) - AGENT_CARD_KEYS
    if unknown:
        raise ConfigError(f"agentCard: unsupported field(s) {', '.join(sorted(unknown))}.")
    url = data.get("url")
    if url is not None and str(url).rstrip("/") not in {scoped_url, f"{scoped_url}/a2a"}:
        raise ConfigError("agentCard.url must match the URL derived from the business agent id.")
    out: dict[str, Any] = {}
    for key, limit in TEXT_LIMITS.items():
        if data.get(key) is None:
            continue
        if not isinstance(data[key], str) or len(data[key]) > limit:
            raise ConfigError(f"agentCard.{key} must be a string of at most {limit} characters.")
        out[key] = data[key].strip()
    if "skills" in data:
        out["skills"] = _skill_selection(data["skills"], root)
    for key in ("defaultInputModes", "defaultOutputModes"):
        if key in data:
            value = data[key]
            if not isinstance(value, list) or not all(isinstance(m, str) for m in value):
                raise ConfigError(f"agentCard.{key} must be a list of strings.")
            out[key] = list(value)
    if "capabilities" in data:
        caps = _capabilities(data["capabilities"], root)
        if caps:
            out["capabilities"] = caps
    return out


def _skill_selection(value: Any, root: AgentCard) -> list[str]:
    if not isinstance(value, list):
        raise ConfigError("agentCard.skills must be a list of skills (objects with an id).")
    ids: list[str] = []
    for item in value:
        sid = item.get("id") if isinstance(item, dict) else item if isinstance(item, str) else None
        if not isinstance(sid, str) or not sid:
            raise ConfigError("agentCard.skills: every skill needs an id.")
        if sid in ids:
            raise ConfigError(f"agentCard.skills: duplicate skill id {sid!r}.")
        ids.append(sid)
    known = {s.id for s in root.skills}
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise ConfigError(f"agentCard.skills: unknown skill id(s) {', '.join(unknown)}.")
    missing = [i for i in default_skill_ids(root) if i not in ids]
    if missing:
        raise ConfigError(f"agentCard.skills: default skill(s) {', '.join(missing)} cannot be deselected.")
    return ids


def _capabilities(value: Any, root: AgentCard) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError("agentCard.capabilities must be an object.")
    unknown = set(value) - {"streaming", "extensions"}
    if unknown:
        raise ConfigError(f"agentCard.capabilities: only streaming and extensions can be set, not {', '.join(sorted(unknown))}.")
    out: dict[str, Any] = {}
    if "streaming" in value:
        if not isinstance(value["streaming"], bool):
            raise ConfigError("agentCard.capabilities.streaming must be true or false.")
        if value["streaming"] and not root.capabilities.streaming:
            raise ConfigError("agentCard.capabilities.streaming: the foundational agent does not stream.")
        out["streaming"] = value["streaming"]
    if "extensions" in value:
        exts = value["extensions"]
        if not isinstance(exts, list):
            raise ConfigError("agentCard.capabilities.extensions must be a list.")
        for ext in exts:
            if (not isinstance(ext, dict) or set(ext) - _EXTENSION_KEYS or not isinstance(ext.get("uri"), str)
                    or not ext["uri"] or not isinstance(ext.get("description", ""), str)
                    or not isinstance(ext.get("required", False), bool)
                    or not isinstance(ext.get("params", {}), (dict, type(None)))):
                raise ConfigError("agentCard.capabilities.extensions: each item is {uri, description?, required?, params?}.")
        out["extensions"] = exts
    return out


def merge_cards(record: BusinessAgentRecord | None, agent: dict[str, Any], extended: dict[str, Any]) -> tuple[dict, dict]:
    """The record's cards with an update applied (fields replace; ACL merges per key; capabilities per key)."""
    card = dict(record.agent_card) if record else {}
    for key, value in agent.items():
        if key == "capabilities":
            card["capabilities"] = {**(card.get("capabilities") or {}), **value}
        else:
            card[key] = value
    card = {k: v for k, v in card.items() if v != ""}  # an empty text resets the override
    ext = dict(record.extended_card) if record else {}
    if "owner" in extended:
        ext["owner"] = extended["owner"]
    if "acl" in extended:
        ext["acl"] = {**(ext.get("acl") or {}), **extended["acl"]}
    return card, ext
