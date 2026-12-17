"""Business agents (0.17.0): the Agent Library contract served by ``mount_business_agents``, one A2A
endpoint per business agent, access control from owner / admins / ACL groups, and the chat commands."""

import asyncio
import re
import time

import pytest
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from fastapi import FastAPI
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey

from fast_a2a_app import (BusinessAgents, ConfigError, MemoryConfigStore, SqliteTaskStore, build_a2a_app,
                          build_invoke, build_stream_invoke, current_business_agent, get_business_agent, get_caller,
                          mount_a2a, mount_business_agents)
from fast_a2a_app._bearer import BearerValidator
from fast_a2a_app.auth import OIDCSettings, install_auth
from fast_a2a_app.ui import build_a2a_ui

ISSUER = "https://login.microsoftonline.com/tenant/v2.0"
AUD = "api://agent-app-id"
V1 = {"A2A-Version": "1.0"}
BASE = "https://agent.example"

SCHEMA = {
    "type": "object",
    "properties": {
        "project": {"type": "string", "title": "Project", "minLength": 1},
        "level": {"type": "integer", "default": 2, "minimum": 1, "maximum": 5},
        "notify": {"type": "boolean", "default": False},
    },
    "required": ["project"],
    "additionalProperties": False,
}


@pytest.fixture(autouse=True)
def _no_installed_auth(monkeypatch):
    monkeypatch.setattr("fast_a2a_app.auth._INSTALLED_SETTINGS", None)


def _card(streaming=True):
    return AgentCard(
        name="Tasks", description="foundational", version="1",
        capabilities=AgentCapabilities(streaming=streaming),
        supported_interfaces=[AgentInterface(url=f"{BASE}/a2a/", protocol_binding="JSONRPC", protocol_version="1.0")],
        default_input_modes=["text"], default_output_modes=["text"],
        skills=[AgentSkill(id="chat", name="Chat", description="talk", tags=["default"]),
                AgentSkill(id="report", name="Report", description="excel", tags=["report"])],
    )


async def _run(prompt, context):
    agent = get_business_agent(context)
    assert current_business_agent() is agent
    where = f"{agent.id}:{agent.config['project']}:{agent.config['level']}" if agent else "foundational"
    return f"{where} as {get_caller(context).display}"


async def _check(value, caller):
    if value.get("project") == "forbidden":
        raise ConfigError("project 'forbidden' is not available")
    return {**value, "project": value["project"].strip()}


def _app(*, settings=None, store=None, auth=None, ui=False, order="before", streaming=False):
    app = FastAPI()
    if auth is not None:
        install_auth(app, settings=auth)
    kwargs = {"stream_invoke": build_stream_invoke(_stream)} if streaming else {"invoke": build_invoke(_run)}
    a2a = build_a2a_app(agent_card=_card(), task_store=store, auth_settings=auth, **kwargs)
    settings = settings or BusinessAgents(schema=SCHEMA, validate=_check, owner="boss@x",
                                          acl={"groups_manage": ["g-admins"], "groups_use": ["*"], "groups_see": ["*"]})
    if order == "before":
        service = mount_business_agents(app, a2a, settings, auth_settings=auth)
        mount_a2a(app, a2a)
    else:
        mount_a2a(app, a2a)
        service = mount_business_agents(app, a2a, settings, auth_settings=auth)
    if ui:
        app.mount("/", build_a2a_ui())
    return TestClient(app), service


async def _stream(prompt, context):
    yield await _run(prompt, context)


def _send(client, path, text="hi", headers=None):
    body = {"jsonrpc": "2.0", "id": "s1", "method": "SendMessage", "params": {"message": {
        "messageId": f"m-{time.time_ns()}", "role": "ROLE_USER", "parts": [{"text": text}]}}}
    return client.post(path, json=body, headers={**V1, **(headers or {})})


def _reply(r):
    assert r.status_code == 200, r.text
    return r.json()["result"]["task"]["artifacts"][0]["parts"][0]["text"]


def _create(client, id="team-a", project="Alpha", headers=None, **extra):
    return client.post(f"/{id}", json={"businessConfig": {"business_config_value": {"project": project}}, **extra},
                       headers=headers or {})


