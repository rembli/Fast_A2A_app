# Changelog

## 0.18.0

### Added

- **OpenTelemetry tracing for every agent**, set up by `build_a2a_app`:
  - a server span per A2A request (`a2a SendMessage`, …) that continues the caller's `traceparent` and records the
    JSON-RPC method, request id and error code, the HTTP status, and who called (`a2a.caller.kind`, `app_id`,
    `app_name`, `tenant_id`, `user_id`; no names or emails). A streamed answer is timed to its last event;
  - an `a2a.execute` span per agent run with task id, context id, business agent id and final state;
  - httpx instrumentation: outgoing calls (other agents, LLM APIs) get client spans and carry `traceparent`, so
    the called agent joins the trace;
  - pydantic-ai instrumentation (model requests and tool calls), unless the app instrumented it already. Prompts and
    tool payloads only with `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`;
  - the a2a-sdk's own spans and an app's own tracer provider (e.g. logfire) are kept and share the one endpoint.
- Export over OTLP/HTTP to `OTEL_EXPORTER_OTLP_ENDPOINT`. In Kubernetes without one, the default is the AI Hub
  cluster collector `http://otel-collector.observability:4318`. `OTEL_SERVICE_NAME` defaults to the agent card's
  name as a slug. `OTEL_TRACES_EXPORTER=none` / `OTEL_SDK_DISABLED=true` turn it off.
- `configure_tracing(service_name=None)`, `traced_tool` (spans for tools of other frameworks) and
  `inject_trace_headers(headers)` (for HTTP clients other than httpx).
- New dependencies: `opentelemetry-api`, `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http`,
  `opentelemetry-instrumentation-httpx`.

## 0.17.1

### Added

- `BusinessAgents.is_admin(caller)` for agent-specific administrators, and `on_deleted(id)` (sync or async) to release
  what the agent keeps per business agent.
- `BusinessAgentService.handle_command(text, caller, business_agent)`: with `BusinessAgents(commands=False)` an agent
  runs the business-agent chat commands itself, in its own order (e.g. never on overheard messages).

### Changed

- Chat changes (`/create`, `/settings`, `/delete`) need a signed-in user or an administrator. A chat bridge calls with
  its own app token on behalf of anyone in the room, so an app token is no longer enough.

### Fixed

- Ids that are the first segment of a router added with `include_router` (e.g. `/dev`) are reserved again on
  FastAPI >= 0.168, which wraps included routers lazily; such an id could be created as a business agent before.

## 0.17.0

### Added

- **Business agents (AI Hub Agent Library contract).** `mount_business_agents(app, a2a, BusinessAgents(...))` lets
  people create configured copies of an agent, each with its own card, owner, access groups and A2A endpoint at
  `/{id}/a2a`. The agent declares only the JSON Schema of its config, an optional `validate(value, caller)` hook and
  the default owner and ACL. The framework serves the rest:
  - the schema at `/.well-known/business-config-schema.json` (also below `/a2a/` and `/{id}/a2a/`), and the public
    cards and health at the root and at `/{id}/.well-known/...`;
  - `GET` / `POST` / `DELETE /{id}` and `GET /{id}/business-config.json`, with merge rules, skill selection,
    `ETag` / `If-Match` and 409 on a lost race;
  - the per-business-agent A2A endpoints, cached by version, and `url`, `owner` and `acl` on every extended card.
- **Chat commands** `/create`, `/config`, `/settings`, `/delete`, `/agents`, on the same service as the routes.
  `BusinessAgents(commands=False)` turns them off.
- **`get_business_agent(context)` / `current_business_agent()`**: the active business agent (`id`, `config` with schema
  defaults, `owner`, `acl`, `card`), or `None` on the foundational endpoint.
- **Config stores on the task store's database**: `MemoryConfigStore`, `SqliteConfigStore` (same connection and writer
  lock), `PostgresConfigStore`, `RedisConfigStore`, `MongoConfigStore`, the `ConfigStore` protocol and
  `config_store_for(task_store)`. The task stores expose their connection read-only for this (`SqliteTaskStore.connection`
  / `.write_lock`, `PostgresTaskStore.pool`, `RedisTaskStore.client`, `MongoTaskStore.database`).
- **Access control** from owner, `admins`, `admin_roles` and the ACL groups (`groups` claim of the token, or a
  `groups=` resolver). Users above Entra's group overage limit carry no `groups` claim; they are matched only by
  owner, `"*"` and admin role.
- **`A2AApp`**: `build_a2a_app` now returns this `Router` subclass. It keeps its build arguments and task store
  (`variant(**overrides)`, `adopt(other)`). It still works everywhere a `Router` did.
- The bearer gate reads a path policy that `mount_business_agents` registers. The schema, cards and health are public.
  The Library management routes accept tenant tokens of any audience, of an app or a user (never anonymous). A
  business agent's endpoint is treated like `/a2a`.
- Example `examples/business-agent` (SQLite, no API key). New dependency: `jsonschema`.

### Notes

