"""Business agents: stored configurations of a foundational agent, each with its own card, owner,
access groups and A2A endpoint (the AI Hub Agent Library contract).

Turn them on with :func:`mount_business_agents`; read the active one in agent code with
:func:`get_business_agent` (or :func:`current_business_agent` in tools).
"""
from .config_stores import (
    ConfigStore,
    MemoryConfigStore,
    MongoConfigStore,
    PostgresConfigStore,
    RedisConfigStore,
    SqliteConfigStore,
    config_store_for,
)
from .context import BusinessAgent, current_business_agent, get_business_agent
from .mount import mount_business_agents
from .records import BusinessAgentRecord, VersionConflict
from .service import BusinessAgentService
from .settings import BusinessAgents, ConfigError

__all__ = [
    "BusinessAgent",
    "BusinessAgentRecord",
    "BusinessAgentService",
    "BusinessAgents",
    "ConfigError",
    "ConfigStore",
    "MemoryConfigStore",
    "MongoConfigStore",
    "PostgresConfigStore",
    "RedisConfigStore",
    "SqliteConfigStore",
    "VersionConflict",
    "config_store_for",
    "current_business_agent",
    "get_business_agent",
    "mount_business_agents",
]