# ── the contract, open (no sign-in) ────────────────────────────────────────────
def test_schema_and_cards_are_served_everywhere():
    client, _ = _app(ui=True)
    for path in ("/.well-known/business-config-schema.json", "/a2a/.well-known/business-config-schema.json",
                 "/any-id/a2a/.well-known/business-config-schema.json"):
        assert client.get(path).json() == SCHEMA, path
    root = client.get("/.well-known/agent.json").json()
    assert root["url"] == BASE and root["name"] == "Tasks" and root["capabilities"]["extendedAgentCard"] is True
    assert client.get("/.well-known/agent-card.json").json() == root
    assert client.get("/.well-known/health").json() == {"status": "OK", "agent_url": BASE}
    assert client.get("/app.js").status_code == 200                      # the UI keeps its files
    assert client.get("/team-a/.well-known/agent.json").status_code == 404


@pytest.mark.parametrize("order", ["before", "after"])
def test_create_read_update_delete(order):
    client, _ = _app(order=order, ui=True)
    r = _create(client, agentCard={"name": "Team A", "skills": [{"id": "chat"}]})
    assert r.status_code == 201, r.text
    assert r.headers["location"] == f"{BASE}/team-a" and r.headers["etag"] == '"1"'
    res = r.json()
    assert res["agentCard"]["name"] == "Team A" and res["agentCard"]["url"] == f"{BASE}/team-a"
    assert [s["id"] for s in res["agentCard"]["skills"]] == ["chat"]
    assert res["agentCard"]["supportedInterfaces"][0]["url"] == f"{BASE}/team-a/a2a/"
    assert res["extendedAgentCard"] == {"owner": "boss@x", "acl": {"groups_manage": ["g-admins"],
                                                                    "groups_use": ["*"], "groups_see": ["*"]}}
    assert res["businessConfig"] == {"business_config_schema": SCHEMA, "business_config_value": {"project": "Alpha"}}

    assert client.get("/team-a").json() == res
    assert client.get("/team-a/business-config.json").json() == res["businessConfig"]
    assert client.get("/team-a/.well-known/agent.json").json() == res["agentCard"]
    assert client.get("/team-a/.well-known/health").json() == {"status": "OK", "agent_url": f"{BASE}/team-a"}

    # partial update: the card merges, the ACL merges per key, the config stays
    r = client.post("/team-a", json={"agentCard": {"description": "A's tasks"},
                                     "extendedAgentCard": {"acl": {"groups_use": ["g-team-a"]}}})
    assert r.status_code == 200 and r.headers["etag"] == '"2"'
    res = r.json()
    assert res["agentCard"]["name"] == "Team A" and res["agentCard"]["description"] == "A's tasks"
    assert res["extendedAgentCard"]["acl"]["groups_use"] == ["g-team-a"]
    assert res["extendedAgentCard"]["acl"]["groups_manage"] == ["g-admins"]
    assert res["businessConfig"]["business_config_value"] == {"project": "Alpha"}

    # stale If-Match: 409, nothing written
    r = client.post("/team-a", json={"agentCard": {"name": "X"}}, headers={"If-Match": '"1"'})
    assert r.status_code == 409
    assert client.get("/team-a").json()["agentCard"]["name"] == "Team A"
    assert client.post("/team-a", json={"agentCard": {"name": "B"}}, headers={"If-Match": '"2"'}).status_code == 200

    assert client.delete("/team-a").status_code == 204
    assert client.get("/team-a").status_code == 404
    assert client.delete("/team-a").status_code == 404


