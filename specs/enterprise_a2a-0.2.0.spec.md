# enterprise_a2a 0.2.0 — spec

Status: draft, 2026-12-18. Successor of fast_a2a_app 0.18.0. Part 1 reviews fast_a2a_app as it is today;
parts 2–9 specify the new package.

**Positioning in one paragraph.** A developer starts with a FastAPI app, adds the A2A protocol, adds a framework
for the core logic, and then adds enterprise capabilities — in that order, one step at a time, each step a working
app. The agent is written with the **standard libraries**: the a2a-sdk (`AgentCard`, `AgentExecutor`,
`DefaultRequestHandler`, `TaskStore`, the JSON-RPC routes) inside **FastAPI**, with the core logic in whatever
harness the developer prefers (pydantic-ai, a chat-completions API, plain Python). enterprise_a2a adds what an
enterprise deployment needs — SSO, tracing, persistence, a chat UI, configuration (people create configured copies
of the agent), per-conversation settings, uploads, health — as **plug-ins** installed one by one on those standard
objects. Every plug-in is explicit: it is a line in `main.py`, it has its own pip extra, it is imported only when
used, and nothing happens that is not written there.

## 1. Review of fast_a2a_app 0.18.0 as an SDK

Eight in-house agents run on fast_a2a_app, and the protocol work is solid: streaming, resubscribe after a
reload, cross-instance cancel, stale-task recovery, v0.3 compatibility, extended cards, Entra sign-in without a
client secret, business agents from a JSON Schema, tracing across agents. None of that needs redoing.

What needs redoing is how an author gets at it. Measured on the 0.18.0 checkout:

| Measure | Today | Target |
|---|---:|---:|
| Runtime dependencies declared | 20 | ≤ 6 in core |
| Declared dependencies the library never imports (`hatch`, `folium`, `azure-identity`, `openai`, `anthropic`, `pyyaml`, `greenlet`) | 7 | 0 |
| Packages installed by `pip install fast_a2a_app` | 119 | ≤ 25 for core |
| `site-packages` size | 165 MB | ≤ 40 MB for core |
| `import fast_a2a_app` wall time | 0.89 s | ≤ 0.20 s |
| Modules loaded by that import (incl. `pymongo`, `asyncpg`, `redis`, `aiosqlite`) | 1,120 | no DB driver |
| Symbols in the root namespace (`__all__`) | 62 | ≤ 25 |
| Lines of `main.py` boilerplate identical in every agent | ~25 | ≤ 5 |
| Lines of `AgentCard` an author copies and must keep consistent by hand | 15 | ≤ 5, validated |
| Lines of protobuf walking to hand history to pydantic-ai (copied into 3 examples, SKILL.md and how-to.md) | 25 | 1 |

### 1.1 Findings

**F1 — Everything is a hard dependency.** Every agent installs Mongo, Postgres, Redis and SQLite drivers, Azure
identity, two LLM SDKs, a map library and a build tool, whether it uses them or not. Seven of the twenty
dependencies are not imported anywhere under `src/`. The 0.18.0 tracing added four more hard dependencies.

**F2 — Everything is imported at once.** `fast_a2a_app/__init__.py` re-exports 62 symbols and
`task_stores/__init__.py` imports all five backends, so one `import fast_a2a_app` loads pymongo, asyncpg, redis and
aiosqlite. Startup pays for backends the agent will never open.

**F3 — The library replaces the standard objects instead of extending them.** fast_a2a_app hides the a2a-sdk
behind `build_a2a_app`; the developer never sees `DefaultRequestHandler` or `AgentExecutor`, so what they learn
is fast_a2a_app, not A2A. The enterprise features are then assembled by hand around that: `mount_a2a`,
`build_invoke`, `build_stream_invoke`, `a2a_ui` *and* `build_a2a_ui`, `install_auth` *and* `auth_ui_kwargs`,
`mount_business_agents`, `clean_up_stale_tasks`, `SqliteTaskStore.from_path` — eleven names, three verb
families. `auth_ui_kwargs` is internal glue exposed as API.

**F4 — Card rules enforced by prose.** The `AgentCard` is "required and always the same shape" (SKILL.md), yet
every agent writes its 15 lines and SKILL.md lists four "hard rules — never violate": the URL must end in
`/a2a/`, `capabilities.streaming` must equal "a `stream_invoke` exists", the modes must list what is actually
used, `APP_BASE_URL` must come from the environment. Rules that a document has to shout are rules the API failed
to check. `main.py` repeats ~25 identical lines per agent: `load_dotenv()` *before* the agent import (with
`# noqa: E402` on every import below it), CORS, `/health`, a lifespan that opens the store, runs
`clean_up_stale_tasks`, builds, mounts, closes.

**F5 — Ordering traps.** `install_auth` must run before the mounts; `load_dotenv` before importing `agent`;
`history_max_lines=0` must be paired with hand-built framework history or prior turns are fed twice; `SETTINGS`
is defined at module level after the lifespan that uses it. Each is documented; none is detected.

**F6 — Conversation history is the harness author's problem.** The framework keeps the history but hands it
over as A2A protobuf tasks. Feeding it to pydantic-ai is 25 lines of `p.WhichOneof("content")` walking, copied
into three examples, SKILL.md and how-to.md, and tied to `history_max_lines=0`. The same block will be written
again for OpenAI and Anthropic message formats.

**F7 — Some capabilities are recipes.** `/set` settings are four functions plus a prompt-convention string the
author pastes into the system prompt, wired by hand into `stream_invoke`. Uploads are three functions, an adapter
to the author's own store, a UI kwarg and an upload endpoint the author writes. Compare business agents: declare
a schema, the framework serves everything. That is the shape every capability should have.

**F8 — No testing API.** An author tests an agent by posting raw JSON-RPC dictionaries to a `TestClient` and
digging the text out of `result.task.artifacts[0].parts[0].text`. The in-house agents with two test files each
are the ones whose tests would have to speak JSON-RPC.

**F9 — Docs drift.** `docs/design.md` still says the library does "No authentication" and keeps "no persistent
transcript beyond Redis TTL"; both are wrong since 0.14 / 0.16. The four prompt levels are documented in the
docstring, how-to.md and SKILL.md. how-to.md is 1,400 lines.

**F10 — Nothing tells the author what is on.** Whether sign-in is enforced, which store is live, where traces go
and which env variable is missing are each one `INFO` log line at startup, or nothing.

### 1.2 What stays