- With the default `MemoryTaskStore` business agents live in memory and are lost on restart; use SQLite, Postgres,
  Redis or Mongo in production.

## 0.16.1

### Added

- **`mount_a2a(app, a2a_app, path="/a2a")`** mounts an A2A app reachable with and
  without the trailing slash. A plain `app.mount("/a2a", ...)` only matches `/a2a/...`:
  `POST /a2a` got a redirect, or a 404 once the chat UI was mounted at `/`, which is
  what platforms that append `/a2a` to a base URL send. The bare path is served
  directly, and the order relative to the UI mount no longer matters. Docs and
  examples use it; `app.mount` keeps working as before.

## 0.16.0

### Added

- **Authenticated extended agent card.** `build_a2a_app` serves the A2A call that
  returns a richer card to authenticated callers: `GetExtendedAgentCard` (v1) and
  `agent/getAuthenticatedExtendedCard` (v0.3). It is on when any of these is given,
  and the public card then advertises `capabilities.extendedAgentCard`:
  - `extended_agent_card`: the extended card (defaults to the public card);
  - `extended_card_modifier(card, context)`: async, returns the card for this call
    (`get_caller(context)` says who asks);
  - `extended_card_extra(caller)`: sync or async, returns fields merged into the
    JSON result on top of the card, for platform fields outside the A2A schema
    (e.g. the AI Hub's `owner` and `acl`).
  For a v0.3 call the card needs an interface a v0.3 client can use; each JSON-RPC
  interface of the extended card gets a `0.3` twin (same URL) unless the card
  declares a legacy interface already.
- **`A2A_EXTENDED_CARD_ANY_AUDIENCE`** (`OIDCSettings.extended_card_any_audience`):
  the gate accepts a tenant token of any audience (signature, issuer and expiry
  still verified) for the extended-card call only. For platforms that read the card
  with their users' tokens. **On by default** (`false` pins the audience for this call
  too); every other call keeps the pinned audience.
- `EXTENDED_CARD_METHODS`; `fast_a2a_app.auth.jsonrpc_method(body)`.

### Changed

- **The JSON-RPC endpoint also serves the A2A v0.3 method names** (`message/send`,
  `tasks/get`, ...), translated by the SDK. v1 calls are unchanged. Turn off with
  `build_a2a_app(enable_v0_3_compat=False)`.

## 0.15.0

### Added

- **Caller kinds.** `A2A_CALLERS` names who may call the agent, any combination of
  `anonymous` (no token), `app` (an application token: client credentials, managed or
  workload identity) and `user` (a delegated token: the chat UI's sign-in, or an
  on-behalf-of token another service obtained for the user). Default `app,user`.
  The gate enforces the set: a valid token of a kind the agent does not admit gets
  `403 {"error": "caller_not_allowed", "accepted": [...]}`; no token gets `401` with
  the challenge unless `anonymous` is admitted.
- **The agent card advertises exactly that set.** One OAuth2 scheme per bearer kind
  (`entra-app`: client credentials with `<client_id>/.default`; `entra-user`:
  authorization code with `<client_id>/<A2A_BEARER_USER_SCOPE>`), one security
  requirement per scheme (alternatives), and an empty requirement when anonymous
  callers are admitted, so a client can tell "no auth is fine" from "token required".
- **`Caller`**: who is calling, with the service identity (`app_id`, `app_name`,
  `tenant_id`, `roles`), the user identity for delegated tokens (`user_id`,
  `user_name`, `user_email`, `scopes`), every verified claim, and the raw `token`
  (for on-behalf-of exchanges downstream). An on-behalf-of caller carries both the
  user and the service that acted for them. Reach it with `get_caller(context)` in
  `invoke` / `stream_invoke` / `prompt_builder`, `current_caller()` from tools and
  helpers anywhere inside the request, or `request.state.caller` on any route.
- `OIDCSettings.callers`, `.accepts_anonymous / .accepts_app / .accepts_user`,
  `.app_scope`, `.user_scope`; `parse_callers()`; `CALLER_KINDS`.

### Changed

- **The audience is always pinned.** A token minted for another app in the tenant
  is no longer turned into a profile when anonymous callers are admitted; it is
  treated as no token. (`BearerValidator(accept_any_audience=...)` still exists but
  the gate no longer uses it.)
- The 401 challenge's `scope` is the application scope whenever app callers are
  admitted, else the delegated scope.