def test_validation_rejects_without_writing():
    client, _ = _app()
    assert client.post("/team-a", json={}).status_code == 400
    assert client.post("/team-a", json={"agentCard": {"name": "x"}}).status_code == 400          # create needs a config
    assert client.post("/team-a", json={"other": 1}).status_code == 400
    assert _create(client, project="").status_code == 400                                          # schema
    r = client.post("/team-a", json={"businessConfig": {"business_config_value": {"project": "P", "bogus": 1}}})
    assert r.status_code == 400
    r = _create(client, project="forbidden")                                                       # validate hook
    assert r.status_code == 400 and "forbidden" in r.json()["detail"]
    assert _create(client, agentCard={"skills": [{"id": "report"}]}).status_code == 400            # default deselected
    assert _create(client, agentCard={"skills": [{"id": "nope"}, {"id": "chat"}]}).status_code == 400
    assert _create(client, agentCard={"url": "https://elsewhere/x"}).status_code == 400
    assert _create(client, agentCard={"capabilities": {"pushNotifications": True}}).status_code == 400
    assert client.get("/team-a").status_code == 404
    r = _create(client, project="  Beta ")                                                         # validate normalizes
    assert r.json()["businessConfig"]["business_config_value"] == {"project": "Beta"}
    assert _create(client).status_code == 200                                                      # exists: an update


@pytest.mark.parametrize("bad", ["a2a", ".well-known", "api", "health", "-x", "a" * 129, "a.b", "a b"])
def test_ids_that_are_paths_of_the_agent_are_refused(bad):
    client, service = _app(ui=True)
    client.post(f"/{bad}", json={"businessConfig": {"business_config_value": {"project": "P"}}})
    assert asyncio.run(service.store.list()) == []                             # never a business agent
    assert service.is_reserved(bad) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$", bad)


@pytest.mark.parametrize("good", ["My-Agent", "my_agent", "3f2b6c1e-5c1a-4d0e-9a55-123456789abc", "a" * 128])
def test_id_shapes(good):
    client, _ = _app()
    assert _create(client, id=good).status_code == 201
    assert client.get(f"/{good}").status_code == 200


def test_ids_of_other_routes_are_reserved():
    from fastapi import APIRouter

    client, service = _app()
    client.app.add_api_route("/metrics", lambda: {"ok": True})
    ops = APIRouter(prefix="/ops")
    ops.add_api_route("/run", lambda: {"ran": True}, methods=["POST"])
    client.app.include_router(ops)                                    # FastAPI >= 0.168: an _IncludedRouter
    assert _create(client, id="metrics").status_code in (404, 405)
    assert client.get("/metrics").json() == {"ok": True}
    _create(client, id="ops")
    assert service.is_reserved("ops") and asyncio.run(service.store.list()) == []


# ── the business agent's A2A endpoint ──────────────────────────────────────────
@pytest.mark.parametrize("streaming", [False, True])
def test_business_agent_endpoint_runs_with_its_config(streaming):
    client, _ = _app(streaming=streaming)
    _create(client, agentCard={"name": "Team A"})
    assert _reply(_send(client, "/team-a/a2a/")) == "team-a:Alpha:2 as anonymous"
    assert _reply(_send(client, "/team-a/a2a")) == "team-a:Alpha:2 as anonymous"           # the bare path too
    assert _reply(_send(client, "/a2a")) == "foundational as anonymous"
    card = client.get("/team-a/a2a/.well-known/agent-card.json").json()
    assert card["name"] == "Team A" and card["supportedInterfaces"][0]["url"] == f"{BASE}/team-a/a2a/"
    # a change is served from the next request on
    client.post("/team-a", json={"businessConfig": {"business_config_value": {"project": "Beta", "level": 4}}})
    assert _reply(_send(client, "/team-a/a2a/")) == "team-a:Beta:4 as anonymous"
    assert _send(client, "/nobody/a2a/").status_code == 404


def test_extended_card_carries_owner_and_acl():
    client, _ = _app()
    _create(client, extendedAgentCard={"owner": "ann@x"})
    body = {"jsonrpc": "2.0", "id": 1, "method": "agent/getAuthenticatedExtendedCard"}
    res = client.post("/team-a/a2a", json=body).json()["result"]
    assert res["owner"] == "ann@x" and res["url"] == f"{BASE}/team-a" and res["acl"]["groups_use"] == ["*"]
    root = client.post("/a2a", json=body).json()["result"]
    assert root["owner"] == "boss@x" and root["url"] == BASE


def test_sqlite_store_survives_a_restart(tmp_path):
    path = str(tmp_path / "a2a.db")
    store = asyncio.run(SqliteTaskStore.from_path(path))
    client, service = _app(store=store)
    assert type(service.store).__name__ == "SqliteConfigStore"
    assert _create(client).status_code == 201
    asyncio.run(store.close())
    store = asyncio.run(SqliteTaskStore.from_path(path))                       # a restart on the same file
    client, _ = _app(store=store)
    assert client.get("/team-a").json()["businessConfig"]["business_config_value"] == {"project": "Alpha"}
    asyncio.run(store.close())