- The protocol work inside `route.py` and the task stores: streaming coalescing, progress replay on resubscribe,
  cross-instance cancel, heartbeat and stale-task recovery, extended cards, v0.3 compatibility. It is ported into
  plug-ins and store implementations; it is not rewritten.
- Harness freedom: the core logic is written with pydantic-ai, a chat-completions client, LangChain or nothing.
- Typed artifacts by file convention (`TAG.py` + `TAG.js`); the chat UI as a single static file.
- Business agents (configured copies of an agent from a JSON Schema) and their config store on the task store's
  database. In the new package this is the *configuration* plug-in, persisting in the one store the agent has (§5.3).
- `get_caller(context)`, `report_progress()`, `get_business_agent(context)` (becoming `get_agent_configuration`):
  reading enterprise state from the a2a-sdk `RequestContext` with plain functions is the pattern.

## 2. Goals

1. **Progressive disclosure, in this order.** A developer starts with a FastAPI app; adds the A2A protocol with
   the a2a-sdk; adds pydantic-ai or any other framework for the core logic; adds enterprise_a2a capabilities, one
   at a time, as needed. Each step is a working, deployable app; each step adds code without rewriting the
   previous step. Documentation, examples, the scaffold and the build skill all follow these four steps (§4).
2. **Standard objects are the contract.** The developer's agent is an a2a-sdk `AgentExecutor` behind a
   `DefaultRequestHandler` with an a2a-sdk `TaskStore`, served by the a2a-sdk `JsonRpcDispatcher` behind two
   FastAPI route decorators. No wrapper of ours is required around any of these, and
   no Starlette-level plumbing (`Router`, `Mount`).
3. **Explicit over comprehensive.** Everything that happens is a line in `main.py`. A plug-in never mutates an
   object it was not handed, never installs itself from the environment unless asked, never guesses from a
   function signature. Every capability is a visible `plugin.install(app, …)` line; `activate(app, handler)` at
   the end applies exactly those to the turn. Fewer features, no surprises.
4. **Capabilities are plug-ins, installed one by one.** Each has its own pip extra and is imported only when
   used; each can be added or removed without changing the agent's logic. Installed means active: a plug-in that
   intercepts the turn does so because it was installed, not because of a second list to keep in sync.
5. **Minimum prerequisites, stated.** A missing dependency fails at `install()` with the `pip install`
   line that fixes it; `from_env()` fails with the variable names when they are missing.
6. **Testable in five lines.** `enterprise_a2a.testing` talks to the agent in text, not JSON-RPC.
7. **Visible state.** `enterprise-a2a doctor` and one log line per installed plug-in say what is on and from where.

Non-goals: an agent runtime (no tool loop, no model client), a new UI framework, multi-tenant isolation,
anything the a2a-sdk already does.

## 3. Package layout and extras

```
enterprise_a2a/
  __init__.py        activate, report_progress, get_caller, get_settings, get_files, get_agent_configuration,
                     current_span, history, artifacts, Caller, CapabilityUnavailable, MissingConfiguration — nothing
                     else eager
  plugins/           Capability protocol, require(), registry (for `doctor` and third parties)
  executor/          optional: FunctionExecutor (a2a-sdk AgentExecutor around a function), progress, cancel
  card/              optional: agent_card() helper and check_card()
  history/           optional: RequestContext → text / pydantic-ai / openai / anthropic messages
  stores/            one Store per backend: sqlite, redis, postgres, mongo, memory (each lazy). A Store is the
                     a2a-sdk TaskStore + the progress-log / cancel-signal / heartbeat extension + named
                     collections for the capabilities (configuration, settings)
  auth/              Entra bearer gate, SPA config, Caller, FastAPI dependency      [sso]
  tracing/           OTel setup, server/task spans, traced_tool                     [otel]
  ui/                chat UI + renderers                                            [ui]
  configuration/     configured copies of the agent, schema-driven                  [configuration]
  settings/          /set conversation parameters                                   core
  uploads/           upload endpoint, file resolver, storage adapters               core; [uploads-azure]
  health/            GET /health                                                    core
  testing/           TestAgent                                                      core (httpx)
  cli/               enterprise-a2a new | run | card | doctor | send                [cli]
skills/
  build-agent/SKILL.md                 the four steps of §4: FastAPI → A2A → framework → plug-ins
  migrate-from-fast_a2a_app/SKILL.md   how to move an existing fast_a2a_app agent over (§5.7)
```

| Extra | Adds | Pulls in |
|---|---|---|
| *(core)* | plug-in base, executor/card/history conveniences, memory-backed extensions, settings, uploads to local disk, health, testing | `a2a-sdk`, `starlette`, `httpx`, `sse-starlette` |
| `ui` | chat UI | nothing (static files; the extra lets a headless image leave them out) |
| `sso` | Entra sign-in and bearer gate | `joserfc` |
| `otel` | tracing | `opentelemetry-sdk`, `-exporter-otlp-proto-http`, `-instrumentation-httpx` |
| `configuration` | configured copies of the agent | `jsonschema` |
| `sqlite` / `redis` / `postgres` / `mongo` | one `Store` each: tasks, progress, configuration, settings in one database | `aiosqlite` / `redis` / `asyncpg` / `motor` |
| `uploads-azure` | blob storage for uploads | `azure-storage-blob`, `azure-identity` |
| `cli` | the command line | `typer` |
| `all` | everything above | |
| `enterprise` | the usual set: `ui,sso,otel,configuration,sqlite,cli` | |

`fastapi` and `uvicorn` are not dependencies of the package (the plug-ins work on any Starlette app); the
documentation, the examples and the scaffold use FastAPI throughout. Harnesses are never extras:
`history(context).as_pydantic_ai()` imports `pydantic_ai.messages` when called and fails with the install line if
it is absent.

## 4. The path: four steps, each a working app

The order is the order a developer meets things. Nothing from a later step is needed to run an earlier one, and
no earlier code is rewritten by a later step.

### Step 1 — a FastAPI app

```python
# main.py
from fastapi import FastAPI

app = FastAPI(title="Travel Planner")

@app.get("/api/version")
async def version():
    return {"version": "1.0.0"}
```

### Step 2 — add the A2A protocol (a2a-sdk, nothing else)

