"""
agent.py — Team Desk: a foundational agent that teams turn into their own business agents.

No LLM and no API key: the agent answers from its configuration, so you can watch the
configuration change the behaviour. Each business agent (``/{id}/a2a``) has its own team name,
greeting and ticket queue; the foundational agent (``/a2a``) runs with the schema defaults.
"""
from __future__ import annotations

import os

from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill

from fast_a2a_app import ConfigError, current_business_agent, get_business_agent, get_caller

BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:8000").rstrip("/")

# The form the AI Hub renders for a new business agent, and what every config value is checked against.
CONFIG_SCHEMA = {
    "type": "object",
    "title": "Team Desk",
    "properties": {
        "team": {"type": "string", "title": "Team name", "minLength": 2, "maxLength": 60},
        "greeting": {"type": "string", "title": "Greeting", "default": "Hello"},
        "queue": {"type": "string", "title": "Ticket queue", "pattern": "^[A-Z]{2,6}$",
                  "description": "Upper-case queue key, e.g. OPS"},
        "max_open": {"type": "integer", "title": "Open tickets per person", "default": 3, "minimum": 1},
    },
    "required": ["team", "queue"],
    "additionalProperties": False,
}

KNOWN_QUEUES = {"OPS", "HR", "FIN", "IT"}


async def check_config(value: dict, caller) -> dict:
    """The semantic check the schema cannot express. Return the value to store, or raise ConfigError."""
    if value["queue"] not in KNOWN_QUEUES:
        raise ConfigError(f"Unknown queue {value['queue']}; use one of {', '.join(sorted(KNOWN_QUEUES))}.")
    return {**value, "team": value["team"].strip()}


agent_card = AgentCard(
    name="Team Desk",
    description="Takes requests for a team's ticket queue. Create one per team with /create.",
    version="0.1.0",
    supported_interfaces=[AgentInterface(url=f"{BASE_URL}/a2a/", protocol_binding="JSONRPC", protocol_version="1.0")],
    capabilities=AgentCapabilities(streaming=False),
    default_input_modes=["text"],
    default_output_modes=["text"],
    skills=[
        AgentSkill(id="request", name="Take a request", description="Files a request in the team's queue.",
                   tags=["default"]),
        AgentSkill(id="status", name="Queue status", description="How many requests are open.", tags=["status"]),
    ],
)


def _queue_label() -> str:
    """Tools and helpers read the active business agent without a context argument."""
    agent = current_business_agent()
    return agent.config["queue"] if agent else "(no queue: create a business agent first)"


async def invoke(prompt: str, context) -> str:
    agent = get_business_agent(context)            # None on the foundational endpoint
    who = get_caller(context).display
    if agent is None:
        return (f"Hello {who}. I am the foundational Team Desk. Create a desk for your team with "
                "`/create <id> team=\"My team\" queue=OPS`, then talk to it at /<id>/a2a.")
    cfg = agent.config
    return (f"{cfg['greeting']} {who}, this is the {cfg['team']} desk. "
            f"I filed your request in queue {_queue_label()} (limit {cfg['max_open']} open per person): "
            f"{context.get_user_input()}")
