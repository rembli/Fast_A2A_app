# API reference

Every public symbol exported from `fast_a2a_app`. For task-oriented examples (prompt tuning, uploads, multi-part responses, typed widgets), see the [How-to guides](how-to.md).

```python
from fast_a2a_app import (
    # Server
    build_a2a_app, mount_a2a, build_invoke, build_stream_invoke,
    # Business agents (AI Hub Agent Library)
    mount_business_agents, BusinessAgents, get_business_agent, current_business_agent, ConfigError,
    # UI
    a2a_ui, build_a2a_ui,
    # Embedded artifact primitives
    text_artifact, data_artifact, file_artifact, image_artifact,
    # Specialised artifacts (typed `_type` envelopes)
    table_artifact, prompt_suggestions_artifact, map_artifact,
    # Typed-artifact registry
    ArtifactType, ArtifactTypeRegistry, artifact_types,
    # Prompt helpers (Level 2 building blocks)
    get_user_input, get_task_history, format_history,
    # Progress
    report_progress,
    # Tracing (OpenTelemetry)
    configure_tracing, traced_tool, inject_trace_headers,
    # Storage / executor (lower-level)
    A2ATaskStore,
    MemoryTaskStore, RedisTaskStore, MongoTaskStore, PostgresTaskStore,
    ConfigurableAgentExecutor, ContextAwareRequestContextBuilder,
)
```

---

## `build_a2a_app(...)`