The agent becomes reachable by any A2A client: a card at `/a2a/.well-known/agent-card.json`, JSON-RPC at
`/a2a`. Both are ordinary FastAPI routes written with decorators: the card endpoint returns the card as a dict,
the JSON-RPC endpoint hands the request to the a2a-sdk's `JsonRpcDispatcher`, which does the protocol (parsing,
dispatch, streaming, errors) and returns the response. No Starlette `Route`, `Router` or `Mount`; the two routes
show up in `/docs` like any other. The executor here only echoes; the framework comes in step 3.

```python
# agent.py
from a2a.helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill, Part

card = AgentCard(
    name="Travel Planner", description="Plans trips.", version="1.0.0",
    supported_interfaces=[AgentInterface(url="http://localhost:8000/a2a", protocol_binding="JSONRPC")],
    capabilities=AgentCapabilities(streaming=True),
    default_input_modes=["text"], default_output_modes=["text"],
    skills=[AgentSkill(id="plan", name="Plan a trip", description="Day-by-day itinerary", tags=[])],
)

class TravelExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task or new_task_from_user_message(context.message)
        await event_queue.enqueue_event(task)                              # the Task first, then its updates
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        await updater.start_work()
        await updater.add_artifact([Part(text=f"You said: {context.get_user_input()}")])
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()
```

```python
# main.py — step 1 plus the A2A routes
from fastapi import FastAPI, Request
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.server.routes.jsonrpc_dispatcher import JsonRpcDispatcher
from a2a.server.tasks import InMemoryTaskStore
from agent import TravelExecutor, card

app = FastAPI(title="Travel Planner")

@app.get("/api/version")
async def version():
    return {"version": "1.0.0"}

# The a2a-sdk does the protocol; FastAPI serves the two routes.
handler = DefaultRequestHandler(agent_executor=TravelExecutor(), task_store=InMemoryTaskStore(), agent_card=card)
a2a = JsonRpcDispatcher(request_handler=handler, enable_v0_3_compat=True)       # A2A 1.0 and 0.3 on one endpoint

@app.get("/a2a/.well-known/agent-card.json")
async def agent_card() -> dict:
    return agent_card_to_dict(card)

@app.post("/a2a")
async def a2a_rpc(request: Request):
    return await a2a.handle_requests(request)                                     # JSON or SSE response
```

This is a complete A2A 1.0 (and 0.3) agent with no enterprise_a2a import; verified against a2a-sdk 1.0.3
(`GET` card 200, `POST /a2a` `SendMessage` 200, `message/send` 200, unknown method → JSON-RPC `-32601`, both
paths listed in `/openapi.json`). Everything later attaches to `app`, `handler`
and the executor.

### Step 3 — add the framework: pydantic-ai, or any other

Only `execute` changes. The executor stays an a2a-sdk `AgentExecutor`; `main.py` is untouched.

```python
# agent.py — the executor with pydantic-ai inside
from pydantic_ai import Agent, RunContext

planner = Agent("openai:gpt-5.4-mini", system_prompt="You plan trips. Be concrete.")

@planner.tool
async def weather(ctx: RunContext[None], city: str) -> dict:
    return await fetch_forecast(city)

class TravelExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task or new_task_from_user_message(context.message)
        await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        await updater.start_work()
        result = await planner.run(context.get_user_input())
        await updater.add_artifact([Part(text=result.output)])
        await updater.complete()
```

With a chat-completions API instead, the three `planner` lines become an `AsyncOpenAI()` call; with LangChain, a
chain invocation. The protocol code around it is the same.

**Optional conveniences at this step** (core, no extras; one import each; they produce the same standard objects
with less code, and the developer may take or leave each):

- **`FunctionExecutor(fn)`** — an `AgentExecutor` around `async fn(prompt: str, context: RequestContext)` that
  returns `str | Artifact | list[Artifact]` or is an async generator (streams). It does the Task/`TaskUpdater`
  dance, coalesces streamed text, turns exceptions into a failed task, honours cancel, and emits `report_progress`
  entries as working-status events. `prompt` is the user's text, nothing prepended; `FunctionExecutor(fn,
  prepend_history=12)` prepends the last 12 lines of text history for agents that want that. This is fast_a2a_app's
  `ConfigurableAgentExecutor` without the signature introspection.
- **`history(context)`** — `.turns`, `.as_text(max_lines)`, `.as_pydantic_ai()`, `.as_openai()`, `.as_anthropic()`
  from the standard `RequestContext`; replaces the copied protobuf walk.
- **`report_progress("…")`** — live status from anywhere in the call (tools included).
- **`agent_card(name, description, *, skills=..., base_url=..., path="/a2a", streaming=..., ...)`** — a real
  `a2a.types.AgentCard` with the URL derived from `base_url` and `path`; **`check_card(card, executor)`** — the four
  SKILL.md rules as errors that name the field and the fix. Call it in `main.py` after building the executor.

Step 3 with the conveniences:

```python
# agent.py
import os
from enterprise_a2a import agent_card, history, report_progress, table
from enterprise_a2a.executor import FunctionExecutor
from pydantic_ai import Agent, RunContext

card = agent_card("Travel Planner", "Plans trips and checks the weather.", version="1.0.0",
                  base_url=os.getenv("APP_BASE_URL", "http://localhost:8000"), streaming=True,
                  skills=[("plan", "Plan a trip", "Day-by-day itinerary"), ("weather", "Weather", "Forecast for a city")])

planner = Agent("openai:gpt-5.4-mini", system_prompt="You plan trips. Be concrete.")

@planner.tool
async def weather(ctx: RunContext[None], city: str) -> dict:
    report_progress(f"checking the weather in {city}…")
    return await fetch_forecast(city)

async def plan_trip(prompt: str, context):
    result = await planner.run(prompt, message_history=history(context).as_pydantic_ai())
    yield result.output
    if result.output.count("\n") > 5:
        yield table(rows_from(result.output), title="Itinerary")

