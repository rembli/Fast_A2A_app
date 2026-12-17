"""
main.py — Team Desk with business agents

  * ``SqliteTaskStore`` keeps tasks **and** business agents in one file (``data/a2a.db``): the
    config store runs on the task store's connection.
  * ``mount_business_agents`` serves the AI Hub Agent Library contract (schema, cards, ``/{id}``)
    and one A2A endpoint per business agent at ``/{id}/a2a``.
  * ``install_auth`` turns the Entra gate on when ``ENTRA_CLIENT_ID`` / ``ENTRA_TENANT_ID`` are set;
    without them everything is open (local dev).

Run with:
    uvicorn main:app --app-dir examples/business-agent --reload --port 8000
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI  # noqa: E402

from fast_a2a_app import (  # noqa: E402
    BusinessAgents,
    SqliteTaskStore,
    auth_ui_kwargs,
    build_a2a_app,
    build_a2a_ui,
    build_invoke,
    clean_up_stale_tasks,
    install_auth,
    mount_a2a,
    mount_business_agents,
)

from agent import CONFIG_SCHEMA, agent_card, check_config, invoke  # noqa: E402

DATA_DIR = Path(os.getenv("DATA_DIR", "data"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    store = await SqliteTaskStore.from_path(str(DATA_DIR / "a2a.db"))
    await clean_up_stale_tasks(store)

    a2a = build_a2a_app(agent_card=agent_card, invoke=build_invoke(invoke), task_store=store)
    mount_a2a(app, a2a)                                    # the foundational agent at /a2a
    mount_business_agents(app, a2a, BusinessAgents(        # business agents at /{id}, /{id}/a2a
        schema=CONFIG_SCHEMA,
        validate=check_config,
        owner=os.getenv("AGENT_OWNER", "owner@example.com"),
        acl={"groups_manage": [], "groups_use": ["*"], "groups_see": ["*"]},
        admin_roles=tuple(r for r in os.getenv("ADMIN_ROLES", "").split(",") if r),
    ))
    app.mount("/", build_a2a_ui(**auth_ui_kwargs(SETTINGS)))
    try:
        yield
    finally:
        await store.close()


app = FastAPI(title="Team Desk", version="0.1.0", lifespan=lifespan)
SETTINGS = install_auth(app)


@app.get("/health", tags=["ops"])
async def health() -> dict:
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