Assembles a Starlette ASGI app implementing the A2A protocol (an [`A2AApp`](#a2aapp)). Mount it with `mount_a2a`.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `agent_card` | `AgentCard` | required | Pre-built A2A agent card (name, description, version, `supported_interfaces`, skills, capabilities) |
| `invoke` | `Callable \| None` | `None` | Non-streaming callable — wrap with `build_invoke()` |
| `stream_invoke` | `Callable \| None` | `None` | Streaming callable — wrap with `build_stream_invoke()` |
| `system_prompt` | `str \| None` | `None` | Prepended to every prompt before history and user input (Level 1) |
| `history_max_lines` | `int` | `12` | Number of prior conversation lines to inject; `0` disables history (Level 1) |
| `prompt_builder` | `Callable \| None` | auto | Custom `(RequestContext) -> str`; overrides `system_prompt` and `history_max_lines` (Level 2/3) |
| `on_task_start` | `Callable[[str], Awaitable] \| None` | `None` | Called before each task — useful for metrics or per-task locks |
| `on_task_cancel` | `Callable[[str, str], Awaitable] \| None` | `None` | Called on cancel with `(context_id, task_id)` |
| `task_store` | `A2ATaskStore \| None` | `MemoryTaskStore()` | Task store implementing the `A2ATaskStore` Protocol. Omit for the in-process `MemoryTaskStore` (single-process only); pass `RedisTaskStore.from_url(...)` / `MongoTaskStore.from_uri(...)` / `PostgresTaskStore.from_dsn(...)` for multi-process deployments. |
| `auth_settings` | `OIDCSettings \| None` | installed settings | Used to stamp the bearer requirement on the cards |
| `extended_agent_card` | `AgentCard \| None` | `None` | Card returned by the extended-card call; defaults to the public card when another extended-card option is set |
| `extended_card_modifier` | `Callable[[AgentCard, ServerCallContext], Awaitable[AgentCard]] \| None` | `None` | Returns the extended card for this call; `get_caller(context)` says who asks |
| `extended_card_extra` | `Callable[[Caller], dict \| Awaitable[dict]] \| None` | `None` | Fields merged into the extended-card JSON result, for platform fields outside the A2A schema (e.g. `owner`, `acl`) |
| `enable_v0_3_compat` | `bool` | `True` | Also serve the A2A v0.3 method names on the same endpoint |
| `debug` | `bool` | `False` | Include exception details in failure messages and surface them in the UI |

Setting any `extended_*` option serves the authenticated extended card (`GetExtendedAgentCard`, v0.3
`agent/getAuthenticatedExtendedCard`; `EXTENDED_CARD_METHODS`) and sets `capabilities.extended_agent_card` on the public
card. See [how-to: authenticated extended card](how-to.md#authenticated-extended-agent-card).

---

## `mount_a2a(app, a2a_app, path="/a2a")`

Mounts the app from `build_a2a_app` on your FastAPI `app` at `path`, reachable **with and without** the trailing slash.
Use it instead of `app.mount("/a2a", ...)`: a plain mount only matches `/a2a/...`, so `POST /a2a` gets a redirect, or a
404 once the chat UI is mounted at `/`. Clients and platforms often post to the bare path (a card `url` without slash, a
base URL plus `/a2a`). The bare path is served directly, without a redirect, and the order relative to the UI mount does
not matter.

```python
mount_a2a(app, build_a2a_app(agent_card=card, stream_invoke=build_stream_invoke(run)))
app.mount("/", build_a2a_ui())
```

---

## `build_invoke(run)`

Wraps any `async (prompt: str) -> str | Artifact` function — or `async (prompt: str, context: RequestContext) -> str | Artifact` — as a non-streaming A2A invoke.

The framework inspects your function's signature with `inspect.signature` and forwards the `RequestContext` only when you declare a second positional parameter. See [How-to → Reading raw input with `RequestContext`](how-to.md#reading-raw-input-with-requestcontext).

```python
from a2a.server.agent_execution import RequestContext
from a2a.types import Artifact
from fast_a2a_app import build_a2a_app, build_invoke, mount_a2a, text_artifact

# (1) bare text
async def echo(prompt: str) -> str:
    return f"echo: {prompt}"

# (2) text + context
async def echo_with_ctx(prompt: str, context: RequestContext) -> str:
    return f"{context.context_id}: {prompt}"

# (3) full multi-part artifact
async def multipart(prompt: str) -> Artifact:
    return text_artifact(f"Result for: {prompt}")

mount_a2a(app, build_a2a_app(agent_card=card, invoke=build_invoke(echo)))
```

---

## `build_stream_invoke(run)`

Wraps any of these shapes as a streaming A2A invoke:

```python
async def fn(prompt: str) -> AsyncIterable[str | Artifact]: ...
async def fn(prompt: str, context: RequestContext) -> AsyncIterable[str | Artifact]: ...
```

Yields can mix plain strings (streamed as text deltas into one bubble) and full `Artifact` objects (each rendered as its own bubble). Also sets up the `report_progress()` ContextVar so live progress updates work out of the box — call `report_progress("step 2/5…")` anywhere during execution and it appears as a working-status event in the chat UI.

```python
async def stream_invoke(prompt: str, context: RequestContext):
    yield text_artifact("Working…")
    yield table_artifact(rows=[["a", 1], ["b", 2]], columns=["k", "v"])
    yield prompt_suggestions_artifact(
        [{"label": "Refine", "prompt": "Refine the answer."}],
        text="Anything else?",
    )
```

---

## `report_progress(message)`

Pushes a status string to the chat UI spinner. Has no effect outside a streaming context (safe to call unconditionally).

```python
@agent.tool
async def long_computation(ctx, n: int) -> str:
    report_progress(f"Computing step 1/{n}…")
    ...
    report_progress(f"Computing step 2/{n}…")
    return result
```

---

## `RequestContext` helpers

### `get_user_input(context)`

Returns the current user message text from a `RequestContext`. Use this in a custom `prompt_builder` so you don't need to know the internal SDK method name:

```python
from fast_a2a_app import get_user_input

def my_prompt(context) -> str:
    return f"Respond in JSON:\n{get_user_input(context)}"
```

### `get_task_history(context)`

Returns prior conversation as a list of `(role, text)` tuples ordered oldest → newest. `role` is the literal `"user"` or `"agent"`. Pulls from every `Task` in `context.related_tasks` (history messages + agent text artifacts). Returns `[]` when there is no prior history.

```python
for role, text in get_task_history(context):
    if role == "user":
        ...
```

> Agent text is sourced from BOTH `task.history` *and* `task.artifacts`. That includes transient status messages emitted via `report_progress`. When you want artifact-only agent text (e.g. for typed-message-history frameworks like pydantic-ai), walk `context.related_tasks` directly — see [`build_message_history` patterns in the examples](../examples/holiday-planner/agent.py).

### `format_history(history, *, max_lines=12, header="Conversation so far:")`

Renders `(role, text)` pairs as a prompt prefix — caps to the most recent `max_lines`, formats each as `"User: …"` / `"Agent: …"`, and prepends `header`. Returns `""` when the list is empty or `max_lines <= 0`.

```python
from fast_a2a_app import format_history, get_task_history, get_user_input

def my_prompt(context) -> str:
    return (
        "You are an expert.\n\n"
        + format_history(get_task_history(context), max_lines=6)
        + get_user_input(context)
    )
```

---

## Artifact builders

The package splits builders into two tiers: **embedded primitives** that wrap A2A protocol Parts directly, and **specialised artifacts** that carry a typed `_type` discriminator and route to a dedicated UI renderer. Anything without a recognised `_type` falls through to a generic key-value block.

### Embedded primitives

| Helper | Returns | UI rendering |
|---|---|---|
| `text_artifact(text, *, name="result")` | text-only Artifact | markdown bubble |
| `data_artifact(data, *, name="data", text=None)` | structured-data Artifact (protobuf `Value`); accepts any JSON-compatible dict. **NaN / ±Inf scrubbed to `None`** before reaching the proto so pandas data with missing cells round-trips through the task store's `MessageToJson` cleanly. | When `data._type` matches a registered typed renderer → that widget; otherwise generic key-value block |
| `file_artifact(content=None, *, url=None, filename, media_type, name=None, text=None)` | file Artifact — pass exactly one of inline `content` bytes or a `url` reference | download card; `image/*` media types render inline |
| `image_artifact(image_bytes=None, *, url=None, media_type="image/png", caption=None, filename=None, name="image")` | image Artifact — inline bytes or a stored URL | inline image preview + click-to-fullscreen (with prompt-suggestion pills surfaced from the same turn) |

### Specialised artifacts (typed `_type` envelopes)

Each ships with a matching JS renderer in `fast_a2a_app/ui/renderers/<TAG>.js`. Registered automatically at package import via autodiscover.

| Helper | `_type` | UI rendering |
|---|---|---|
| `table_artifact(rows, *, columns=None, caption=None, name="table")` | `"TABLE"` | Real HTML `<table>` — column headers, alternating row shading, right-aligned monospace numerics, em-dash for nulls, horizontal-scroll for wide schemas |
| `prompt_suggestions_artifact(suggestions, *, text=None, name="prompt_suggestions")` | `"PROMPT_SUGGESTIONS"` | Row of clickable pill buttons; click submits the suggestion's `prompt` as the next user message. Clicked pill is highlighted (visual breadcrumb) and siblings dim. |
| `map_artifact(markers, *, center=None, zoom=None, caption=None, name="map")` | `"MAP"` | Interactive Leaflet/OpenStreetMap map (Leaflet lazy-loaded from CDN on first map). `markers` is `[{lat, lng, label?, popup?}, …]`; invalid coords dropped silently. |
| `document_artifact(documents, *, caption=None, name="document")` | `"DOCUMENT"` | Inline card with a thumbnail viewer, prev/next chrome (hidden when only one document), filename + size pills, and a download chip. When a document carries a non-empty `pages` list the thumbnail becomes click-to-expand and opens a fullscreen modal that vertically stacks every page for native-scroll reading. |
| `documents_artifact(documents, *, name="documents")` | `"DOCUMENTS"` | Fixed right-edge workspace panel listing every file with size/mtime, per-row version-history toggle (`v3 ▸` expands a sub-list), and download chips. Updates in place across turns instead of pushing a new card — emit at the end of every turn to mirror current workspace state. |

```python
from fast_a2a_app import (
    text_artifact, data_artifact, file_artifact, image_artifact,
    table_artifact, prompt_suggestions_artifact, map_artifact,
    document_artifact, documents_artifact,
)

async def stream_invoke(prompt, context):
    yield text_artifact("Computing…")
    yield table_artifact(
        rows=[["APAC", 38400], ["EMEA", 22000]],
        columns=["region", "revenue"],
        caption="Top regions",
    )
    yield image_artifact(url="/charts/abc.png", caption="Year-over-year")
    yield map_artifact(
        [{"lat": 41.9028, "lng": 12.4964, "label": "Rome"}],
        caption="Suggested destination",
    )
    yield prompt_suggestions_artifact(
        [{"label": "Drill into APAC", "prompt": "Break down APAC by country."}],
        text="What next?",
    )
    yield document_artifact(
        [{
            "filename": "report.pdf",
            "downloadUrl": "/download/ctx/report.pdf",
            "thumbnailUrl": "/download/ctx/.previews/report/page-1.png",
            "pages": ["/download/ctx/.previews/report/page-1.png"],
        }],
        caption="Here's the rendered report.",
    )
    yield documents_artifact(
        [{"filename": "report.pdf",
          "downloadUrl": "/download/ctx/report.pdf",
          "sizeBytes": 31415}],
    )
```

### URL form vs. inline bytes

`image_artifact` and `file_artifact` both accept either inline `content` / `image_bytes` *or* a `url`. The URL form keeps large binaries out of the wire transcript and the browser's `localStorage` — store the bytes in your own backend (object store, sibling FastAPI endpoint, CDN) and ship just the URL.

### Typed-artifact registry

`artifact_types` is a process-wide `ArtifactTypeRegistry` populated at import time by walking `fast_a2a_app/server/artifacts/` and registering every uppercase `<TAG>.py` module.

```python
from fast_a2a_app import artifact_types, ArtifactType, ArtifactTypeRegistry

# Built-ins after import:
[t.tag for t in artifact_types.all()]
# → ['DOCUMENT', 'DOCUMENTS', 'MAP', 'PROMPT_SUGGESTIONS', 'TABLE']

# Register your own at runtime:
artifact_types.register("MYAPP_TIMELINE", builder=timeline_artifact)
```

| Method | Purpose |
|---|---|
| `register(tag, *, builder=None)` | Adds (or overrides) a `(tag, builder)` pair |
| `unregister(tag)` | Removes a tag from the registry |
| `get(tag)` | Returns the `ArtifactType` record or `None` |
| `builder(tag)` | Convenience accessor for the Python builder |
| `all()` | All registered types in registration order |

Adding a new typed widget = drop `<TAG>.py` in `server/artifacts/` (and optionally `<TAG>.js` in `ui/renderers/` for a bespoke UI; missing JS falls through to the generic key-value renderer). See [How-to → Adding a new typed widget](how-to.md#adding-a-new-typed-widget).

---

## UI

### `a2a_ui`

Pre-built Starlette ASGI app serving the self-contained single-page chat interface. No build step, no npm. Mount it at `"/"` to serve the UI with default settings (no file upload).

```python
app.mount("/", a2a_ui)
```

### `build_a2a_ui(...)`

Build a fresh UI app with configuration applied at template-substitution time.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `file_upload_api` | `str \| None` | `None` | URL the paperclip should `POST` files to as `multipart/form-data`. Endpoint must return `{id, url, mediaType, filename}`. When `None`, the attach button is hidden. |
| `accepted_file_types` | `list[str] \| str \| None` | `None` (images only) | What the file picker accepts. Same format as the HTML `<input accept>` attribute — file extensions (`".csv"`), MIME types (`"text/csv"`), or wildcards (`"image/*"`). Pass a list (joined with commas) or a pre-formatted string. |

```python
app.mount("/", build_a2a_ui(
    file_upload_api="/uploads",
    accepted_file_types=[".csv", ".xlsx", "text/csv"],
))
```

The UI reads the agent card from `/a2a/.well-known/agent-card.json` to populate the header name and the collapsible info panel.

#### Served routes

`build_a2a_ui` returns a Starlette app that serves four assets:

| Route | Content |
|---|---|
| `/` | `index.html` with `/* UI_CONFIG */` and `/* DATA_TYPE_RENDERERS */` placeholders substituted |
| `/styles.css` | The chat UI's stylesheet (Tailwind overrides + dark-mode rules + table-zebra + pill-selected) |
| `/app.js` | The chat UI's JavaScript bundle |
| `/a2a-ui.png` | Logo asset |

Renderer files from `fast_a2a_app/ui/renderers/*.js` are concatenated into the served HTML at build time; they're not exposed as separate URLs.

---

## Authentication

### `install_auth(app, *, settings=None)`

Adds Microsoft Entra ID bearer-token protection to a Starlette app. Settings are read from `ENTRA_CLIENT_ID` and `ENTRA_TENANT_ID` (`OIDCSettings.from_env()`), or passed explicitly. When neither is set, auth is off and the app stays open. Setting only one of them raises `ValueError`.

When enabled it:

- adds a gate that requires `Authorization: Bearer <jwt>` on every path except the UI shell, `/health`, `/ready`, and the public agent card (`/.well-known/agent-card.json`). A missing or invalid token gets `401` with a `WWW-Authenticate: Bearer` challenge, unless `anonymous` callers are admitted on the API prefixes. A valid token of a kind the agent does not admit gets `403 {"error": "caller_not_allowed", "accepted": [...]}`.
- registers `GET /api/auth-config`, which returns `{enabled, clientId, authority, scopes}` for the UI.
- exposes the caller as `request.state.caller` (a `Caller`) and, for compatibility, `request.state.user`.

It returns the resolved `OIDCSettings`. Pass it to `auth_ui_kwargs` and `build_a2a_app(auth_settings=...)`.

#### Who may call: `A2A_CALLERS`

Comma-separated, any of:

| Kind | The caller presents | Typical use |
|---|---|---|
| `anonymous` | nothing | local dev, intranet-only agents (the network is the trust boundary) |
| `app` | an application token for `<client_id>/.default` (client credentials, managed or workload identity) | service-to-service, bridges, schedulers |
| `user` | a delegated token for `<client_id>/<A2A_BEARER_USER_SCOPE>` (default `access_as_user`): the chat UI's sign-in, or an on-behalf-of token a service obtained for the user | agents that act on the user's own data |

Default `app,user`. The agent card advertises exactly this set: an `entra-app` client-credentials scheme and/or an `entra-user` authorization-code scheme, one security requirement per scheme (alternatives), plus an empty requirement when `anonymous` is admitted. `A2A_BEARER_FLOW` and `A2A_BEARER_OPTIONAL` are deprecated aliases (`user` → `A2A_CALLERS=user`; `true` → adds `anonymous`).

#### Platform tokens for the extended card: `A2A_EXTENDED_CARD_ANY_AUDIENCE`

Default `true`: the gate accepts a token of **any audience** from the tenant (signature, issuer and expiry still verified)
for the extended-card call only, so a platform can read the card with its users' tokens. Every other call keeps the
pinned audience. `false` pins the audience for this call too.

### `Caller`

Who is calling, as established by the gate. Frozen dataclass:

| Field | Meaning |
|---|---|
| `kind` | `anonymous`, `app` or `user` (also `is_anonymous` / `is_app` / `is_user`) |
| `app_id`, `app_name` | the client that obtained the token (`azp`/`appid`, `app_displayname`): the calling service, or for `user` the service that acts on the user's behalf (the chat SPA itself for a browser sign-in) |
| `tenant_id` | `tid` |
| `user_id`, `user_name`, `user_email`, `scopes` | the user behind a delegated token (`oid`, `name`/`preferred_username`, `email`/`preferred_username`/`upn`, `scp`) |
| `roles` | app roles granted to the caller |
| `claims` | every verified claim |
| `token` | the raw bearer, for an on-behalf-of exchange when the agent calls a downstream API as the user |
| `display` | a short label for logs and prompts, e.g. `Dani Doe (via switch-bridge)` or `anonymous` |

Classification: an application token has no `scp` and its `sub` equals the service principal's `oid` (or carries `idtyp=app`); anything with `scp` or a user profile is a delegated token.

### `get_caller(context)` and `current_caller()`

```python
from fast_a2a_app import get_caller, current_caller

async def invoke(prompt: str, context: RequestContext) -> str:
    caller = get_caller(context)              # inside invoke / stream_invoke / prompt_builder
    if caller.is_user:
        ...                                   # caller.user_name, caller.user_email, caller.token for OBO
    elif caller.is_app:
        ...                                   # caller.app_id: which service is calling
    ...

def my_tool(...):
    if not current_caller().is_user:          # anywhere inside the request: tools, helpers, spawned tasks
        raise PermissionError("needs a signed-in user")
```

Both return an anonymous `Caller` when auth is off or outside a request. `build_a2a_app` installs a `CallerAwareServerCallContextBuilder` so the gate's caller travels with the A2A call context; `get_caller` reads `context.call_context.state["caller"]`.

### `auth_ui_kwargs(settings=None, *, auth_config_url="/api/auth-config")`

Returns the `build_a2a_ui` kwargs that enable sign-in in the chat UI, or `{}` when auth is off.

```python
from fast_a2a_app import build_a2a_ui, install_auth, auth_ui_kwargs

SETTINGS = install_auth(app)
app.mount("/", build_a2a_ui(**auth_ui_kwargs(SETTINGS)))
```

The browser signs in with MSAL.js (SPA flow, no client secret) and sends the ID token as the bearer. Backend callers that share the login send the same token. The app registration must list the origin root as a **Single-page application** redirect URI.

---

## Business agents

See [how-to: business agents](how-to.md#business-agents) for the why and a walkthrough.

### `mount_business_agents(app, a2a, settings, *, config_store=None, path="/a2a", auth_settings=None)`

Serves the AI Hub Agent Library contract and one A2A endpoint per business agent at `/{id}/a2a`. Returns the
`BusinessAgentService` (the same service the routes and chat commands use).

| Parameter | Description |
|---|---|
| `app` | your FastAPI app; the routes go to the front of its routes |
| `a2a` | the `A2AApp` from `build_a2a_app` (the foundational agent). Its endpoint is updated in place: chat commands, `get_business_agent`, owner and ACL on its extended card |
| `settings` | `BusinessAgents` |
| `config_store` | where business agents are kept; default `config_store_for(a2a.task_store)` |
| `path` | where the foundational agent is mounted (its schema copy and reserved id) |
| `auth_settings` | `OIDCSettings`; default the settings `install_auth` resolved. With sign-in off every access check passes |

### `BusinessAgents`

| Field | Default | Description |
|---|---|---|
| `schema` | empty object schema | JSON Schema of `business_config_value`: the AI Hub's form, the validation, the defaults |
| `validate` | `None` | `validate(value, caller) -> value`, sync or async; runs after the schema check; raise `ConfigError` to refuse |
| `owner` | `""` | owner of the foundational agent and of business agents created without a signed-in user |
| `acl` | manage `[]`, use `["*"]`, see `["*"]` | default `groups_manage` / `groups_use` / `groups_see`; a business agent's own ACL overrides it per key |
| `admins` | `()` | e-mails that manage every business agent |
| `admin_roles` | `()` | app roles on the token that manage every business agent (e.g. the AI Hub's service principal) |
| `is_admin` | `None` | `is_admin(caller) -> bool`: further administrators (never consulted for anonymous callers) |
| `on_deleted` | `None` | `on_deleted(id)`, sync or async, after a business agent was deleted |
| `groups` | token `groups` claim | `groups(caller) -> iterable of group ids`, sync or async |
| `commands` | `True` | answer `/create`, `/config`, `/settings`, `/delete`, `/agents` before `invoke`; with `False`, call `service.handle_command(text, caller, business_agent)` yourself |
| `base_url` | derived | public base URL; default the foundational card's interface URL without `/a2a`, else the request's |
| `max_agents` | `None` | optional cap on the number of business agents |

### `get_business_agent(context)` and `current_business_agent()`

The `BusinessAgent` a request runs as, or `None` on the foundational endpoint. `get_business_agent` takes the A2A
`RequestContext`; `current_business_agent` works anywhere inside `invoke` / `stream_invoke` (tools, helpers, spawned
tasks).

`BusinessAgent` fields: `id`, `config` (stored value over the schema defaults), `owner`, `acl`, `card` (public card
JSON), `record` (`BusinessAgentRecord`).

### `ConfigError`

Raise it from `validate` to refuse a value; the message goes to the caller (HTTP 400, or the chat reply).

### Config stores

`ConfigStore` is the protocol: `get(id)`, `list()`, `put(record, *, expected_version)` (`None` = create-if-absent;
raises `VersionConflict` on a lost race), `delete(id, *, expected_version=None)`. Records are
`BusinessAgentRecord(id, business_config_value, agent_card, extended_card, version, created_at, created_by, updated_at,
updated_by)` and never expire.

`config_store_for(task_store)` returns the config store on the task store's database:

| Task store | Config store | Where |
|---|---|---|
| `MemoryTaskStore` (or none) | `MemoryConfigStore` | a dict: **lost on restart** |
| `SqliteTaskStore` | `SqliteConfigStore` | table `a2a_business_agents`, same connection and writer lock |
| `PostgresTaskStore` | `PostgresConfigStore` | table `a2a_business_agents` (jsonb), same pool |
| `RedisTaskStore` | `RedisConfigStore` | hash `a2a:business_agent:{id}` + set `a2a:business_agents` |
| `MongoTaskStore` | `MongoConfigStore` | collection `business_agents` |

Each can also be built on its own: `SqliteConfigStore.from_path(...)`, `PostgresConfigStore.from_dsn(...)`,
`RedisConfigStore.from_url(...)`, `MongoConfigStore.from_uri(...)`.

### `A2AApp`

What `build_a2a_app` returns: a Starlette `Router` that also keeps its `build_kwargs` and `task_store`.
`variant(**overrides)` builds a sibling with some arguments replaced; `adopt(other)` serves `other`'s endpoint in place.
`mount_business_agents` uses both; agent code rarely needs them.

---

## Tracing

See [Tracing (OpenTelemetry)](how-to.md#tracing-opentelemetry) for what is traced and the environment variables.

### `configure_tracing(service_name=None) -> bool`

Sets up tracing for the process, once; `build_a2a_app` calls it with the agent card's name, and later calls
return the first result. Exports over OTLP/HTTP to `OTEL_EXPORTER_OTLP_ENDPOINT`; in Kubernetes without one, to
`tracing.DEFAULT_OTLP_ENDPOINT` (`http://otel-collector.observability:4318`). Keeps a tracer provider the app
installed first. Instruments httpx (client spans, `traceparent` on every request) and pydantic-ai (unless already
instrumented). `service_name` applies only when neither `OTEL_SERVICE_NAME` nor `service.name` in
`OTEL_RESOURCE_ATTRIBUTES` is set. Returns `True` when spans are recorded.

### `traced_tool(fn=None, *, name=None)`

Decorator for sync and async tool functions: each call is a span `execute_tool <name>` (`gen_ai.tool.name`), failed
when the function raises. For frameworks other than pydantic-ai, which is traced already.

### `inject_trace_headers(headers=None) -> dict`

Adds `traceparent` (and `tracestate`) of the current span to `headers` and returns them, for HTTP clients other
than httpx.

---

## Storage

### `A2ATaskStore` (Protocol)

Pluggable storage for tasks, context indices, and cancel signals.

```python
class A2ATaskStore(Protocol):
    async def save(self, task, call_context): ...
    async def get(self, task_id): ...
    async def list_by_context(self, context_id, exclude_task_id=None): ...
    async def signal_cancel(self, task_id): ...
    async def is_cancel_signalled(self, task_id): ...
```

Implement this against any datastore and pass it to `build_a2a_app(task_store=...)`. Four built-in implementations ship in `fast_a2a_app.server.task_stores`:

| Store | When to use | Constructor |
|---|---|---|
| `MemoryTaskStore` | Dev, tests, single-process demos. The default when `task_store` is omitted. State lives in RAM — no persistence, no cross-instance cancel. | `MemoryTaskStore()` |
| `RedisTaskStore` | Production. Native TTL, horizontal scale, cross-instance cancel via short-TTL keys. | `RedisTaskStore(client)` or `RedisTaskStore.from_url("redis://…")` |
| `MongoTaskStore` | Production where Mongo is the operational data store. TTL indexes drop expired docs server-side. | `MongoTaskStore(client, database_name="fast_a2a")` or `await MongoTaskStore.from_uri("mongodb://…")` |
| `PostgresTaskStore` | Production where Postgres is the operational data store. `expires_at` columns + read-time filtering. | `PostgresTaskStore(pool)` or `await PostgresTaskStore.from_dsn("postgresql://…")` |

Every store logs an `INFO` line on initialization so the console makes it obvious which backend is live; `MemoryTaskStore` additionally warns about its single-process limitation.

### `MemoryTaskStore`

In-process dict store, no external service required.

```python
from fast_a2a_app import MemoryTaskStore, build_a2a_app

# Explicit (same as the default)
build_a2a_app(..., task_store=MemoryTaskStore())

# Or simply omit task_store and the default is applied for you.
```

### `RedisTaskStore`

Redis-backed store. Key layout:

| Key | TTL |
|---|---|
| `a2a:task:{id}` (full task JSON) | 24 h |
| `a2a:context:{cid}:tasks` (HASH `task_id → sequence`) | 24 h |
| `a2a:cancel:{id}` (cancel signal) | 5 min |

```python
from fast_a2a_app import RedisTaskStore, build_a2a_app

build_a2a_app(
    ...,
    task_store=RedisTaskStore.from_url("redis://localhost:6379"),
)
```

### `MongoTaskStore`

Async MongoDB-backed store using `motor` and TTL indexes (`tasks.expires_at` = 24 h, `cancel_signals.expires_at` = 5 min). `from_uri` creates the indexes for you; if you build the store from a pre-existing `AsyncIOMotorClient`, call `await store.ensure_indexes()` once before serving traffic.

```python
from fast_a2a_app import MongoTaskStore, build_a2a_app

store = await MongoTaskStore.from_uri("mongodb://localhost:27017")
build_a2a_app(..., task_store=store)
```

Collections live in the `fast_a2a` database by default — override via the `database_name=` argument.

### `PostgresTaskStore`

Async Postgres-backed store using `asyncpg`. `from_dsn` creates the schema (three tables + indexes) on first call; if you build it from a pre-existing pool, call `await store.ensure_schema()` once before serving traffic. Expired rows are filtered at read time via `expires_at > NOW()` — schedule an external sweeper if disk reclamation matters.

```python
from fast_a2a_app import PostgresTaskStore, build_a2a_app

store = await PostgresTaskStore.from_dsn(
    "postgresql://user:pw@localhost/fast_a2a",
)
build_a2a_app(..., task_store=store)
```

---

## Low-level

### `ConfigurableAgentExecutor`

The internal executor that runs `invoke` / `stream_invoke` against the A2A SDK's event loop. Honours `on_task_start` / `on_task_cancel` hooks and surfaces `report_progress` calls as `TASK_STATE_WORKING` status events. Rarely instantiated directly — `build_a2a_app` wires it up for you.

### `ContextAwareRequestContextBuilder`

Builds a `RequestContext` whose `related_tasks` is populated from the task store. The SDK calls this internally; supply a custom one to `build_a2a_app(request_context_builder=...)` if you need to override how prior turns are loaded.

### `ArtifactType` / `ArtifactTypeRegistry`

Dataclass + registry described above under [Typed-artifact registry](#typed-artifact-registry).

```python
@dataclass(frozen=True)
class ArtifactType:
    tag: str                                            # `_type` discriminator value
    builder: Callable[..., Artifact] | None = None      # optional Python helper
```

### `clean_up_stale_tasks`

```python
async def clean_up_stale_tasks(
    task_store: A2ATaskStore,
    *,
    on_task_recover: Callable[[str, A2ATaskStore], Awaitable[None]] | None = None,
    threshold_secs: float = 30,
) -> list[str]: ...
```

Sweeps the task store for `TASK_STATE_WORKING` tasks whose heartbeat is older than `threshold_secs` (default 30 s) and routes each through `on_task_recover` (if supplied) before default-finalizing them as `TASK_STATE_FAILED`. Call from app lifespan startup — after the task store opens and after `DBOS.launch()` — so a crashed-then-restarted process reconciles stuck tasks without waiting for a client to poll. Returns the list of `task_id`s touched. The same lazy heartbeat check fires on every `GetTask` / `SubscribeToTask`; `clean_up_stale_tasks` covers the no-traffic case. See [Crash recovery](how-to.md#crash-recovery).

### `bind_executor`

```python
@contextlib.asynccontextmanager
async def bind_executor(task_id: str, task_store: A2ATaskStore): ...
```

Async context manager that re-binds the request-scoped `ContextVar`s `report_progress(...)` reads (`_current_executor` + `_current_task_id`), so progress writes from inside the `async with` block land on `task_id` and reach any subscribed UI via the store's live-tail. Use it from a custom `on_task_recover` hook to actively re-drive a stuck task after a worker crash — see Policy B under [Crash recovery](how-to.md#crash-recovery). Outside a normal A2A request this is the only way to make `report_progress` non-silent.

---

## Versioning

Current release: **0.6.0**. `__version__` is also exported at module level:

```python
import fast_a2a_app
fast_a2a_app.__version__  # → "0.6.0"
```

See [CHANGELOG.md](../CHANGELOG.md) for the full release history.