executor = FunctionExecutor(plan_trip)      # an a2a-sdk AgentExecutor
```

`main.py` changes in one place: `DefaultRequestHandler(agent_executor=executor, ...)`, plus `check_card(card, executor)`
(in step 4 `activate()` runs that check).

### Step 4 — add enterprise capabilities, one at a time

A plug-in is an object the developer constructs and installs by hand, one line each, then activates once:

- `plugin.install(app, ...)` — adds the plug-in's routes and middleware (if it has any) and registers it on the app
  (`app.state.enterprise_a2a`). `install()` takes exactly the objects it needs (`app`; `handler` and `path` where
  it serves A2A endpoints) and nothing else.
- `activate(app, handler)` — the last line. It looks at what was installed, wraps the handler's executor with every
  installed plug-in that acts on a turn (answer `/set`, resolve uploads, run `/create`, open a span), in the order
  the plug-ins declare (`Settings` → `Uploads` → `Configuration` → third parties → `Tracing` outermost, so its
  span covers the whole turn), checks the card against the final executor (`check_card`) and logs the chain:
  `enterprise_a2a: turn = tracing(configuration(uploads(settings(FunctionExecutor))))`. Nothing is wrapped before
  `activate()`; a plug-in installed after it raises `AlreadyActivated`.

The handler is constructed with the bare executor from step 3 and never changes afterwards except for this one
documented swap of its `agent_executor`; the a2a-sdk reads that attribute on each request, so the routes created
before `activate()` see the wrapped executor. Every plug-in's `install()` imports its dependencies first and raises
`CapabilityUnavailable` with the pip line before anything changes. The `get_*` readers (`get_caller`, `get_settings`, `get_files`,
`get_agent_configuration`, `current_span`) let the executor use what is wired in and return a stated default
(anonymous caller, `{}`, `[]`, `None`, no-op span) for what is not.

The first two most deployments want: persistence and sign-in.

```python
# main.py — step 2 plus persistence and sign-in
from enterprise_a2a import activate
from enterprise_a2a.auth import EntraAuth
from enterprise_a2a.stores import SqliteStore

store = SqliteStore("data/a2a.db")                                     # the one database: a2a-sdk TaskStore + the capabilities' data
auth = EntraAuth(client_id=os.environ["ENTRA_CLIENT_ID"], tenant_id=os.environ["ENTRA_TENANT_ID"], callers="user,app")

card = auth.secure_card(card)                                         # OAuth2 scheme on the card
handler = DefaultRequestHandler(agent_executor=executor, task_store=store, agent_card=card)
a2a = JsonRpcDispatcher(request_handler=handler, enable_v0_3_compat=True,
                        context_builder=auth.context_builder())       # carries the verified caller into RequestContext

app = FastAPI(title="Travel Planner", lifespan=store.lifespan)        # open at start, recover stale tasks, close at stop
# … the two @app routes of step 2, unchanged …
auth.install(app, path="/a2a")                                        # bearer gate on /a2a, /api/auth-config
activate(app, handler)                                                # applies what is installed to the turn; checks the card
```

`auth.secure_card(card)` returns a copy with the OAuth2 security scheme; `auth.context_builder()` is an a2a-sdk
`ServerCallContextBuilder`. Both are standard a2a-sdk extension points, passed where the SDK takes them.

Then, as the deployment grows, more lines of the same shape, before `activate()`:

```python
settings = Settings({"model": {"description": "Model used to plan.", "default": "gpt-5.4-mini",
                               "values": {"gpt-5.4-mini": "fast", "gpt-5.4": "thorough"}}}, store=store)
uploads = Uploads(storage=LocalFiles("data/uploads"), accept=[".pdf", ".md"])
configuration = Configuration(
    schema={"type": "object", "properties": {"region": {"type": "string"}, "budget": {"type": "integer", "default": 1500}},
            "required": ["region"]},
    store=store,                                                       # the same store as the tasks
    owner="owner@example.com",
    acl={"groups_manage": [], "groups_use": ["*"], "groups_see": ["*"]},
)
tracing = Tracing(service_name="travel-planner")

# … handler and routes as above, with the bare FunctionExecutor(plan_trip) …

settings.install(app)                                                  # /set answered in the turn; get_settings
uploads.install(app)                                                   # POST /api/upload, GET /api/files/{id}; get_files
configuration.install(app, handler, path="/a2a")                       # schema, /{id}, /{id}/a2a; /create … in the turn
tracing.install(app)                                                   # OTel provider, server spans, httpx propagation
Health(store=store).install(app)                                       # GET /health
UI(auth=auth, uploads=uploads).install(app)                            # chat UI at /; after the API routes: it serves /
activate(app, handler)                                                 # turn = tracing(configuration(uploads(settings(executor))))
```

Environment-driven construction is explicit too: `EntraAuth.from_env()` reads `ENTRA_CLIENT_ID`,
`ENTRA_TENANT_ID`, `A2A_CALLERS` and raises `MissingConfiguration` naming what is unset; the developer decides
what to do about it (`if os.getenv("ENTRA_CLIENT_ID"): …`). No plug-in installs itself, and none turns itself off.

The executor from step 3 can now use what is wired in:

```python
from enterprise_a2a import get_agent_configuration, get_caller, get_files, get_settings

async def plan_trip(prompt: str, context):
    cfg = get_agent_configuration(context)                   # None on /a2a, the configured copy on /{id}/a2a
    region = cfg.values["region"] if cfg else "anywhere"
    notes = "\n\n".join(await f.text() for f in get_files(context))
    model = get_settings(context)["model"]
    result = await planner.run(f"Region: {region}.\n{notes}\n\n{prompt}", model=f"openai:{model}",
                               message_history=history(context).as_pydantic_ai())
    yield result.output
    if get_caller(context).is_user:
        yield table([{"planned for": get_caller(context).user_email, "region": region}], title="Context")
```

A hand-written `AgentExecutor` (step 2) is wrapped the same way and uses the same functions inside `execute`;
nothing in the plug-ins depends on `FunctionExecutor`.

## 5. The plug-ins

### 5.1 The contract

```python
class Capability(Protocol):
    name: ClassVar[str]                 # "auth", "tracing", "ui", "configuration", "settings", "uploads", "health"
    extra: ClassVar[str | None]         # pip extra that provides its dependencies
    order: ClassVar[int]                # position in the turn chain: Settings 10, Uploads 20, Configuration 30,
                                        # third parties 50 by default, Tracing 90 (outermost)

    @classmethod
    def from_env(cls) -> Self: ...                     # raises MissingConfiguration naming the unset variables
    def install(self, app: Starlette, ...) -> None: ...             # routes/middleware if any; always registers itself
    def wrap(self, executor: AgentExecutor) -> AgentExecutor: ...   # only plug-ins that act on a turn have it
    def describe(self) -> dict: ...                    # for the log line and `doctor`