- `request.state.user` is kept for compatibility and now also set for app callers
  (`name` = the calling app's name or id, `email` = `None`); it is `None` for anonymous.

### Deprecated

- `A2A_BEARER_FLOW` and `A2A_BEARER_OPTIONAL` (and the `OIDCSettings.bearer_flow` /
  `bearer_optional` fields). They still work and are folded into `callers`
  (`A2A_BEARER_FLOW=user` → `user`; `A2A_BEARER_OPTIONAL=true` adds `anonymous`), with
  a warning at startup. Set `A2A_CALLERS` instead.

### Migration

- Nothing is required. To keep a card that advertised only the `app` flow, set
  `A2A_CALLERS=app`; with no setting the card now lists `app` and `user` as
  alternatives. Deployments with `A2A_BEARER_OPTIONAL=true` should switch to
  `A2A_CALLERS=anonymous,app,user` (or a narrower set) and expect foreign-audience
  tokens to count as anonymous.

## 0.14.0

### Changed (breaking)

- **Microsoft Entra sign-in moved to the SPA flow, and the bearer token is now
  the only credential.** The chat UI signs users in with MSAL.js (`PublicClientApplication`,
  redirect flow, vendored at `ui/vendor/msal-browser.min.js`). The server no longer
  runs an OIDC login with a client secret. The gate (`RequireAuthMiddleware`) admits a
  request only with a valid `Authorization: Bearer <jwt>`. The browser sends the
  Entra **ID token**; a backend caller that shares the login sends the same token, so
  no browser is needed. The token is validated for signature (JWKS), issuer, audience
  (= `ENTRA_CLIENT_ID`), and expiry.
- **`install_auth(app)` is configured only through `ENTRA_CLIENT_ID` and
  `ENTRA_TENANT_ID`.** Setting only one of them raises at startup. Auth is off when
  neither is set.
- **`OIDCSettings` derived fields are read-only.** `enabled`, `authority`,
  `discovery_url`, and `bearer_audience` are computed from the other fields. Passing
  them to the constructor raises `TypeError`.
- **`build_a2a_ui` takes `auth_config_url`** (default `/api/auth-config`), replacing
  the `login_url`, `logout_url`, `auth_status_url`, and `user_info_url` kwargs.
  Use `auth_ui_kwargs(settings)` to wire it.
- **Generic (non-Entra) OIDC providers are no longer supported.** The `OIDC_*`
  settings and `on_login` hook are removed.
- The 401 challenge's `scope` now advertises `<client_id>/access_as_user` in user
  mode. It previously always said `.default`.

### Added

- `GET /api/auth-config` returns `{enabled, clientId, authority, scopes}` so the UI can
  start MSAL. It returns `{enabled: false}` when auth is off.
- Bearer-only gate with RFC 6750 `WWW-Authenticate` challenges on 401. An optional mode
  (`A2A_BEARER_OPTIONAL=true`) admits API prefixes anonymously.
- The agent card advertises an OAuth2 `entra` security scheme when auth is enabled.

### Removed

- `ENTRA_CLIENT_SECRET`, `SESSION_SECRET`, `OIDC_*`, `A2A_BEARER_AUDIENCE`,
  `A2A_BEARER_ISSUER`, `on_login`, the `/auth/*` routes, `/api/me`, and the session
  cookie.

### Migration

1. In the Entra app registration, add a **Single-page application** redirect URI
   (the app's origin root, `https://<host>/`).
   Delete the client secret and any web redirect URI. A confidential-client
   registration fails with `AADSTS50011`.
2. Remove `ENTRA_CLIENT_SECRET`, `SESSION_SECRET`, `OIDC_*`, and `A2A_BEARER_*` from
   the environment.
3. For backend callers, send the same ID or access token as
   `Authorization: Bearer`. The audience must match `ENTRA_CLIENT_ID`.

## 0.10.0

### Changed

- **The A2A agent card is now served unauthenticated by default.** The auth
  gate previously treated `<base>/.well-known/agent-card.json` like any other
  `/a2a` path, answering anonymous callers with `401`. Per the A2A convention
  the public agent card is a discovery document — a client should be able to
  learn an agent (its skills, endpoint, capabilities) *before* authenticating —
  so the gate now admits anonymous requests for it. The path is matched by its
  `/.well-known/agent-card.json` suffix (sourced from the a2a-sdk's
  `AGENT_CARD_WELL_KNOWN_PATH`), so it stays public regardless of mount base
  (`/a2a`, site root, …). The richer **authenticated extended card** is
  unaffected and remains behind the gate.

  New `OIDCSettings.public_agent_card: bool` (default `True`) controls this.

  **Migration (behavior change):** deployments that relied on the agent card
  being gated behind login must set `public_agent_card=False` to restore the
  previous behavior. No change is needed to keep the new, spec-aligned default.

## 0.9.2

### Changed

- **The chat UI now posts uploads under the `/a2a` base.** The paperclip's
  upload `POST` was previously sent to the app-configured `file_upload_api`
  path verbatim (e.g. root `/uploads`), while the UI's JSON-RPC and agent-card
  requests already targeted `/a2a`. The UI now resolves `file_upload_api`
  under that same `/a2a` base, so `file_upload_api="/uploads"` uploads to
  `/a2a/uploads`. This lets a single `/a2a` origin serve both the browser UI
  and service-to-service A2A callers (which derive one base from the agent
  card), so an app no longer has to also expose its upload endpoint at the
  site root. Absolute URLs and paths already under `/a2a` pass through
  unchanged (re-prefixing is idempotent).

  **Migration (breaking for some apps):** an app must serve its upload
  endpoint under `/a2a` — e.g. mirror `POST /uploads` at `POST /a2a/uploads`
  (and the matching `GET`). Apps that already register the `/a2a`-prefixed
  mirror (the common pattern for A2A-reachable uploads) need no change.

## 0.9.1

### Added

- **Bearer challenge on 401 (service-to-service discovery).** When bearer
  acceptance is enabled (`A2A_BEARER_AUDIENCE` set, see 0.9.0), the auth gate
  now returns an RFC 6750 `WWW-Authenticate: Bearer` header on the `401` it
  sends to unauthenticated API requests. The challenge advertises the
  `resource` (the audience a token must carry), a ready-to-use
  `scope` (`<audience>/.default`), and the `authorization_uri` (the OIDC
  discovery document). A calling backend can read this, mint a token for the
  advertised audience, and retry — so an operator no longer has to pre-share
  the agent's audience out of band to wire up a service-to-service caller.
  No challenge is sent when bearer acceptance is off (behaviour unchanged).

## 0.8.1

### Changed

- **Docs: README documents the 0.8.0 feature set** — OIDC / Microsoft
  Entra sign-in, pluggable persistence (including `SqliteTaskStore`), and
  the new `secure-agent` example.
- **Tooling: standardized on Poetry** — `poetry.lock` is now the single
  source of truth and `uv.lock` was removed. (`uv.lock` had drifted ahead
  of `poetry.lock`, breaking `poetry install`.)

### Fixed

- **`examples/.env.example`: corrected the misleading Redis note.** No
  example requires Redis — `holiday-planner` and `image-creator` fall back
  to `MemoryTaskStore` when `REDIS_URL` is unset. The template no longer
  claims Redis is required, and `REDIS_URL` is commented out by default so
  copying it to `.env` doesn't force a connection to a Redis that isn't
  running.

## 0.8.0

### Added

- **`SqliteTaskStore` — single-file persistent task store.** A new
  [`fast_a2a_app.SqliteTaskStore`](src/fast_a2a_app/server/task_stores/sqlite.py)
  backend (via `aiosqlite`) persists tasks, the context index, cancel
  signals, and the replayable progress log to one on-disk file, so task
  state survives a restart with no external database. Build it with
  `await SqliteTaskStore.from_path("/data/tasks.db")` and pass it to
  `build_a2a_app(task_store=...)`. Single-process only (single writer,
  in-process progress tail) — use Redis/Postgres for a horizontally
  scaled fleet. Implements the full `A2ATaskStore` protocol, so the
  crash-recovery sweeper (`clean_up_stale_tasks`) works against it.
- **Generic OpenID Connect sign-in (`fast_a2a_app.auth`).** A drop-in
  login layer that secures the whole app (A2A server, chat UI, and your
  own routes) behind any OIDC provider — **Microsoft Entra ID by
  default**, plus Google / Okta / Keycloak / Auth0, etc. Standard
  authorization-code flow via `authlib` with provider discovery; **no
  MSAL, no provider SDKs**. One call: `install_auth(app)`. Configure via
  `ENTRA_CLIENT_ID` / `ENTRA_CLIENT_SECRET` / `ENTRA_TENANT_ID` (Entra)
  or `OIDC_CLIENT_ID` / `OIDC_CLIENT_SECRET` / `OIDC_ISSUER` (generic).
  Auth stays off locally when no credentials are present. Ships a
  pure-ASGI login gate (SSE-safe) and `/auth/*` + `/api/me` routes;
  `auth_ui_kwargs()` wires the UI in one line.
- **Signed-in user's name in the chat UI header.** `build_a2a_ui` gains
  a `user_info_url` parameter; when set, the UI fetches it on boot and
  renders the user's name natively in the header, just left of the
  Sign-out link. `fast_a2a_app.auth` serves it at `/api/me`.

### Added (examples)

- **Configurable agent parameters via `/set` (image-creator example)** —
  a generalisable pattern for runtime-switchable agent knobs without
  redeploying. `agent.CONFIG_PARAMETERS` declares a single schema (per
  parameter: `description`, `default`, enum-like `values` map);
  `main.py` exposes it verbatim at `GET /config`. A two-step pill
  wizard drives changes (`/set` → parameter pills, `/set <param>` →
  value pills, `/set <param> <value>` → confirmation; a `cancel` pill
  is always offered). State is conversation-scoped and re-derived each
  turn by walking `context.related_tasks` for past `/set` commands —
  no server-side store. Slash-command parsing is case-insensitive;
  pills and docs use lowercase by convention. Documented in a new
  [how-to section](docs/how-to.md#configurable-parameters-via-set) and
  in [SKILL.md](SKILL.md#configurable-parameters-via-set).

### Changed

- **`image-creator` example: `/models` replaced by `/set model …`.**
  The single-purpose `/models` slash command (catalog list + switcher)
  is gone. The new `/set` wizard covers the same ground plus
  conversation-scoped `size` and `style` parameters. The previous
  `IMAGE_SIZE` env var is removed — output dimensions are now picked
  per-turn via `/set size`. `STYLE` is prepended to the prompt for
  every generated image when non-default.
- **`image-creator` example: orchestrator LLM now sees the active
  settings.** Every user message gets an `Active settings:` preamble
  listing the resolved `model` / `size` / `style`, and the system
  prompt instructs the LLM to acknowledge non-default values in its
  reply without restating them as tool arguments. Without this the
  values reached `_generate_pixels` correctly but the agent's text
  replies were oblivious to the user's choices.
- **`SKILL.md` rewritten around `agent.py`** — `AgentCard` reference, the two
  callable shapes (`invoke` / `stream_invoke`), and a pydantic-ai
  `Agent[AgentDeps]` + `@agent.tool` pattern are now front-and-center.
  `main.py` boilerplate, `build_a2a_app` knobs, and the multi-turn/HITL
  section compressed to essentials. pydantic-ai called out as the
  recommended framework.
- **`report_progress(message)` — `task_id` no longer threaded through deps.**
  The executor binds the active task identity to a request-scoped
  ContextVar on every `execute()`, so `report_progress` resolves the
  current task by itself. The previous `report_progress(task_id, message)`
  call sites are gone, and the `task_id` field on the example `AgentDeps`
  dataclasses was removed along with them. Update any out-of-tree agent
  that still passes a `task_id`: drop the first positional argument.

## 0.6.0 — 2026-05-11

### Fixed

- **Fullscreen suggestion pills now disabled while a task is running** —
  pills in the fullscreen image viewer were still clickable during an
  active turn, letting users fire overlapping requests. Pills are now
  disabled when `busy` or `fullscreenBusy` is true, and `setBusy()`
  toggles all existing pill buttons in sync with global busy state.
- **Sandbox `pip install` on Python 3.12** — the `_ensure()` helper in
  the sandbox preamble now passes `--break-system-packages` to pip,
  fixing silent install failures for `statsmodels`, `scikit-learn`,
  `seaborn`, and `prophet` on PEP 668 environments (Python ≥ 3.12
  externally-managed base images).
- **`MAX_TOOL_CALLS` default raised to 15** (was 8). Complex analyses
  that chain `inspect_dataset` → multiple `run_analysis` →
  `query_table` → `plot_chart` → final response easily exceed 8
  requests. Override via the `MAX_TOOL_CALLS` env var.

### Added

- **`fast_a2a_app.server.task_stores/` is now a package** with one
  module per backend, replacing the single-file `task_store.py`:
  - `memory.py` — `MemoryTaskStore`, an in-process dict store that
    needs no external service. **The new default** when
    `task_store` is omitted from `build_a2a_app`, so a
    hello-world agent boots without Docker. Single-process only.
  - `redis.py` — `RedisTaskStore` (moved unchanged), now with a
    `RedisTaskStore.from_url(url)` classmethod for ergonomic
    construction.
  - `mongo.py` — `MongoTaskStore`, async MongoDB-backed using
    `motor` and TTL indexes. Build via
    `await MongoTaskStore.from_uri("mongodb://…")`.
  - `postgres.py` — `PostgresTaskStore`, async Postgres-backed using
    `asyncpg` and `expires_at` columns. Build via
    `await PostgresTaskStore.from_dsn("postgresql://…")`.
  - The `A2ATaskStore` Protocol lives in
    `fast_a2a_app.server.task_stores.__init__` and is re-exported
    at top level alongside all four store classes.
- Every task store now logs an `INFO` line on initialization so the
  console makes it obvious which backend is live. `MemoryTaskStore`
  additionally warns about its single-process limitation.

### Changed

- **`build_a2a_app` no longer accepts `redis_url` or `redis_client`.**
  Backends own their own connection setup; pass a fully-constructed
  `task_store=` instead. The default when omitted is
  `MemoryTaskStore()`.
- Examples updated to the new pattern: `echo-agent`, `echo-multipart`,
  and `joke-agent` rely on the memory default and need no Docker;
  `holiday-planner` and `image-creator` opt into Redis when `REDIS_URL`
  is set in the environment, otherwise fall back to memory.
- **`data-analysis-agent` rebuilt on Postgres + DBOS + Anthropic Opus
  4.7 via Azure AI Foundry:**
  - Reasoning LLM swapped from Azure OpenAI (gpt-4o via `AsyncOpenAI`)
    to Anthropic Claude Opus 4.7 (via `AsyncAnthropicFoundry` +
    `pydantic_ai.models.anthropic.AnthropicModel`). Matches the
    `ppt-agent` sibling.
  - The pydantic-ai agent is now wrapped in
    `pydantic_ai.durable_exec.dbos.DBOSAgent` for durable execution
    — every model request and tool call is a checkpointed DBOS step
    in Postgres; mid-run crashes resume from the last completed
    step on next boot.
  - Task store switched from conditional Redis to
    `PostgresTaskStore.from_dsn(POSTGRES_URL)`. Both DBOS and the
    A2A task store share a single Postgres instance — DBOS owns
    the `dbos` schema, the task store owns `a2a_*` tables.
  - `result_cache` moved from Redis to Postgres (same DB as task
    store and DBOS). Redis is no longer needed for this example.
  - New env vars: `POSTGRES_URL`, `AZURE_AI_ENDPOINT`,
    `AZURE_DEPLOYMENT_NAME` (default `claude-opus-4-7`). Old env vars
    `AZURE_AI_BASE_URL` and `AZURE_AI_DEPLOYMENT_NAME` removed.
  - Recommended companion tool:
    [`dbos-argus`](https://github.com/tmarkovski/dbos-argus) for
    a read-only browser view of in-flight workflows. Run via
    `uvx dbos-argus@latest --db-url $POSTGRES_URL`.
- New top-level docs section in [docs/how-to.md](docs/how-to.md):
  *"Durable agent execution with DBOS"* — covering DBOSAgent wiring,
  Postgres co-tenancy with `PostgresTaskStore`, DBOS workflow
  cancellation via `SetWorkflowID` + `on_task_cancel`, dbos-argus for
  local observability, and the replay-vs-side-effect trade-offs to
  expect.
- New library dependencies: `anthropic>=0.40`, `dbos>=2.0`.

### Removed

- `redis_url` and `redis_client` parameters on `build_a2a_app`.
  Migration: replace `redis_url=REDIS_URL` with
  `task_store=RedisTaskStore.from_url(REDIS_URL)`.

## 0.5.0 — 2026-05-11

### Added

- **Typed-artifact extension surface** — typed data parts (`{"_type":
  "TAG", ...}`) now route through a public registry so applications
  can add their own typed widgets without forking the framework.
  - **`fast_a2a_app.server.artifacts/` is now a package** containing
    one Python file per artifact:
    - `_core.py` — embedded primitives: `text_artifact`,
      `data_artifact`, `file_artifact`, `image_artifact` (no `_type`
      envelope).
    - `TABLE.py`, `PROMPT_SUGGESTIONS.py`, `MAP.py` — specialised
      artifacts, each declaring `tag` + `builder` constants.
    - `__init__.py` — autodiscover walks the directory at import,
      registers every `(tag, builder)` pair with `artifact_types`,
      and re-exports each builder by its function name.
  - **`fast_a2a_app.artifact_types`** — process-wide
    `ArtifactTypeRegistry` singleton. `register(tag, *, builder=…)` for
    imperative registration; `all()` for introspection. Renamed from
    the earlier internal `data_types` / `DataType` names.
  - **`fast_a2a_app/ui/renderers/<TAG>.js`** — UI-side renderer files,
    one per typed artifact. `build_a2a_ui` concatenates them into the
    served HTML at build time so `index.html` carries only the
    standard-artifact rendering (markdown / key-value / file /
    inline-image). A `<TAG>.py` without a matching `<TAG>.js` falls
    through to the generic key-value renderer.
  - Adding a new typed widget = drop `MYTAG.py` into
    `server/artifacts/` and (optionally) `MYTAG.js` into
    `ui/renderers/`. No edits to `__init__.py`, `index.html`, or any
    registry call required.
- **`table_artifact(rows, columns=…, caption=…)`** — real HTML
  `<table>` rendering: column headers, alternating row shading,
  right-aligned tabular-nums for numerics, em-dash for nulls,
  horizontal-scroll for wide schemas. Light/dark CSS lives in
  `index.html`'s `<style>` block; the JS renderer is
  `ui/renderers/TABLE.js`.
- **`map_artifact(markers, *, center=…, zoom=…, caption=…)`** —
  Leaflet/OpenStreetMap renderer for geographic data. `markers` is
  `[{lat, lng, label?, popup?}, …]`; invalid coordinates are dropped
  silently so partial LLM output still produces a useful map.
  Leaflet is lazy-loaded from a CDN on first map render so chats that
  never emit a map pay zero Leaflet bytes. `ui/renderers/MAP.js`.
- **`build_a2a_ui(accepted_file_types=...)`** — narrows the chat's
  file picker via the same syntax as the HTML `<input accept>`
  attribute. Accepts a list (`[".csv", "text/csv"]`) or a pre-formed
  string (`"image/*"`). Defaults to images so unspecified callers
  see the same behaviour as before.
- **Non-image attachment tiles** — the chat UI's preview strip and
  user-bubble thumbnails now render a generic file tile (emoji icon
  + filename) for any attachment whose `mediaType` isn't `image/*`,
  replacing the broken-image icon that browsers showed before.
- **`examples/data-analysis-agent/`** — new full example. Uploads CSV
  / Excel / TSV files, runs LLM-written pandas/matplotlib code in an
  isolated Jupyter sandbox (agent-infra/sandbox), surfaces results
  as text + tables + charts + downloadable exports. Multi-file
  conversations, per-context kernel persistence, Redis-backed result
  caching keyed on `(file_hashes, user_prompt)`, dynamic
  history-grounded follow-up suggestions.
- **`AsyncIterable[str | Artifact]` streaming agents now standard** —
  both `holiday-planner` and `image-creator` emit rich artifacts
  (maps, prompt suggestions) from their tools via
  `RunContext[AgentDeps]`. `data-analysis-agent` follows the same
  pattern.
- **`MAP` in `holiday-planner`** — `recommend_destinations` now asks
  the model for `lat` + `lng` per destination and emits a `MAP`
  artifact with one pin per recommendation so the user can see the
  geography at a glance.
- **Artifact-aware suggestion generator in `holiday-planner`** —
  `generate_suggestions(reply, generated)` now reads the typed
  artifacts the tools emitted (`MAP` with N pins → "Pick Rome" /
  "Pick Athens" pills, etc.) so the user can advance without typing.
- **How-to guides expanded** — new sections on `RequestContext`,
  file attachments (incl. `accepted_file_types`), UI rendering
  conventions, and adding a new typed widget.

### Changed

- **Framework-level scrubbing of non-finite floats** — `data_artifact`
  (and therefore every typed artifact built on top of it) replaces
  `NaN` / `±Inf` with `null` before they enter the protobuf `Struct`.
  Fixes a class of `MessageToJson` serialisation errors that hit
  anyone surfacing pandas data with missing cells. Catches Python
  `float`, every `numpy.floating` subtype, and other duck-typed NaN
  values via the IEEE `v != v` identity.
- **UI dispatch unified** — `renderDataPartEl` is now a single registry
  lookup (`window.A2A_RENDERERS[value._type]`) with a generic
  key-value fallback. Hard-coded `if (value._type === 'PROMPT_SUGGESTIONS')`
  branches removed.
- **`/hello` returns text only** in every agent — the starter
  suggestion pills it used to pin to the welcome turn were offering
  dead clicks before the user had uploaded a dataset or attached an
  image. Starters are still shown where they earn their keep (empty
  composer, dataset uploaded without a question).
- **`holiday-planner` layout matches `image-creator`** —
  `_invoke` / `_stream_invoke` moved out of `main.py` into
  `agent.py` as public `invoke` / `stream_invoke`; the
  `_generate_suggestions` helper became `generate_suggestions` in
  `agent.py` too.
- **`data-analysis-agent` result cache keys** include a version
  prefix (`dataagent:cache:v4:`) so wire-format changes abandon
  stale entries via TTL rather than poisoning new turns.

### Removed

- `ArtifactType.js_renderer` field and `ArtifactTypeRegistry.js_snippet()`
  method — the Python registry no longer tracks JS renderers. UI
  renderers live in `ui/renderers/<TAG>.js` and are discovered by
  `build_a2a_ui` directly.

---

## 0.4.0 — 2026-05-06

### Added

- **Progressive Disclosure prompt management** — `build_a2a_app` now exposes
  two new keyword parameters that let developers tune the built-in prompt
  without writing any custom code:

  - `system_prompt: str | None` — prepended to every prompt; use it for
    persona, constraints, or output-format instructions.
  - `history_max_lines: int = 12` — controls how many prior conversation
    lines are injected (the default is unchanged). Set to `0` for a
    stateless agent, or raise the value for longer memory.

- **`get_user_input(context)`** — new public helper that returns the current
  user message text from a `RequestContext`. Exported from the top-level
  package alongside `build_conversation_prefix`. Use both helpers to compose
  a custom `prompt_builder` without knowing the internal SDK method name.

- **`build_conversation_prefix` gains `max_lines` parameter** — the history
  window is now configurable at the call site when writing a custom
  `prompt_builder`. The default (`12`) is unchanged, so existing code is
  unaffected.

### Changed

- `build_a2a_app`: `prompt_builder` default changed from a module-level
  function reference to `None`; the default builder is now constructed lazily
  from `system_prompt` and `history_max_lines`. Behaviour is identical when
  neither parameter is set.
- `build_a2a_app` docstring rewritten to document all four prompt-management
  levels (zero-config, keyword params, helper composition, full custom builder)
  with runnable examples.

---

## 0.3.0 — 2026-05-05

### Added

- **Multi-part responses** — `build_invoke` now accepts `async (str) -> Artifact`
  in addition to `async (str) -> str`. Return an `Artifact` with any combination
  of text, data, and file parts; the executor detects the return type at runtime
  and routes accordingly — no separate wrapper or executor needed.
- **`examples/echo-multipart/`** — new zero-dependency example demonstrating
  multi-part A2A responses: text echo, JSON metadata (data part), and a
  downloadable file (file part). Agent uses only `json.dumps` — no protobuf
  struct building required.
- **UI: adaptive stream toggle** — the stream toggle is now hidden when the agent
  card reports `capabilities.streaming = false`, so non-streaming agents present a
  clean input bar with no inapplicable control.
- **UI: data part widget** — parts whose `media_type` is `application/json` are
  rendered as a labeled key-value table with color-coded value types (strings,
  numbers, booleans). Raw JSON brackets are never shown to the user.
- **UI: file part widget** — raw binary parts are rendered as a download card
  showing a type icon, filename, and media type. Clicking "Download" creates a
  temporary Blob URL and triggers a browser download.

### Changed

- **`build_invoke` signature broadened** — parameter type is now
  `Callable[[str], Awaitable[str | Artifact]]`; existing `str`-returning agents
  are unaffected.
- **`build_a2a_app` `invoke` parameter** — type widened to
  `Callable[[str, RequestContext], Awaitable[str | Artifact]]` to match.

---

## 0.2.0 — 2026-05-05

### Changed

- **A2A protocol upgraded to v1.0** — migrated from a2a-sdk pydantic API to
  protobuf-based a2a-sdk 1.0.x. All wire types (Task, Message, Part, Artifact,
  TaskState, Role) are now protobuf messages; Redis serialisation uses
  `MessageToJson` / `Parse` from `google.protobuf.json_format`.
- **`AgentCard` construction** — `url=` removed from `AgentCard`; replaced by
  `supported_interfaces=[AgentInterface(url=..., protocol_binding="JSONRPC")]`.
- **`TaskState` enum values** now use SCREAMING_SNAKE_CASE
  (`TASK_STATE_WORKING`, `TASK_STATE_COMPLETED`, etc.).
- **`Part` construction** simplified to `Part(text=text)` (protobuf oneof field).
- **`a2a.helpers`** — history/artifact/message construction now uses
  `new_task_from_user_message`, `new_text_artifact`, `new_text_message`.
- `DefaultRequestHandler` now requires `agent_card=` argument.
- `ContextAwareRequestContextBuilder.build()` updated to new SDK signature;
  uses `request_context.attach_related_task()` to inject history.
- **UI speaks A2A v1.0** — all JSON-RPC method names (`SendStreamingMessage`,
  `SendMessage`, `CancelTask`, `SubscribeToTask`, `GetTask`), role values
  (`ROLE_USER`, `ROLE_AGENT`), and state strings (`TASK_STATE_*`) updated.
  Requests now send `A2A-Version: 1.0` header required by the SDK.
- `max_tokens` → `max_completion_tokens` in all OpenAI API calls (required by
  newer model versions).
- `openai_client=` moved from `OpenAIModel(...)` to
  `OpenAIProvider(openai_client=...)` in pydantic-ai ≥ 0.2.

### Added

- `_sdk_compat.py` — startup monkey-patch fixing protobuf C-extension
  incompatibility in a2a-sdk 1.0.2 (`field.label` → `field.is_repeated`).
  Applied automatically on import; safe no-op on future SDK versions.
- **`SendMessage` support** — non-streaming path handled alongside streaming.
- **UI stream toggle** — checkbox in the input bar switches between streaming
  (`SendStreamingMessage`) and non-streaming (`SendMessage`) mode; preference
  persisted in `localStorage`.
- `examples/joke-agent/` and `examples/echo-agent/` added alongside the
  existing holiday planner.

### Fixed

- `load_dotenv()` moved before agent import in `joke-agent/main.py` so env vars
  are populated before module-level client construction.
- Azure credential provider wrapped in `async def` to satisfy newer OpenAI SDK
  which `await`s the `api_key` callable.
- Empty `chunk.choices` guard added to streaming loops (final usage chunk has
  no choices).
- Streaming token spacing: `collectTexts` now concatenates parts within one
  artifact before returning, preserving inter-token whitespace and preventing
  `join('\n\n')` from inserting paragraph breaks between individual tokens.

### Removed

- `ensure_context_marker` — no longer needed; `contextId` is a first-class
  field on the A2A `Message` and the SDK populates `context.context_id`
  directly. The `[cid:…]` text embedding is gone from both client and server.
- `enable_v0_3_compat=True` from `create_jsonrpc_routes` — no longer needed
  once the UI speaks v1.0.

---

## 0.1.0 — 2026-05-05

Initial release.

### Added

- `fast_a2a_app.server` — A2A protocol adapter extracted and cleaned from ppt-agent
  - `build_a2a_app()` factory assembling a Starlette ASGI app
  - `build_invoke()` / `build_stream_invoke()` wrappers for any async callable
  - `report_progress()` for live tool status updates via ContextVar
  - `RedisTaskStore` with context-id indexing and cross-instance cancel signals
  - `ConfigurableAgentExecutor` with `on_task_start` / `on_task_cancel` hooks
    (`on_task_cancel` receives `(context_id, task_id)`)
  - `ContextAwareRequestContextBuilder` for multi-turn history injection
  - `debug` parameter for controlling error verbosity
  - `redis_url` parameter replacing hard-coded config import
- `fast_a2a_app.ui` — Self-contained browser chat UI (no build step, no npm)
  - Streaming SSE with real-time progress indicator
  - localStorage persistence (context ID, transcript, active task)
  - Page-reload recovery via `SubscribeToTask` and `GetTask` fallback
  - Markdown rendering with DOMPurify sanitisation
  - Collapsible agent card panel
- `examples/holiday-planner/` — Full example application
  - Holiday planning agent with 4 tools: destinations, itinerary, budget, essentials
  - FastAPI app wiring agent + fast_a2a_app server + fast_a2a_app UI