# ── commands ───────────────────────────────────────────────────────────────────
def test_chat_commands():
    client, _ = _app()
    out = _reply(_send(client, "/a2a/", "/create team-b project=Bravo level=3"))
    assert "Created business agent `team-b`" in out and f"{BASE}/team-b/a2a" in out
    assert "level: 3" in out and "notify: False" not in out
    out = _reply(_send(client, "/team-b/a2a/", "/config"))
    assert "project: Bravo" in out and "notify: false (default)" in out
    out = _reply(_send(client, "/team-b/a2a/", "/settings notify yes"))
    assert "notify: true" in out
    assert _reply(_send(client, "/team-b/a2a/", "/settings level")).count("level: 2 (default)") == 1
    assert "not a valid integer" in _reply(_send(client, "/team-b/a2a/", "/settings level many"))
    assert "Unknown setting" in _reply(_send(client, "/team-b/a2a/", "/settings colour red"))
    assert "foundational agent only" in _reply(_send(client, "/team-b/a2a/", "/delete team-b"))
    assert "team-b" in _reply(_send(client, "/a2a/", "/agents"))
    assert "forbidden" in _reply(_send(client, "/a2a/", "/create team-c project=forbidden"))
    assert _reply(_send(client, "/a2a/", "/delete team-b")) == "Deleted business agent `team-b`."
    assert _reply(_send(client, "/a2a/", "/help")) == "foundational as anonymous"            # not ours: the agent's
    assert client.get("/team-c").status_code == 404


def test_commands_can_be_turned_off():
    client, _ = _app(settings=BusinessAgents(schema=SCHEMA, commands=False))
    assert _reply(_send(client, "/a2a/", "/agents")) == "foundational as anonymous"


def test_memory_store_by_default():
    _, service = _app()
    assert isinstance(service.store, MemoryConfigStore)


# ── signed in: gate and ACL ────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def keys():
    key = RSAKey.generate_key(2048, {"kid": "k1"})
    return key, {"keys": [key.as_dict(private=False)]}


def _token(key, aud=AUD, **claims):
    now = int(time.time())
    payload = {"iss": ISSUER, "aud": aud, "iat": now, "nbf": now, "exp": now + 3600, "tid": "tenant",
               "oid": "user-oid", "sub": "pairwise", "name": "Dani", "preferred_username": "dani@x",
               "scp": "access_as_user", **claims}
    return {"authorization": "Bearer " + jwt.encode({"alg": "RS256", "kid": "k1"}, payload, key)}


def _app_token(key, aud=AUD, **claims):
    return _token(key, aud=aud, scp=None, oid="sp", sub="sp", name=None, preferred_username=None, idtyp="app",
                  azp="ai-hub", **claims)


@pytest.fixture
def secured(keys, monkeypatch):
    _, jwks = keys
    monkeypatch.setattr("fast_a2a_app._bearer.BearerValidator",
                        lambda discovery_url, audience, **kw: BearerValidator(None, audience, issuer=ISSUER, jwks=jwks, **kw))
    auth = OIDCSettings(client_id=AUD, tenant_id="tenant", callers=frozenset({"app", "user"}))
    settings = BusinessAgents(schema=SCHEMA, owner="boss@x", admin_roles=("Library.Admin",),
                              acl={"groups_manage": ["g-admins"], "groups_use": ["g-users"], "groups_see": ["*"]})
    client, _ = _app(settings=settings, auth=auth, ui=True)
    return client