```

Rules, all of them:

- `install()` adds routes and middleware to `app`, appends the plug-in to `app.state.enterprise_a2a.plugins`, and
  nothing else. It takes the objects it needs as explicit arguments (`handler`, `path`, another plug-in) — never
  discovers them. It imports the plug-in's dependencies through `plugins.require(module, extra)` first and raises
  `CapabilityUnavailable` with the pip line before changing anything.
- `wrap()` returns a new `AgentExecutor` that delegates to the one given. It does not keep a reference to the
  handler, the app or any other plug-in. Only `activate()` calls it: for each installed plug-in that has it, by
  ascending `order`, then `handler.agent_executor = chain`. That assignment is the one place the SDK changes an
  object the developer constructed; it is documented here and in the log line, and `activate()` is the only
  function that does it. `activate()` is idempotent-safe in the other direction: a second call raises
  `AlreadyActivated`, as does an `install()` after it.
- Each logs one line when installed: `enterprise_a2a: auth · Entra · callers user,app · tenant 1b…e4`.
- A plug-in that needs another is given it: `UI(auth=auth, uploads=uploads)`. There is no registry lookup at
  runtime. The entry point group `enterprise_a2a.capabilities` exists only so `doctor` and the scaffold can list
  third-party plug-ins.

### 5.2 Lazy by construction

- `enterprise_a2a/__init__.py` holds only the readers, `history`, the artifact builders and the exceptions. Each
  plug-in lives in its own module (`enterprise_a2a.auth`, `.tracing`, …); importing one imports only that one.
- Third-party imports happen inside `install()`/`wrap()` through `require()`, never at module import.
- Store modules import their driver at their own import; the developer imports only the store they use.
- An absent plug-in costs nothing: no import, no route, no middleware, no executor wrapping.

### 5.3 Stores: one database per agent

An agent has **one store**, constructed once and handed to everything that persists: `SqliteStore("data/a2a.db")`,
`PostgresStore(url)`, `RedisStore(url)`, `MongoStore(url)`; `MemoryStore()` for tests and for step 2 when the
developer wants the extension without a file. A `Store` is three things in one object:

- An a2a-sdk **`TaskStore`** (`get`/`save`/`delete`/`list`): it goes into `DefaultRequestHandler(task_store=store)`.
- The **task extension** `FunctionExecutor`, `report_progress` and `history` use: the progress log (live status and
  replay on resubscribe), the cancel signal (cross-instance cancel), heartbeats (stale-task recovery),
  `list_by_context` (history), `list_by_caller`.
- **Named collections** for the capabilities: `store.collection("configuration")`, `store.collection("settings")`
  — documents by id with `get`/`put`/`delete`/`list` and `If-Match` versions, in the same file, pool or connection
  as the tasks. A capability that persists takes `store=` and opens its collection by its own name; a third-party
  plug-in does the same. The developer never constructs a second store object.

Each store has a `lifespan` for FastAPI (open at start, create tables, recover stale tasks, close at stop). There
is no `ConfigurationStore`, `SettingsStore` or `config_store_for(...)`: one backend, one object, one `lifespan`,
one line in `doctor`. With a plain a2a-sdk `InMemoryTaskStore` the task extension works in one process through an
in-memory fallback and the log line says so; a plug-in that needs a collection (`Configuration`, `Settings`) rejects
it in its constructor with the line to write instead (`store = MemoryStore()`).

### 5.4 Built-in plug-ins

| Plug-in | Construct | in the turn (`wrap`, via `activate`) | `install` | What it does |
|---|---|---|---|---|
| Auth `[sso]` | `EntraAuth(client_id, tenant_id, callers="user,app")` / `.from_env()` | — | `install(app, path="/a2a")` | bearer gate on the A2A paths, `/api/auth-config`; also `secure_card(card)` and `context_builder()` for the a2a-sdk routes; `get_caller`; FastAPI dependency `enterprise_a2a.auth.caller` |
| Tracing `[otel]` | `Tracing(service_name=…, endpoint=…)` / `.from_env()` (`OTEL_*`) | task span around `execute` | `install(app)` | OTel provider and exporter, server span per A2A request (method, caller, JSON-RPC error), httpx propagation, pydantic-ai instrumentation — fast_a2a_app 0.18 as a plug-in |
| UI `[ui]` | `UI(auth=…, uploads=…)` | — | `install(app, path="/")` | chat UI; sign-in and upload button only when given those plug-ins |
| Configuration `[configuration]` | `Configuration(schema, store, owner, acl, validate=…)` — `store.collection("configuration")` | chat commands `/create` `/config` `/settings` `/delete` `/agents`; `get_agent_configuration` | `install(app, handler, path="/a2a")` | schema at `/.well-known/agent-config-schema.json`, `GET/POST/DELETE /{id}`, a card and an A2A endpoint per configured copy at `/{id}` and `/{id}/a2a` (handler's executor and store, the copy's card), owner/ACL access control |
| Settings | `Settings(schema, store)` | answers `/set`; `get_settings` | `install(app)` (registers only) | per-conversation parameters in `store.collection("settings")`, keyed by context id |
| Uploads | `Uploads(storage=LocalFiles(dir) \| AzureBlob(...), accept=[...])` | resolves file parts; `get_files` | `install(app)` | `POST /api/upload`, `GET /api/files/{id}` |
| Health | `Health(store=…)` | — | `install(app)` | `GET /health` with `{"status", "store", "version"}` |

### 5.5 Testing

```python
from enterprise_a2a.testing import TestAgent

async def test_plans_a_trip():
    async with TestAgent(app) as t:                            # any ASGI app that serves A2A at /a2a
        reply = await t.send("3 days in Rome")
        assert "Colosseum" in reply.text
        assert reply.artifacts[0].type == "TABLE"
        events = [e async for e in t.stream("and Florence?")]  # progress + chunks + final
        reply = await t.as_(Caller.user(email="ada@example.com")).send("/settings")
```

`TestAgent` drives the real app over httpx, so the A2A path is exercised; it hides JSON-RPC. `auth=False`
bypasses the gate; `as_(caller)` injects a caller the way the gate would; `at("/italy/a2a")` targets a configured
copy.

### 5.6 CLI (`[cli]`) and `doctor`

- `enterprise-a2a new my-agent [--harness pydantic-ai|chat-completions] [--with sso,otel,ui,...] [--docker]` —
  scaffold step 2, 3 or 4 of §4 (`agent.py`, `main.py`, `pyproject.toml` with the right extras, `.env.example`, a
  test); `--docker` adds a `Dockerfile`.
- `enterprise-a2a run [--reload]` — uvicorn on the app in `main.py`.
- `enterprise-a2a doctor` — imports `main:app`, lists the installed plug-ins with their `describe()`, the store,
  the card URL; exit 1 when the app would not start.
- `enterprise-a2a card` — the public card as JSON. `enterprise-a2a send "hi" [--url]` — one turn.

```
$ enterprise-a2a doctor
enterprise_a2a 0.2.0 · Travel Planner 1.0.0 · http://localhost:8000/a2a
  store          SqliteStore data/a2a.db · tasks, configuration, settings
  auth           Entra · callers user,app · tenant 1b…e4
  tracing        OTLP → http://otel-collector:4318 · service travel-planner
  settings       2 parameters
  uploads        .pdf,.md,.txt → LocalFiles data/uploads
  configuration  schema 2 fields · 3 configured agents
  health         /health
  ui             /
