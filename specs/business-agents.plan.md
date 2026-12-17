# Plan: business agents in fast_a2a_app

Status: phases 1–4 implemented (0.17.0); phase 5 (task-agent migration) open

## Why

The AI Hub creates a *business agent* from a *foundational agent*. A business agent is a stored configuration with its own
card, owner, access groups and A2A endpoint at `{base}/{id}/a2a`. The AI Hub drives this through the Agent Library
contract, which every foundational agent has to serve. Today each agent implements that contract by hand: Golem,
sancho-panza, task-agent, and every agent on `ai_hub_sdk_agents`. Small details (id rules, a trailing slash, the
extended card) have broken in each implementation separately.

fast_a2a_app should serve the contract once:

- **Optional.** An agent without business agents is unchanged. One extra call turns the feature on.
- **A config store on the same database as the task store.** No second database, no blob storage. The config store is
  its own component, but it runs on the task store's connection, in whichever backend the agent already uses (memory,
  SQLite, Postgres, Redis, Mongo).
- **The agent only declares what is specific to it:** the config schema, an optional semantic check of a config value,
  and the default owner and ACL. Routes, storage, cards, access control and per-instance A2A endpoints are the
  framework's job.

## How it will be used

```python
from fast_a2a_app import (BusinessAgents, SqliteTaskStore, build_a2a_app, get_business_agent,
                          mount_a2a, mount_business_agents)

store = await SqliteTaskStore.from_path("data/a2a.db")

async def run(prompt, context):
    agent = get_business_agent(context)          # None on the foundational endpoint
    project = agent.config["ado_project_url"] if agent else DEFAULT_PROJECT
    ...

a2a = build_a2a_app(agent_card=card, stream_invoke=build_stream_invoke(run), task_store=store)
mount_a2a(app, a2a)                              # foundational agent: /a2a

mount_business_agents(app, a2a, BusinessAgents(  # optional: /{id}, /{id}/a2a, schema, cards ...
    schema=CONFIG_SCHEMA,                        # JSON Schema of business_config_value
    validate=check_config,                       # optional: async (value, caller) -> value, raises ConfigError
    owner="ai.hub@henkel.com",                   # defaults for the foundational agent and new business agents
    acl={"groups_manage": ["..."], "groups_use": ["*"], "groups_see": ["*"]},
))
```

- `mount_business_agents` builds a config store on the A2A app's task-store database by default (`config_store=`
  overrides it).
- Each business agent gets its own A2A endpoint built from the same `build_a2a_app` arguments. Card fields come from the
  record (name, description, icon, skill selection, url `{base}/{id}`).
- The agent code reads the active business agent with `get_business_agent(context)` (or `current_business_agent()` in
  tools), like `get_caller`. It gets `id`, `config` (the value merged with the schema defaults), `owner`, `acl` and
  `card`.
- The authenticated extended card (owner + ACL) is wired automatically for the foundational agent and every business
  agent; no `extended_card_extra` needed.

## The contract served

The route set the AI Hub uses, aligned with `ai_hub_sdk_agents` (spec 004/006/008) and Golem:

| Route | Purpose | Access |
|---|---|---|
| `GET /.well-known/business-config-schema.json` (also below `/a2a/` and `/{id}/a2a/`) | the form the AI Hub renders | public |
| `GET /.well-known/agent.json`, `/{id}/.well-known/agent.json` (+ `agent-card.json`) | public cards; scoped `url` = `{base}/{id}` | public |
| `GET /.well-known/health`, `/{id}/.well-known/health` | health | public |
| `POST /{id}` | create (201 + `Location`; needs `businessConfig.business_config_value`) or partial update (200) from any non-empty subset of `extendedAgentCard`, `agentCard`, `businessConfig` | owner, then `groups_manage`; create: any verified caller |
| `GET /{id}` | `{extendedAgentCard, agentCard, businessConfig}` | owner / `groups_manage` |
| `GET /{id}/business-config.json` | `{business_config_schema, business_config_value}` | owner / `groups_manage` |
| `DELETE /{id}` | remove the business agent (tasks are kept until their TTL) | owner / `groups_manage` |
| `POST /a2a`, `POST /{id}/a2a` · `agent/getAuthenticatedExtendedCard` | card + `owner` + `acl` | `groups_see` |
| `POST /{id}/a2a` (all other methods) | the business agent's A2A endpoint | `groups_use` + the gate's caller policy |

Rules taken over from the SDK:

- **`agentCard` fields:** `name`, `description`, `iconUrl`, `skills` (a selection of the foundational catalogue by id;
  defaults are always included), `capabilities.streaming`, `defaultInputModes`, `defaultOutputModes`, and `url` (only
  as an assertion of the derived URL).
- **Updates merge** field by field and ACL lists merge per key. The config value is replaced as a whole and validated
  against the schema, then by `validate`.
- **Optimistic concurrency:** every record carries a version. `GET` returns it as `ETag`; `POST` honours `If-Match` and
  answers a lost race with 409, never overwriting the winner.
- **Ids:** one path segment of letters, digits, `-`, `_`, at most 128 characters, no `.`. Ids that are paths of the app
  itself are reserved: `a2a`, `.well-known`, `api`, `health`, `ready`, `docs`, `redoc`, `openapi.json`, `uploads`,
  `sandbox`, plus the first segment of every other mount.

## Under the hood

### Storage: a config store on the task store's database

The business configs live in a **config store**: its own component with its own protocol, next to the task store and
independent of it in code. It **shares the underlying database** with the task store: the same SQLite file, Postgres
pool, Redis client or Mongo database. It is built from the task store, which hands over its connection:

```python
config_store = config_store_for(task_store)      # SqliteTaskStore -> SqliteConfigStore on the same connection, ...
```

`mount_business_agents` does exactly this when no `config_store=` is passed, so an agent normally never touches it.
An agent can also build one directly (`SqliteConfigStore.from_path(...)`, `PostgresConfigStore.from_dsn(...)`) or
plug in its own implementation of the protocol.

```python
class ConfigStore(Protocol):
    async def get(self, id: str) -> BusinessAgentRecord | None: ...
    async def list(self) -> list[BusinessAgentRecord]: ...
    async def put(self, record: BusinessAgentRecord, *, expected_version: int | None) -> BusinessAgentRecord: ...
        # expected_version None = create-if-absent; raises VersionConflict on a lost race
    async def delete(self, id: str, *, expected_version: int | None = None) -> bool: ...
```

`BusinessAgentRecord`: `id`, `business_config_value`, `agent_card` (overrides), `extended_card` (`owner`, `acl`),
`version`, `created_at`, `created_by`, `updated_at`, `updated_by`. No TTL: business agents live until deleted.

| Config store | Shares with the task store | Where | Conditional write |
|---|---|---|---|
| `MemoryConfigStore` | the process | a dict | in-process lock |
| `SqliteConfigStore` | the `aiosqlite` connection (same file, same writer lock) | table `a2a_business_agents`, JSON columns | `UPDATE … WHERE version = ?` in a transaction |
| `PostgresConfigStore` | the `asyncpg` pool | table `a2a_business_agents`, jsonb | `UPDATE … WHERE version = $n` / `INSERT … ON CONFLICT DO NOTHING` |
| `RedisConfigStore` | the Redis client | hash `a2a:business_agent:{id}` + set `a2a:business_agents` | Lua check-and-set on `version` |
| `MongoConfigStore` | the database handle | collection `business_agents` | `update_one({_id, version})`, unique `_id` |

- **What the task stores need:** each task-store class exposes its connection to `config_store_for`, through a small
  read-only accessor. The SQLite store also shares its write lock, so both components respect SQLite's single-writer
  rule. Nothing else in the task stores changes.
- **Schema and lifecycle:** each config store creates its own table or collection on first use (`CREATE TABLE IF NOT
  EXISTS`, index creation), with its own schema version. Closing stays with the task store, which owns the connection.
- **Tests:** one shared contract suite runs against all five config stores, with Postgres, Redis and Mongo behind the
  existing service fixtures. It also checks that a config store and its task store run side by side on one connection.

### Per-business-agent A2A apps

- `build_a2a_app` returns an `A2AApp` (a `Router` subclass) that keeps its build arguments, so the framework can build
  a sibling with another card: `a2a.variant(agent_card=..., extended_card_extra=...)`.
- A business agent's app is built on first use and cached by `(id, version)`. Each request reads the record (one
  key or row lookup) and rebuilds the app when the version changed. Another replica's write is therefore picked up on
  the next request, without a cache bus.
- The routing middleware puts the record into a context variable, which `get_business_agent(context)` reads. It is
  the same mechanism as `get_caller`.

### Authentication and access

- The Library routes and the extended-card call accept tenant tokens of any audience (signature, issuer, expiry), as
  0.16 already does for the extended card. The gate learns the Library paths from `mount_business_agents`, so no
  agent-side routing middleware is needed. Today task-agent dispatches them ahead of the gate itself.
