"""Who may see, use and manage a business agent.

Order of checks: the owner always passes; then ``admins`` (e-mails), ``admin_roles`` (app roles on
the token) and the ``is_admin`` predicate; then the ACL. ``groups_manage`` implies use and see, ``groups_use`` implies see. ``"*"``
in a list matches every caller the gate admitted. Managing always needs a verified identity; an
anonymous caller never manages. With sign-in off (no gate) every check passes.
"""
from __future__ import annotations

import inspect
from typing import Any, Mapping

from ..auth import Caller
from .settings import BusinessAgents

LEVELS = ("see", "use", "manage")
_KEYS_FOR = {"see": ("groups_see", "groups_use", "groups_manage"), "use": ("groups_use", "groups_manage"),
             "manage": ("groups_manage",)}


def auth_enabled(auth_settings=None) -> bool:
    """Whether the bearer gate is on (explicit settings, else what :func:`install_auth` resolved)."""
    if auth_settings is None:
        from .. import auth

        auth_settings = auth._INSTALLED_SETTINGS
    return bool(auth_settings is not None and auth_settings.enabled)


def same_person(caller: Caller, who: str) -> bool:
    who = (who or "").strip().lower()
    if not who or caller.is_anonymous:
        return False
    ids = {caller.user_email, caller.user_id, caller.app_id if caller.is_app else None}
    return who in {str(i).lower() for i in ids if i}


async def caller_groups(caller: Caller, settings: BusinessAgents) -> set[str]:
    if caller.is_anonymous:
        return set()
    if settings.groups is not None:
        found = settings.groups(caller)
        if inspect.isawaitable(found):
            found = await found
        return {str(g) for g in (found or ())}
    claim = caller.claims.get("groups") or ()
    return {str(g) for g in ([claim] if isinstance(claim, str) else claim)}


def is_admin(caller: Caller, settings: BusinessAgents) -> bool:
    if caller.is_anonymous:
        return False
    if any(same_person(caller, a) for a in settings.admins):
        return True
    if set(caller.roles) & set(settings.admin_roles):
        return True
    return bool(settings.is_admin is not None and settings.is_admin(caller))


async def allowed(caller: Caller, level: str, *, owner: str, acl: Mapping[str, Any], settings: BusinessAgents,
                  enabled: bool) -> bool:
    """Whether ``caller`` has ``level`` (``see`` / ``use`` / ``manage``) on an agent with this owner and ACL."""
    if level not in LEVELS:
        raise ValueError(level)
    if not enabled:
        return True
    if same_person(caller, owner) or is_admin(caller, settings):
        return True
    if level == "manage" and caller.is_anonymous:
        return False
    listed = {str(g) for key in _KEYS_FOR[level] for g in (acl.get(key) or ())}
    if "*" in listed:
        return True
    return bool(listed & await caller_groups(caller, settings))