```

### 5.7 Migration from fast_a2a_app: a skill, not a compatibility layer

There is no compat module and no shim release. fast_a2a_app agents are migrated by a coding agent that follows
`skills/migrate-from-fast_a2a_app/SKILL.md`, shipped in the repository and in the sdist. The skill is the
contract for that migration; it must be good enough that a coding agent completes a typical agent without
asking. It contains:

1. **Trigger and scope.** When the repository imports `fast_a2a_app`. Files touched: `pyproject.toml`
   (dependency and extras), `main.py`, `agent.py`, tests, `.env.example`; nothing else.
2. **Extras from usage.** `install_auth` → `sso`, `SqliteTaskStore` → `sqlite` (likewise `redis`/`postgres`/`mongo`; the one `Store` replaces the task store and `config_store_for`),
   `mount_business_agents` → `configuration`, `build_a2a_ui`/`a2a_ui` → `ui`, tracing → `otel` (on by default in
   0.18; keep it on).
3. **The name mapping** (the table below), with a before/after snippet for each row.
4. **The rules that changed**: the handler and routes are the a2a-sdk's own (`DefaultRequestHandler`,
   `JsonRpcDispatcher` behind two FastAPI decorators; no `Mount`, no `mount_a2a`); `FunctionExecutor` replaces
   `build_a2a_app`'s executor and prepends nothing unless `prepend_history=` says so (delete `history_max_lines=0`
   and the hand-written `_build_message_history`); turn-level features are installed plug-ins, applied by `activate(app, handler)` as the last line, which also
   checks the card; `install_auth` ordering and the lifespan dance are gone — the store's `lifespan` goes on
   `FastAPI(...)`.
5. **Verification.** `enterprise-a2a doctor` exits 0; the public card is unchanged except derived fields; the
   ported tests pass with `TestAgent`; `/health`, the card URL and the A2A endpoint answer as before;
   `git diff --stat` touches only the files in (1).

| fast_a2a_app | enterprise_a2a |
|---|---|
| `agent_card = AgentCard(...)` (15 lines, 4 rules) | `agent_card("Name", "…", base_url=…, streaming=…, skills=[...])` + `check_card(card, executor)` |
| `build_a2a_app(agent_card=card, stream_invoke=build_stream_invoke(fn), task_store=store)` + `mount_a2a(app, a2a)` | `handler = DefaultRequestHandler(FunctionExecutor(fn), store, card)`; `a2a = JsonRpcDispatcher(handler, enable_v0_3_compat=True)`; `@app.get(card path)` returning `agent_card_to_dict(card)`; `@app.post("/a2a")` returning `await a2a.handle_requests(request)` |
| `install_auth(app)` + `auth_ui_kwargs` + `build_a2a_ui(**…)` | `auth = EntraAuth.from_env()`; `auth.secure_card(card)`, `context_builder=auth.context_builder()`, `auth.install(app, path="/a2a")`; `UI(auth=auth).install(app)` |
| `SqliteTaskStore.from_path(p)` + `clean_up_stale_tasks` in a lifespan | `store = SqliteStore(p)` passed to `DefaultRequestHandler` and to every plug-in that persists; `FastAPI(lifespan=store.lifespan)` |
| `context.related_tasks` + 25 lines → `message_history=` + `history_max_lines=0` | `history(context).as_pydantic_ai()` |
| `commons.config.*` (4 functions + convention text) | `Settings(schema, store=store).install(app)`; `get_settings(context)` |
| `commons.uploads.*` + own endpoint + `file_upload_api=` | `Uploads(storage=…).install(app)`; `get_files(context)` |
| `mount_business_agents(app, a2a, BusinessAgents(...))` + `get_business_agent(context)` + `config_store_for(store)` | `Configuration(schema, store=store, …).install(app, handler, path="/a2a")`, `get_agent_configuration(context)` |
| own `/health` route | `Health(store=store).install(app)` |
| `get_caller`, `current_caller`, `report_progress`, artifact builders, `@traced_tool`, `inject_trace_headers` | same names |

The migration of the in-house agents (acceptance criterion 5) is done with this skill and is its test: a
coding agent runs it on each agent; every place it had to ask or improvise is a defect in the skill.

## 6. Around the agent

### 6.1 The FastAPI app's own routes

The app is FastAPI from step 1, so the developer's own routes live next to the agent as usual. The auth plug-in
exposes its sign-in as a dependency for them:

```python
from fastapi import Depends
from enterprise_a2a.auth import Caller

@app.get("/api/bookings")                       # behind the same Entra sign-in as /a2a
async def bookings(who: Caller = Depends(auth.caller)):
    return await load_bookings(for_user=who.user_email)

@app.get("/api/version")                        # open: no dependency, the gate covers only the A2A paths
async def version():
    return {"version": "1.0.0"}
```

A route may call the agent in-process: `reply = await enterprise_a2a.send(handler, "plan 3 days in Rome",
caller=who)` runs one turn through the handler, the same code path as an A2A call.

### 6.2 Tests

```python
from enterprise_a2a.testing import TestAgent, Caller
from main import app

async def test_itinerary_table():
    async with TestAgent(app, auth=False) as t:
        reply = await t.send("3 days in Rome")
        assert any(a.type == "TABLE" for a in reply.artifacts)

async def test_settings_dialog():
    async with TestAgent(app) as t:
        reply = await t.as_(Caller.user(email="ada@example.com")).send("/set model gpt-5.4")
        assert "gpt-5.4" in reply.text