def test_gate_paths(secured, keys):
    key, _ = keys
    client = secured
    assert client.get("/.well-known/business-config-schema.json").status_code == 200        # public
    assert client.get("/a2a/.well-known/business-config-schema.json").status_code == 200
    assert client.get("/.well-known/agent.json").status_code == 200
    assert client.get("/team-a").status_code == 401                                          # platform: token needed
    assert _create(client).status_code == 401
    assert _send(client, "/team-a/a2a/").status_code == 401                                  # api
    foreign = _token(key, aud="api://the-ai-hub")                                            # any audience on Library
    r = _create(client, headers=foreign)
    assert r.status_code == 201 and r.json()["extendedAgentCard"]["owner"] == "dani@x"       # creator becomes owner
    assert client.get("/team-a", headers=foreign).status_code == 200
    assert _send(client, "/team-a/a2a/", headers=foreign).status_code == 401                 # but not on A2A


def test_acl(secured, keys):
    key, _ = keys
    client = secured
    owner = _token(key)
    assert _create(client, headers=owner).status_code == 201
    other = _token(key, preferred_username="eve@x", oid="eve")
    member = _token(key, preferred_username="max@x", name="Max", oid="max", groups=["g-users"])
    admin = _token(key, preferred_username="ada@x", oid="ada", groups=["g-admins"])
    hub = _app_token(key, aud="api://the-ai-hub", roles=["Library.Admin"])

    assert client.get("/team-a", headers=other).status_code == 403                          # manage needed
    assert client.post("/team-a", json={"agentCard": {"name": "x"}}, headers=other).status_code == 403
    assert client.delete("/team-a", headers=member).status_code == 403
    assert client.get("/team-a", headers=admin).status_code == 200                          # groups_manage
    assert client.get("/team-a/business-config.json", headers=hub).status_code == 200        # admin role

    assert _send(client, "/team-a/a2a/", headers=other).status_code == 403                    # use needed
    assert _reply(_send(client, "/team-a/a2a/", headers=member)) == "team-a:Alpha:2 as Max"
    assert _reply(_send(client, "/team-a/a2a/", headers=owner)).startswith("team-a:Alpha:2")
    ext = {"jsonrpc": "2.0", "id": 1, "method": "agent/getAuthenticatedExtendedCard"}
    assert client.post("/team-a/a2a/", json=ext, headers=other).json()["result"]["owner"] == "dani@x"  # see: "*"

    # commands: same checks
    assert "may not manage" in _reply(_send(client, "/team-a/a2a/", "/settings level 3", headers=member))
    assert "level: 3" in _reply(_send(client, "/team-a/a2a/", "/settings level 3", headers=owner))
    assert "may not manage" in _reply(_send(client, "/a2a/", "/delete team-a", headers=member))
    assert "`team-a`" in _reply(_send(client, "/a2a/", "/agents", headers=other))             # groups_see: "*"
    assert client.delete("/team-a", headers=admin).status_code == 204


def test_chat_changes_need_a_user_not_an_app(secured, keys):
    """A chat bridge calls with its own app token for anyone in the room: that must not own business agents."""
    key, _ = keys
    bridge = _app_token(key)
    assert "signed-in user" in _reply(_send(secured, "/a2a/", "/create team-z project=Z", headers=bridge))
    assert "Created" in _reply(_send(secured, "/a2a/", "/create team-z project=Z", headers=_token(key)))
    assert "signed-in user" in _reply(_send(secured, "/a2a/", "/delete team-z", headers=bridge))
    assert "project: Z" in _reply(_send(secured, "/a2a/", "/config team-z", headers=bridge))    # reading is fine


def test_is_admin_hook_on_deleted_and_handle_command():
    deleted = []
    settings = BusinessAgents(schema=SCHEMA, commands=False, is_admin=lambda c: c.user_email == "root@x",
                              on_deleted=lambda id: deleted.append(id))
    client, service = _app(settings=settings)
    assert _reply(_send(client, "/a2a/", "/agents")) == "foundational as anonymous"          # commands off
    assert _create(client).status_code == 201
    assert client.delete("/team-a").status_code == 204 and deleted == ["team-a"]
    from fast_a2a_app import Caller

    reply = asyncio.run(service.handle_command("/create team-b project=B", Caller.anonymous()))
    assert "Created business agent `team-b`" in reply
    assert asyncio.run(service.handle_command("hello", Caller.anonymous())) is None
    from fast_a2a_app.business.access import is_admin

    assert is_admin(Caller(kind="user", user_email="root@x"), settings)
    assert not is_admin(Caller(kind="user", user_email="eve@x"), settings)
