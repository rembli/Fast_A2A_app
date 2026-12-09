# Secure Agent

Exercises the **full secure stack** fast_a2a_app ships — a persistent
`SqliteTaskStore` plus generic OpenID Connect sign-in (Microsoft Entra ID by
default) — around a minimal **pydantic-ai** assistant.

```
examples/secure-agent/
├── agent.py          # a minimal pydantic-ai assistant (Azure OpenAI model + one tool)
├── config.py         # resolves the SQLite file path (DATA_DIR, with local fallback)
└── main.py           # wires SqliteTaskStore + install_auth + build_a2a_ui
```

Dependencies are managed by the parent project's `pyproject.toml` — a single
`poetry install` at the repo root covers every example.

## What it demonstrates

**1. Persistent task store (`SqliteTaskStore`).** Task state, conversation
history, and the replayable progress log live in one on-disk file
(`DATA_DIR/tasks.db`) and survive a restart — no external database.

```python
# main.py (lifespan)
task_store = await SqliteTaskStore.from_path(TASK_DB_PATH)
await clean_up_stale_tasks(task_store)          # settle crash-left tasks on boot
app.mount("/a2a", build_a2a_app(
    agent_card=agent_card,
    invoke=build_invoke(invoke),
    stream_invoke=build_stream_invoke(stream_invoke),
    task_store=task_store,
))
```

Because the store is persistent, the startup `clean_up_stale_tasks` sweep can
finalize any task a previous process left mid-flight (crash / restart) — stop
the server mid-reply, restart it, and the stuck task settles instead of
hanging the UI forever.

**2. Microsoft Entra sign-in (`install_auth`).** One call adds a bearer-token
gate in front of the whole app. The chat UI signs users in with MSAL.js (SPA
flow, no client secret) and sends the ID token as the bearer.

```python
# main.py (module level)
SETTINGS = install_auth(app)                    # reads ENTRA_CLIENT_ID / ENTRA_TENANT_ID
```

**3. Sign-in wiring in the UI (`auth_ui_kwargs`).** Points the UI at
`/api/auth-config`, which tells the browser the client id and authority.

```python
app.mount("/", build_a2a_ui(**auth_ui_kwargs(SETTINGS)))
```

When no credentials are configured, `auth_ui_kwargs` returns `{}` and the app
runs completely open — ideal for local dev.

## Running

```bash
# One-time: install fast_a2a_app + every example's deps from the repo root
poetry install

# One-time: create your .env from the shared template
cp examples/.env.example examples/.env
# edit examples/.env — set AZURE_AI_BASE_URL and AZURE_AI_DEPLOYMENT_NAME

az login                                        # AzureCliCredential for the model

cd examples/secure-agent
poetry run uvicorn main:app --reload
```

Open `http://localhost:8000/` and chat. The SQLite file appears at
`examples/secure-agent/data/tasks.db` (the local fallback for `DATA_DIR`).
Restart the server and your conversation history is still there.

### Turning on sign-in

Auth stays **off** until you supply credentials. To see the login gate and the
name badge, add a provider to `examples/.env`:

Set these two (no client secret — the SPA never holds one):

```bash
ENTRA_CLIENT_ID=<application-client-id>
ENTRA_TENANT_ID=<directory-tenant-id>
```

With both present:

- every route except the UI shell, `/health`, `/ready`, and the agent card
  requires an `Authorization: Bearer` token; a browser without one is shown
  the sign-in prompt, and API calls get a bare `401` with a `WWW-Authenticate`
  challenge;
- the header shows the signed-in user's **name** after login;
- a backend caller that shares the login can send the same token as a bearer,
  with no browser involved;
- `A2A_CALLERS` (default `app,user`) says who may call: add `anonymous` to admit
  callers without a token, or narrow it to `app` (services with a managed
  identity) or `user` (signed-in or on-behalf-of users). The agent greets a
  signed-in user by name and tells a service which identity it saw, via
  `get_caller(context)`.

> **Redirect URI.** The app registration must list the origin root of this app
> (for example `https://<app-host>/`) as a **Single-page application** redirect
> URI. Do not add a client
> secret or a web redirect URI; a confidential-client registration fails with
> `AADSTS50011`. Running over plain `http://localhost` works only if the
> registration allows it.