```

`TestAgent` works at every step: at step 2 it talks to the echo executor; at step 4 `auth=False` bypasses the gate
and `as_(caller)` injects a caller the way the gate would.

### 6.3 Scaffold and skills follow the steps

`enterprise-a2a new my-agent` produces step 2 (FastAPI + A2A, echo executor) with a test; `--harness pydantic-ai`
(or `chat-completions`) produces step 3; `--with sso,otel,ui,...` produces step 4 with the `install()` lines and `activate()`
lines for those plug-ins written out. The `build-agent` skill is written as the four steps, so a coding agent adds
one step at a time and verifies each.

### 6.4 Complete example: one file, pydantic-ai, every capability

Step 4 of §4 as one `main.py`. Everything that runs is on the page: which plug-ins exist, in which order they see
a turn, what each is given.

```python
"""Travel Planner — a FastAPI app with an A2A agent (pydantic-ai) and every enterprise plug-in.

Environment:
  OPENAI_API_KEY                         required: the model
  APP_BASE_URL                           default http://localhost:8000; the card's URL is derived from it
  ENTRA_CLIENT_ID, ENTRA_TENANT_ID       optional: sign-in. Unset = open access and no sign-in in the UI.
  A2A_CALLERS                            default "user,app"
  OTEL_EXPORTER_OTLP_ENDPOINT            optional: where traces go. Unset = traces are recorded, not exported.
  AGENT_OWNER                            default owner@example.com: owner of the agent and of configured copies
  DATA_DIR                               default ./data: SQLite file and uploads
"""
from __future__ import annotations

import os

import httpx
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.server.routes.jsonrpc_dispatcher import JsonRpcDispatcher
from fastapi import Depends, FastAPI, Request
from pydantic_ai import Agent, RunContext

from enterprise_a2a import (
    activate, agent_card, get_agent_configuration, get_caller, get_files, get_settings, history,
    report_progress, table,
)
from enterprise_a2a.auth import Caller, EntraAuth
from enterprise_a2a.configuration import Configuration
from enterprise_a2a.executor import FunctionExecutor
from enterprise_a2a.health import Health
from enterprise_a2a.settings import Settings
from enterprise_a2a.stores import SqliteStore
from enterprise_a2a.tracing import Tracing
from enterprise_a2a.ui import UI
from enterprise_a2a.uploads import LocalFiles, Uploads

DATA_DIR = os.getenv("DATA_DIR", "data")
BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:8000")

# ── The agent: pydantic-ai ───────────────────────────────────────────────────

planner = Agent("openai:gpt-5.4-mini", system_prompt="You plan trips. Be concrete; name places and times.")


@planner.tool
async def weather(ctx: RunContext[None], city: str) -> dict:
    """Forecast for a city for the next days."""
    report_progress(f"checking the weather in {city}…")            # live in the chat UI
    async with httpx.AsyncClient() as http:                         # traced, trace context propagated
        r = await http.get(f"https://wttr.in/{city}", params={"format": "j1"})
        r.raise_for_status()
        return {"city": city, "avg_temp_c": [d["avgtempC"] for d in r.json()["weather"]]}


async def plan_trip(prompt: str, context):
    """One turn. `prompt` is the user's text; history is read explicitly below."""
    cfg = get_agent_configuration(context)                          # None on /a2a; the copy's values on /{id}/a2a
    settings = get_settings(context)                                # /set values with defaults
    files = get_files(context)                                      # uploads attached to this turn
    who = get_caller(context)                                       # anonymous / app / user

    brief = [f"Style: {settings['style']}."]
    if cfg:
        brief.append(f"Region: {cfg.values['region']}. Budget: {cfg.values['budget']} EUR per person.")
    if files:
        report_progress(f"reading {len(files)} attachment(s)…")
        brief.append("Notes from the traveller:\n" + "\n\n".join([await f.text() for f in files]))

    result = await planner.run(
        "\n".join(brief) + f"\n\n{prompt}",
        model=f"openai:{settings['model']}",
        message_history=history(context).as_pydantic_ai(),
    )
    yield result.output
    if who.is_user:
        yield table([{"planned for": who.user_email, "model": settings["model"],
                      "region": cfg.values["region"] if cfg else "any"}], title="This plan")


# ── The plug-ins: constructed here, wired below ──────────────────────────────

store = SqliteStore(f"{DATA_DIR}/a2a.db")                           # the one database: tasks, settings, configuration
auth = (EntraAuth.from_env()                                        # ENTRA_CLIENT_ID / ENTRA_TENANT_ID / A2A_CALLERS
        if os.getenv("ENTRA_CLIENT_ID") else None)                  # locally: open access
tracing = Tracing(service_name="travel-planner")                    # exporter from OTEL_EXPORTER_OTLP_ENDPOINT, if set
settings = Settings({
    "model": {"description": "Model used to plan.", "default": "gpt-5.4-mini",
              "values": {"gpt-5.4-mini": "fast", "gpt-5.4": "thorough"}},
    "style": {"description": "How detailed the itinerary is.", "default": "brief",
              "values": {"brief": "one line per day", "detailed": "morning, afternoon, evening"}},
}, store=store)                                                     # /set values live in the same database
uploads = Uploads(storage=LocalFiles(f"{DATA_DIR}/uploads"), accept=[".pdf", ".md", ".txt"])
configuration = Configuration(                                      # e.g. /italy/a2a with region=Italy
    schema={"type": "object",
            "properties": {"region": {"type": "string", "description": "Region this copy plans for"},
                           "budget": {"type": "integer", "description": "EUR per person", "default": 1500}},
            "required": ["region"]},
    store=store,                                                    # its collection in the same database
    owner=os.getenv("AGENT_OWNER", "owner@example.com"),
    acl={"groups_manage": [], "groups_use": ["*"], "groups_see": ["*"]},
)

# ── The A2A agent: a2a-sdk ───────────────────────────────────────────────────

card = agent_card(
    "Travel Planner", "Plans trips day by day and checks the weather.", version="1.0.0",
    base_url=BASE_URL, streaming=True,
    skills=[("plan", "Plan a trip", "A day-by-day itinerary for a destination and a number of days"),
            ("weather", "Weather", "The forecast for a city")],
)
if auth:
    card = auth.secure_card(card)                                   # OAuth2 scheme on the card

handler = DefaultRequestHandler(agent_executor=FunctionExecutor(plan_trip), task_store=store, agent_card=card)

# ── The FastAPI app ──────────────────────────────────────────────────────────

a2a = JsonRpcDispatcher(request_handler=handler, enable_v0_3_compat=True,         # A2A 1.0 and 0.3
                        context_builder=auth.context_builder() if auth else None)  # verified caller → RequestContext

