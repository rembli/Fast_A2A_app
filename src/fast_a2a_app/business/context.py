"""The business agent a request runs as: :func:`get_business_agent` / :func:`current_business_agent`."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from .records import BusinessAgentRecord


@dataclass(frozen=True)
class BusinessAgent:
    """A business agent as the agent code sees it.

    ``config`` is the stored value merged over the schema defaults; ``owner`` and ``acl`` are the
    effective ones (the record's, else the :class:`BusinessAgents` defaults); ``card`` is the public
    card (JSON, ``url`` = ``{base}/{id}``); ``record`` is what the config store keeps.
    """

    id: str
    config: dict[str, Any]
    owner: str
    acl: dict[str, list[str]]
    card: dict[str, Any] = field(repr=False)
    record: BusinessAgentRecord = field(repr=False)


_current: ContextVar[BusinessAgent | None] = ContextVar("fast_a2a_app.business_agent", default=None)


def get_business_agent(context) -> BusinessAgent | None:
    """The business agent behind an A2A ``RequestContext``; ``None`` on the foundational endpoint."""
    call_context = getattr(context, "call_context", None)
    state = getattr(call_context, "state", None) or {}
    agent = state.get("business_agent") if hasattr(state, "get") else None
    return agent if isinstance(agent, BusinessAgent) else None


def current_business_agent() -> BusinessAgent | None:
    """The business agent of the request being executed (for tools and helpers), or ``None``.

    Set by the framework around ``invoke`` / ``stream_invoke``; tasks spawned inside inherit it.
    """
    return _current.get()