- Group checks use the `groups` claim of the caller's token (`*` = every authenticated caller) to decide
  `groups_manage` / `groups_use` / `groups_see`. The owner always passes; an `app` caller with a configured admin role
  passes (the AI Hub's own service token). A token above Entra's group overage limit has no `groups` claim; such a
  user is matched only by owner, `*` and admin role. `groups=` on `BusinessAgents` takes another resolver (e.g. Graph)
  later without a contract change.

### Chat commands

The framework answers these slash commands before the agent's `invoke` runs. They share one service with the HTTP
routes, so validation, ACL checks, versions and the stored record are identical whichever way a change comes in:

| Command | Where | Who |
|---|---|---|
| `/create <id> [key=value ...]` | foundational endpoint | any verified caller; becomes owner |
| `/config [<id>]` | anywhere | `groups_see`; shows the effective value, defaults marked |
| `/settings <key> [value]` | business agent endpoint (`/{id}/a2a`) | owner / `groups_manage`; empty value resets to the default |
| `/delete <id>` | foundational endpoint | owner / `groups_manage` |
| `/agents` | foundational endpoint | lists the business agents the caller may see |

- Keys and values come from the schema; `validate` runs as on `POST /{id}`.
- A business agent's endpoint is pinned to its own record: `/create` and `/delete` are refused there.
- Owner commands need a verified identity (a token); a bare chat display name is not enough.
- `BusinessAgents(commands=False)` turns them off; an agent can add its own commands next to them as today.
- `/help` stays the agent's; the command list for it is `fast_a2a_app.business.commands.HELP`.

### What moves out of the agents

| Today, per agent | After |
|---|---|
| Library routes, id convertor, route ordering (task-agent `instances/library_api.py`, `routing.py`) | `mount_business_agents` |
| Card overrides, owner/ACL merge (`instances/cards.py`) | framework |
| Instance table, migrations (`store` migration 2: `agent_card`, `extended_card`) | the config store (`a2a_business_agents` on the task store's database) |
| Per-instance app cache + invalidation (`main.py` `a2a_for`) | framework |
| Chat commands `/create`, `/settings`, `/delete` (task-agent `chat/commands.py`, instance part) | framework (see Chat commands) |
| What stays in the agent | schema, `validate`, the use of `get_business_agent(context)`, agent-specific commands |

## Phases

1. **Config store.** Protocol, record type, the five config stores, `config_store_for`, the connection accessors on
   the task stores, shared contract tests. No routes yet.
2. **Contract.** `BusinessAgents`, `mount_business_agents`, the routes above, schema and `validate` checks, merge rules,
   ETag/409, id rules, `get_business_agent`/`current_business_agent`, the chat commands on the same service. Contract tests ported from task-agent and the
   SDK's spec 004/006/008 acceptance criteria.
3. **Endpoints and access.** Per-business-agent A2A apps (`A2AApp.variant`), automatic extended card, gate
   integration for Library paths, group resolver and ACL enforcement (`see` / `use` / `manage`).
4. **Docs and example.** How-to section, API reference, a `business-agent` example with SQLite, changelog. The docs
   state that the memory backend loses business agents on restart, and that users above Entra's group overage limit
   are matched only by owner, `*` and admin role. Release 0.17.0.
5. **task-agent migration.** Replace `instances/library_api.py`, `cards.py`, `routing.py` and the instance tables. A
   one-off startup step copies existing instances from `task-agent.db` into the store, keeping ids, owners, cards and
   configs. task-agent drops its own `/create`, `/settings`, `/delete` and `/config` in favour of the framework's commands,
   and keeps its ADO-specific ones (`/projects`, `/project`, `/level`). Then Golem and
   sancho-panza if wanted (they store records in Azure Blob today and need the same one-off copy).

## Decisions

1. **Groups come from the token** (`groups` claim) in the first release. Users above Entra's overage limit (about 200
   groups) carry no claim and are matched only by owner, `*` and admin role; the docs say so. A Graph resolver can be
   plugged in later through `groups=`.
2. **The schema is public**, at the root and below `/a2a/` and `/{id}/a2a/`. No option for manage rights.
3. **The memory backend is allowed.** `mount_business_agents` accepts a `MemoryConfigStore`; the docs state plainly that
   its business agents are lost on restart and that production needs SQLite, Postgres, Redis or Mongo.
4. **The framework ships the chat commands** for business agents (see below).