app = FastAPI(title="Travel Planner", version="1.0.0", lifespan=store.lifespan)   # open, recover, close


@app.get("/a2a/.well-known/agent-card.json")
async def agent_card_route() -> dict:
    return agent_card_to_dict(card)


@app.post("/a2a")
async def a2a_rpc(request: Request):
    return await a2a.handle_requests(request)                       # JSON, or SSE for streaming


if auth:
    auth.install(app, path="/a2a")                                  # bearer gate, /api/auth-config
settings.install(app)                                               # /set is answered in the turn
uploads.install(app)                                                # POST /api/upload, GET /api/files/{id}; file parts → get_files()
configuration.install(app, handler, path="/a2a")                    # schema, GET/POST/DELETE /{id}, /{id}/a2a; /create … in the turn
tracing.install(app)                                                # OTel provider, server spans, httpx propagation
Health(store=store).install(app)                                    # GET /health
UI(auth=auth, uploads=uploads).install(app)                         # chat UI at /; after the API routes, it serves /
activate(app, handler)                                              # turn = tracing(configuration(uploads(settings(FunctionExecutor))))


# ── The app's own route ──────────────────────────────────────────────────────

@app.get("/api/my-plans")
async def my_plans(who: Caller = Depends(auth.caller if auth else Caller.anonymous_dependency)):
    tasks = await store.list_by_caller(who.user_id, limit=20)
    return [{"id": t.id, "state": t.status.state.name} for t in tasks]
```

**Run locally**

```bash
python -m venv .venv && source .venv/bin/activate
pip install "enterprise_a2a[enterprise]" "pydantic-ai-slim[openai]" fastapi "uvicorn[standard]"
export OPENAI_API_KEY=sk-…                   # the only required variable
uvicorn main:app --reload                    # http://localhost:8000
```

Then, in another terminal:

```bash
enterprise-a2a doctor                        # what is wired in: store, tracing (not exporting), settings, uploads,
                                             # configuration, health, ui — and "auth: not configured"
open http://localhost:8000/                  # the chat UI, no sign-in locally; try "3 days in Rome"
                                             # then "/set model gpt-5.4", then attach a .md file and ask again
enterprise-a2a send "2 days in Vienna"       # one A2A turn from the command line
curl -s http://localhost:8000/a2a/.well-known/agent-card.json | jq .name
curl -s http://localhost:8000/health
```

Configured copies, locally (no sign-in, so the caller is anonymous and the owner rule is relaxed to "anyone"):

```bash
enterprise-a2a send '/create italy {"region": "Italy", "budget": 2000}'
curl -s http://localhost:8000/italy/.well-known/agent-card.json | jq .name      # "Travel Planner — italy"
enterprise-a2a send --url http://localhost:8000/italy/a2a "a weekend by the sea"
```

To see the sign-in, set `ENTRA_CLIENT_ID` and `ENTRA_TENANT_ID` (an Entra app registration with the SPA redirect
`http://localhost:8000/`) and restart; the UI asks for a login and `/api/my-plans` needs a bearer token. To see
traces, run a collector (`docker run -p 4318:4318 otel/opentelemetry-collector`) and set
`OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318`. Nothing in `main.py` changes for either.

Delete a plug-in's `install()` line and that capability is gone, from the app and from the turn; delete them all
and you are back at step 3.
Tests for it are §6.2.

## 7. Acceptance criteria

1. `pip install enterprise_a2a` installs ≤ 25 packages, ≤ 40 MB; `python -c "import enterprise_a2a"` finishes in
   ≤ 0.20 s and loads no module from `redis`, `asyncpg`, `motor`, `aiosqlite`, `opentelemetry`, `joserfc`,
   `jsonschema`, `pydantic_ai`, `openai`.
2. Step 2 of §4 — a FastAPI app with a standard a2a-sdk agent and no enterprise_a2a import — runs and serves A2A
   1.0 and 0.3; step 3 changes only `execute`; step 4 wires every plug-in of §5.4 without a change to the agent's
   logic or the `AgentCard` fields the developer wrote. Each step's code is an example in the repository and is
   run in CI.
3. `install()` on a plug-in whose extra is missing raises `CapabilityUnavailable` naming the extra before
   anything on the app has changed; `activate()` is the only call that touches the handler; `from_env()` raises `MissingConfiguration` naming the unset
   variables. Never at import. No plug-in reads the environment unless `from_env()` is called.
4. §6.4 runs with `[enterprise]`, passes §6.2, and its "Run locally" block works as written on a clean machine
   with only `OPENAI_API_KEY` set; `doctor` on it exits 0.
5. The eight in-house agents are migrated by a coding agent following the migration skill, without questions
   to a human, to ≤ 25 lines of `main.py` wiring each and no copied card or history code; the fast_a2a_app test
   suite is ported and green.
6. A capability can be provided by a third-party package implementing §5.1, and `doctor` lists it.
7. Each plug-in and each harness has one how-to page ≤ 150 lines; `design.md` is rewritten to the current state.

## 8. Milestones

| Version | Content |
|---|---|
| enterprise_a2a 0.1.0 | Split: layout of §3, extras, lazy loading, `require()`, one `Store` per backend (a2a-sdk `TaskStore` + extension + collections, `lifespan`), `FunctionExecutor`, the plug-in contract (`install`/`wrap`/`from_env`/`order`) and `activate()`. Criteria 1–3. |
| enterprise_a2a 0.2.0 | `agent_card`/`check_card`, `history` bridges, settings/uploads/health as plug-ins, `testing`, `cli` with `doctor`, docs, the two skills. Criteria 4–7. |
| fast_a2a_app 0.19.0 | Final release: README and SKILL.md point to enterprise_a2a and the migration skill. No shim. |

## 9. Open questions

- The default OTLP endpoint of fast_a2a_app 0.18 (a fixed in-cluster collector address) is platform-specific. With
  "explicit over comprehensive" it should not be in the SDK: deployments set `OTEL_EXPORTER_OTLP_ENDPOINT`, or
  pass `Tracing(endpoint=…)`. Confirm.
- Ship the UI in core (no dependencies, ~200 kB) rather than a real `[ui]` extra?
- `Settings` keeps `/set` values in `store.collection("settings")` keyed by context id (not in the task history as
  fast_a2a_app does). A conversation whose tasks were purged keeps its settings until the collection is purged too;
  retention of collections is per capability. Confirm.
