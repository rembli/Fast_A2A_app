"""What an agent declares to offer business agents: :class:`BusinessAgents`."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping

ACL_KEYS = ("groups_manage", "groups_use", "groups_see")


class ConfigError(ValueError):
    """A business config value (or a command argument) is not acceptable. The message is shown to the caller."""


@dataclass(frozen=True)
class BusinessAgents:
    """The agent-specific part of business agents; the framework does the rest.

    ``schema``
        JSON Schema of ``business_config_value`` (an ``object`` schema). It is the form the AI Hub
        renders, it validates every value, and its ``default`` entries fill in what a value leaves out.
    ``validate``
        Optional semantic check, sync or async: ``validate(value, caller) -> value``. Runs after the
        schema check; returns the value to store (it may normalize it) or raises :class:`ConfigError`.
    ``owner``
        Owner of the foundational agent, and of business agents created without a signed-in user.
    ``acl``
        Default ACL (``groups_manage`` / ``groups_use`` / ``groups_see``: lists of group object ids,
        ``"*"`` = every caller the gate admits). A business agent's own ACL overrides it per key.
    ``admins`` / ``admin_roles``
        User e-mails, and app roles on the token (e.g. the AI Hub's service principal), that may
        manage every business agent.
    ``is_admin``
        Optional predicate ``is_admin(caller) -> bool`` for agent-specific administrators (checked
        after ``admins`` / ``admin_roles``; never consulted for anonymous callers).
    ``on_deleted``
        Optional hook, sync or async, ``on_deleted(id)`` after a business agent was deleted (e.g. to
        release what the agent keeps per business agent).
    ``groups``
        Optional resolver ``groups(caller) -> iterable of group ids``, sync or async. Defaults to the
        token's ``groups`` claim.
    ``commands``
        Answer the chat commands ``/create``, ``/config``, ``/settings``, ``/delete``, ``/agents`` before
        ``invoke`` runs. With ``False`` the agent can still run them itself, where it wants, with
        :meth:`BusinessAgentService.handle_command`.
    ``base_url``
        Public base URL of the agent (cards say ``{base_url}/{id}``). Defaults to the foundational
        card's interface URL without its ``/a2a``, else the request's own base URL.
    ``max_agents``
        Optional cap on the number of business agents.
    """

    schema: Mapping[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})
    validate: Callable[[dict, Any], dict | Awaitable[dict]] | None = None
    owner: str = ""
    acl: Mapping[str, list[str]] = field(
        default_factory=lambda: {"groups_manage": [], "groups_use": ["*"], "groups_see": ["*"]}
    )
    admins: tuple[str, ...] = ()
    admin_roles: tuple[str, ...] = ()
    is_admin: Callable[[Any], bool] | None = None
    on_deleted: Callable[[str], Any] | None = None
    groups: Callable[[Any], Any] | None = None
    commands: bool = True
    base_url: str | None = None
    max_agents: int | None = None

    def __post_init__(self) -> None:
        unknown = set(self.acl) - set(ACL_KEYS)
        if unknown:
            raise ValueError(f"BusinessAgents.acl: unknown key(s) {sorted(unknown)}; use {', '.join(ACL_KEYS)}")
        if self.schema.get("type", "object") != "object":
            raise ValueError("BusinessAgents.schema must describe an object")
        from jsonschema.validators import validator_for

        validator_for(self.schema).check_schema(self.schema)
