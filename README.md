# fast_a2a_app

**Drop-in A2A server and chat UI for any FastAPI application running AI agents — installable from PyPI.**

```bash
pip install fast_a2a_app
```

---

## Why fast_a2a_app

The [Agent2Agent (A2A) protocol](https://a2a-protocol.org/) is HTTP for AI agents — a shared contract that lets any agent talk to any client (chat UI, orchestrator, another agent) across companies and frameworks. Turning a Python coroutine into a spec-compliant A2A server is a lot of plumbing: JSON-RPC routes, SSE streaming, task lifecycle, cross-instance cancel, agent-card discovery, multi-turn history. fast_a2a_app does it for you, mounted cleanly into the FastAPI app you already run.

- 🔌 **Mount, don't replace.** Starlette app you mount at any path prefix. Auth, middleware, CORS, observability — all yours, unchanged.
- 🧱 **Framework-agnostic.** No dependency on Pydantic AI, LangChain, or any agent runtime. Wrap any `async (str) -> str` (or async generator) and you're done.
- 💬 **Batteries-included chat UI.** Self-contained browser interface — no build step, no npm. Markdown, tables, maps, clickable suggestions, file uploads, image previews, fullscreen viewer.
- 🧩 **Typed-artifact widgets you can extend.** Drop a `<TAG>.py` + `<TAG>.js` pair to add a new chat widget; built-ins ship `TABLE`, `PROMPT_SUGGESTIONS`, and `MAP` (Leaflet).
- 📡 **Real protocol, not a mock.** Streaming SSE, multi-turn history, cross-instance cancel, reload recovery, agent-card discovery — built on `a2a-sdk` 1.0.x.
- 🔐 **Optional Entra sign-in, one call.** `install_auth(app)` adds a bearer-token gate and the chat UI signs users in with MSAL.js (SPA flow, no client secret). `A2A_CALLERS` says who may call: `anonymous`, `app` (managed identity / client credentials) and/or `user` (signed-in or on-behalf-of); the agent card advertises exactly that, and `get_caller(context)` tells your agent which service and which user is calling. Off by default; on when you set `ENTRA_CLIENT_ID` and `ENTRA_TENANT_ID`.
- 🏢 **Business agents for the AI Hub, one call.** `mount_business_agents(app, a2a, BusinessAgents(schema=...))` serves the Agent Library contract: people create configured copies of your agent (own card, owner, access groups, endpoint at `/{id}/a2a`) over HTTP or with `/create` in the chat, stored on the task store's database. Your code reads the active one with `get_business_agent(context)`.
- 🔭 **Traced across agents.** OpenTelemetry spans for every A2A call (method, caller, JSON-RPC error), every agent run, pydantic-ai model and tool calls, and outgoing HTTP. `traceparent` flows from agent to agent, so one request is one trace. In the AI Hub clusters spans go to the OTel collector by default; elsewhere set `OTEL_EXPORTER_OTLP_ENDPOINT`.
- 💾 **Pluggable persistence.** In-process `MemoryTaskStore` (default), single-file `SqliteTaskStore` (survives restarts, no server), or `Redis` / `Mongo` / `Postgres` for a horizontally scaled fleet.

---

## 60-second quickstart

One file, three lines of glue — and you get a fully spec-compliant streaming A2A server with a built-in chat UI on top of an Azure OpenAI chat-completions call:

```python
# main.py
import os
from collections.abc import AsyncIterable

from fastapi import FastAPI
from a2a.types import AgentCapabilities, AgentCard, AgentInterface
from fast_a2a_app import a2a_ui, build_a2a_app, build_stream_invoke, mount_a2a

from azure.identity.aio import AzureCliCredential, get_bearer_token_provider
from openai import AsyncOpenAI


# Azure OpenAI client — bearer token from `az login` (no API key needed).
client = AsyncOpenAI(
    base_url=f"{os.environ['AZURE_AI_BASE_URL'].rstrip('/')}/openai/v1",
    api_key=get_bearer_token_provider(AzureCliCredential(), "https://ai.azure.com/.default"),
)

# Your agent: any async generator yielding text chunks.
async def stream_chat(prompt: str) -> AsyncIterable[str]:
    stream = await client.chat.completions.create(
        model=os.environ.get("AZURE_AI_DEPLOYMENT_NAME", "gpt-4o"),
        messages=[{"role": "user", "content": prompt}],
        stream=True,
    )
    async for chunk in stream:
        if chunk.choices and (text := chunk.choices[0].delta.content):
            yield text

# A2A agent card — public metadata served at /a2a/.well-known/agent-card.json
agent_card = AgentCard(
    name="Chat",
    description="Streaming chat agent",
    version="1.0.0",
    supported_interfaces=[
        AgentInterface(url="http://localhost:8000/a2a/", protocol_binding="JSONRPC")
    ],
    capabilities=AgentCapabilities(streaming=True),
    default_input_modes=["text"],
    default_output_modes=["text"],
)

# Mount the A2A protocol server and the chat UI into your FastAPI app.
app = FastAPI()
mount_a2a(
    app,
    build_a2a_app(agent_card=agent_card, stream_invoke=build_stream_invoke(stream_chat)),
)
app.mount("/", a2a_ui)
```

```bash
pip install fast_a2a_app openai azure-identity
az login                                         # AzureCliCredential
export AZURE_AI_BASE_URL=https://<your-resource>.openai.azure.com
export AZURE_AI_DEPLOYMENT_NAME=gpt-4o
uvicorn main:app --reload
```

No Docker needed for local development — the default in-process `MemoryTaskStore` keeps task state in RAM. Want persistence across restarts without standing up a server? Pass `task_store=await SqliteTaskStore.from_path("tasks.db")` — one file, no infrastructure. For multi-process / cross-instance deployments, use `RedisTaskStore.from_url(REDIS_URL)` (or a `MongoTaskStore` / `PostgresTaskStore`) instead.

Open <http://localhost:8000/> — you're chatting.

---

## Built-in A2A-UI

A self-contained, zero-build browser chat — drop it in via `app.mount("/", a2a_ui)` and you have a working interface for trying, demoing, and sharing your agent. Streams tokens as they arrive, preserves multi-turn history across page reloads, and renders text, data, file, image, **table**, **prompt-suggestion**, and **map** artifacts inline. The renderer for each typed artifact lives in its own `<TAG>.js` file under `fast_a2a_app/ui/renderers/`, so adding a new chat widget is a one-file change — see [How-to → UI rendering conventions](docs/how-to.md#ui-rendering-conventions).

![A2A chat UI](docs/img/a2a-ui.png)

__Built-in debug view__

A **Debug** tab in the chat UI surfaces full task state, JSON-RPC request/response payloads, and the streaming wire log — useful while iterating on tools, prompts, or multi-part artifacts. 

![Debug view](docs/img/a2a-ui-debug.png)

---

## Examples

| Example | What it shows | API key |
|---|---|---|
| [Echo Agent](examples/echo-agent/README.md) | Minimal integration — pure Python, no LLM | No |
| [Echo Multipart](examples/echo-multipart/README.md) | Streaming multi-part responses (text + JSON data + file download) | No |
| [Joke Agent](examples/joke-agent/README.md) | Raw chat completions, no agent framework | Azure OpenAI |
| [Image Creator](examples/image-creator/README.md) | Multi-tool agent: image generation, web search, fullscreen viewer, prompt suggestions, in-agent slash commands | Azure OpenAI |
| [Holiday Planner](examples/holiday-planner/README.md) | Pydantic-ai agent with tools, live progress, **interactive map** of suggested destinations, artifact-aware quick-reply pills (click a destination to advance) | Azure OpenAI |
| [Secure Agent](examples/secure-agent/README.md) | Pydantic-ai agent behind **OIDC / Microsoft Entra sign-in** with a persistent **SQLite task store** and the signed-in user's name in the UI | Azure OpenAI |
| [Business Agent](examples/business-agent/README.md) | **Business agents** (AI Hub Agent Library): config schema, validate hook, `/create` / `/settings`, one endpoint per business agent, stored in SQLite | No |


Every example follows the same two-file layout: `agent.py` owns the `agent_card`, `invoke` / `stream_invoke`, and any tools or prompts; `main.py` is a thin FastAPI composition root that imports them and calls `build_a2a_app`. Keeping the AgentCard next to the agent functions means the agent's metadata, skills, and behaviour live together.

The first three examples (Echo Agent, Echo Multipart, Joke Agent) run on the in-process `MemoryTaskStore` and need no external service. Image Creator and Holiday Planner opt into Redis when `REDIS_URL` is set (and fall back to memory otherwise). Secure Agent uses the single-file `SqliteTaskStore` and adds optional Microsoft Entra sign-in — set `ENTRA_CLIENT_ID` and `ENTRA_TENANT_ID` to turn the login gate on, or leave them unset to run open. Business Agent keeps tasks and business agents in one SQLite file and runs open unless the same two variables are set.

### Running an example with Poetry

The examples don't ship their own `requirements.txt` — they share the parent project's dependency set, which already includes everything they need (`openai`, `azure-identity`, `pydantic-ai`, `folium`, …). One install at the repo root is enough for all examples.

```bash
# From the repo root — one-time
poetry install                                  # installs fast_a2a_app + all example deps

# Optional shared config (Azure-backed examples only)
cp examples/.env.example examples/.env          # then edit AZURE_AI_BASE_URL / AZURE_AI_DEPLOYMENT_NAME

# Run any example from its own directory
cd examples/joke-agent
poetry run uvicorn main:app --reload
```

The Azure-backed examples (`joke-agent`, `image-creator`, `holiday-planner`) additionally need `az login` for the `AzureCliCredential` bearer token. See each example's README for its specific extras (Redis, `IMAGE_SIZE`, etc.).

---

## Scaffold a new agent with [SKILL.md](SKILL.md)

The repo ships a [SKILL.md](SKILL.md) at the project root, loosely following the [Agent Skills](https://agentskills.io/specification) format — drop it into any skills-aware coding agent (Claude Code, Cursor, etc.) and ask it to scaffold a fresh `fast_a2a_app` project for you. The skill encodes the `agent.py` contract (`AgentCard`, `invoke` / `stream_invoke`), the recommended pydantic-ai shape (`Agent[AgentDeps]` + `@agent.tool` + `report_progress`), the `main.py` boilerplate, and the hard rules / pitfalls / verification checklist.

Typical workflow for a brand-new repo:

```bash
mkdir my-agent && cd my-agent
git init
mkdir -p .claude/skills/FAST_A2A_APP
curl -L https://raw.githubusercontent.com/rembli/fast_a2a_app/main/SKILL.md \
  -o .claude/skills/FAST_A2A_APP/SKILL.md
```

Then prompt your agent: *"Use the fast-a2a-app skill to scaffold a pydantic-ai-based holiday-planning agent with a `recommend_destinations` tool."* The skill takes care of `pyproject.toml` deps, the two-file layout, the `AgentCard` fields, history wiring, and the boot test.

---

## Documentation

- **[Design choices](docs/design.md)** — what the library is, what it isn't, and the trade-offs behind those decisions
- **[Architecture](docs/architecture.md)** — module layout, storage, conversation history injection, the streaming pipeline
- **[API reference](docs/api.md)** — every public symbol with parameters and examples
- **[How-to guides](docs/how-to.md)** — prompt management, multi-part artifacts, image uploads, progress reporting, tracing, custom storage backends

---

## License

MIT
