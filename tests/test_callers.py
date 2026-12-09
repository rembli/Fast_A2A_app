"""Caller kinds (0.15.0): ``A2A_CALLERS`` policy, ``Caller`` classification, the gate's
enforcement, and how the caller reaches agent code (``get_caller`` / ``current_caller``)."""

import asyncio
import json
import time

import pytest
from a2a.types import AgentCapabilities, AgentCard
from authlib.jose import JsonWebKey, jwt
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from fast_a2a_app import build_a2a_app, build_invoke, current_caller, get_caller
from fast_a2a_app._bearer import BearerValidator
from fast_a2a_app.auth import CALLER_KINDS, Caller, OIDCSettings, RequireAuthMiddleware, install_auth, parse_callers

ISSUER = "https://login.microsoftonline.com/tenant/v2.0"
AUD = "api://agent-app-id"
SP_OID = "sp-object-id"


@pytest.fixture(scope="module")
def keys():
    key = JsonWebKey.generate_key("RSA", 2048, {"kid": "k1"}, is_private=True)
    return key, {"keys": [key.as_dict(is_private=False)]}


def _token(key, **claims):
    now = int(time.time())
    payload = {"iss": ISSUER, "aud": AUD, "iat": now, "nbf": now, "exp": now + 3600, "tid": "tenant", **claims}
    return jwt.encode({"alg": "RS256", "kid": "k1"}, payload, key).decode("ascii")


def _app_token(key, **extra):
    # Client credentials: sub == oid (the service principal), roles, no scp, no profile.
    return _token(key, sub=SP_OID, oid=SP_OID, azp="caller-app-id", roles=["A2A.Call"], **extra)


def _user_token(key, **extra):
    # Delegated (authorization-code or on-behalf-of): scp + a profile; azp = the client that got it.
    return _token(key, sub="pairwise-sub", oid="user-oid", name="Dani Doe", preferred_username="dani@x", scp="access_as_user",
                  azp="switch-bridge-app-id", **extra)


def _id_token(key):
    # The chat UI's ID token: no scp, no roles, a profile.
    return _token(key, sub="pairwise-sub", oid="user-oid", name="Dani Doe", preferred_username="dani@x", azp=AUD)


# --- policy -------------------------------------------------------------------------

def test_parse_callers_and_defaults():
    assert parse_callers(None) == frozenset({"app", "user"})
    assert parse_callers("anonymous") == frozenset({"anonymous"})
    assert parse_callers(" App , user,") == frozenset({"app", "user"})
    assert parse_callers(None, flow="user") == frozenset({"user"})
    assert parse_callers(None, flow="app", optional=True) == frozenset({"app", "anonymous"})
    assert parse_callers("user", flow="app", optional=True) == frozenset({"user"})  # explicit wins
    with pytest.raises(ValueError, match="unknown caller kind"):
        parse_callers("robots")
    with pytest.raises(ValueError):
        OIDCSettings(client_id=AUD, tenant_id="t", callers={"nope"})
    assert OIDCSettings(client_id=AUD, tenant_id="t").callers == frozenset({"app", "user"})
    assert OIDCSettings(client_id=AUD, tenant_id="t", bearer_optional=True).accepts_anonymous
    assert set(CALLER_KINDS) == {"anonymous", "app", "user"}


def test_from_env_reads_a2a_callers(monkeypatch):
    monkeypatch.setenv("ENTRA_CLIENT_ID", AUD)
    monkeypatch.setenv("ENTRA_TENANT_ID", "tenant")
    monkeypatch.setenv("A2A_CALLERS", "anonymous,app")
    monkeypatch.delenv("A2A_BEARER_FLOW", raising=False)
    monkeypatch.delenv("A2A_BEARER_OPTIONAL", raising=False)
    s = OIDCSettings.from_env()
    assert s.callers == frozenset({"anonymous", "app"}) and s.app_scope == f"{AUD}/.default"
    monkeypatch.delenv("A2A_CALLERS")
    monkeypatch.setenv("A2A_BEARER_FLOW", "user")
    monkeypatch.setenv("A2A_BEARER_OPTIONAL", "true")
    s = OIDCSettings.from_env()
    assert s.callers == frozenset({"user", "anonymous"}) and s.user_scope == f"{AUD}/access_as_user"


# --- classification --------------------------------------------------------------------

def test_caller_from_claims_app_user_and_id_token(keys):
    key, _ = keys
    app = Caller.from_claims(jwt.decode(_app_token(key), key), "tok")
    assert app.is_app and app.app_id == "caller-app-id" and app.roles == ("A2A.Call",) and app.token == "tok"
    assert app.user_id is None and app.display == "caller-app-id" and app.as_user_dict() == {"sub": SP_OID, "name": "caller-app-id", "email": None}
    idtyp = Caller.from_claims({"idtyp": "app", "sub": "x", "oid": "y", "name": "svc"})
    assert idtyp.is_app

    user = Caller.from_claims(jwt.decode(_user_token(key), key))
    assert user.is_user and user.user_id == "user-oid" and user.user_name == "Dani Doe" and user.user_email == "dani@x"
    assert user.scopes == ("access_as_user",) and user.app_id == "switch-bridge-app-id" and user.tenant_id == "tenant"
    assert user.display == "Dani Doe (via switch-bridge-app-id)"
    assert user.as_user_dict() == {"sub": "user-oid", "name": "Dani Doe", "email": "dani@x"}

    me = Caller.from_claims(jwt.decode(_id_token(key), key))
    assert me.is_user and me.app_id == AUD
    assert Caller.anonymous().is_anonymous and Caller.anonymous().display == "anonymous" and Caller.anonymous().as_user_dict() is None


# --- gate -----------------------------------------------------------------------------

def _run_gate(mw, path, headers=None):
    scope = {"type": "http", "path": path, "headers": [(k.encode(), v.encode()) for k, v in (headers or {}).items()]}
    out = {}

    async def receive():
        return {"type": "http.request"}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["code"] = msg["status"]
        elif msg["type"] == "http.response.body" and msg.get("body"):
            out["body"] = msg["body"]

    asyncio.run(mw(scope, receive, send))
    return out.get("code"), scope.get("state", {}), out.get("body")


def _mw(jwks, **settings):
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    s = OIDCSettings(client_id=AUD, tenant_id="tenant", **settings)
    return RequireAuthMiddleware(inner, s, bearer=BearerValidator(None, AUD, issuer=ISSUER, jwks=jwks)), seen


def test_gate_enforces_the_caller_policy(keys):
    key, jwks = keys
    # app only: app token in, user token 403, no token 401.
    mw, _ = _mw(jwks, callers={"app"})
    code, state, _ = _run_gate(mw, "/a2a", {"authorization": f"Bearer {_app_token(key)}"})
    assert code == 200 and state["caller"].is_app and state["user"]["name"] == "caller-app-id"
    code, _, body = _run_gate(mw, "/a2a", {"authorization": f"Bearer {_user_token(key)}"})
    assert code == 403 and json.loads(body) == {"error": "caller_not_allowed", "detail": "a user token is not accepted here", "accepted": ["app"]}
    assert _run_gate(mw, "/a2a")[0] == 401
    # user only: the reverse.
    mw, _ = _mw(jwks, callers={"user"})
    assert _run_gate(mw, "/a2a", {"authorization": f"Bearer {_app_token(key)}"})[0] == 403
    code, state, _ = _run_gate(mw, "/a2a", {"authorization": f"Bearer {_user_token(key)}"})
    assert code == 200 and state["caller"].user_name == "Dani Doe"
    # anonymous + user: no token → anonymous caller on API paths; an app token is still 403.
    mw, _ = _mw(jwks, callers={"anonymous", "user"})
    code, state, _ = _run_gate(mw, "/a2a")
    assert code == 200 and state["caller"].is_anonymous and state["user"] is None
    assert _run_gate(mw, "/a2a", {"authorization": f"Bearer {_app_token(key)}"})[0] == 403
    assert _run_gate(mw, "/secret")[0] == 401  # anonymous only covers the API prefixes


def test_gate_pins_the_audience_even_when_anonymous_is_allowed(keys):
    key, jwks = keys
    mw, _ = _mw(jwks, callers={"anonymous", "app", "user"})
    code, state, _ = _run_gate(mw, "/a2a", {"authorization": f"Bearer {_user_token(key, aud='api://other')}"})
    assert code == 200 and state["caller"].is_anonymous  # foreign token = no identity, not a profile


# --- reaching agent code ------------------------------------------------------------------

def _rpc(client, headers):
    body = {"jsonrpc": "2.0", "id": "1", "method": "SendMessage", "params": {"message": {
        "messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "hi"}]}}}
    r = client.post("/a2a/", json=body, headers={"A2A-Version": "1.0", **headers})
    assert r.status_code == 200 and "error" not in r.json(), r.text
    return r.json()


def test_caller_reaches_invoke_tools_and_routes(keys, monkeypatch):
    key, jwks = keys
    seen = {}

    def tool():
        return current_caller()  # a helper deep inside the request: no plumbing

    async def invoke(prompt, context):
        seen["get_caller"] = get_caller(context)
        seen["tool"] = tool()
        return f"hello {get_caller(context).display}"

    # install_auth builds its validator from the discovery URL; validate against the
    # in-memory JWKS instead (the name is resolved at call time, so patching works).
    monkeypatch.setattr("fast_a2a_app._bearer.BearerValidator",
                        lambda discovery_url, audience, **kw: BearerValidator(None, audience, issuer=ISSUER, jwks=jwks))
    app = FastAPI()
    settings = OIDCSettings(client_id=AUD, tenant_id="tenant", callers={"anonymous", "app", "user"})
    install_auth(app, settings=settings)

    @app.get("/api/whoami")
    async def whoami(request: Request):
        return {"display": request.state.caller.display, "user": request.state.user}

    card = AgentCard(name="Echo", version="1", capabilities=AgentCapabilities(streaming=False))
    app.mount("/a2a", build_a2a_app(agent_card=card, invoke=build_invoke(invoke), auth_settings=settings))
    client = TestClient(app)

    _rpc(client, {"authorization": f"Bearer {_user_token(key)}"})
    who = seen["get_caller"]
    assert who.is_user and who.user_name == "Dani Doe" and who.app_id == "switch-bridge-app-id" and who.scopes == ("access_as_user",)
    assert seen["tool"] == who
    _rpc(client, {"authorization": f"Bearer {_app_token(key)}"})
    assert seen["get_caller"].is_app and seen["get_caller"].app_id == "caller-app-id" and seen["tool"].is_app
    _rpc(client, {})
    assert seen["get_caller"].is_anonymous and seen["tool"].is_anonymous
    assert current_caller().is_anonymous  # outside a request
    # Plain routes see the same object on request.state.
    r = client.get("/api/whoami", headers={"authorization": f"Bearer {_user_token(key)}"})
    assert r.json() == {"display": "Dani Doe (via switch-bridge-app-id)", "user": {"sub": "user-oid", "name": "Dani Doe", "email": "dani@x"}}
    assert client.get("/api/whoami").json() == {"display": "anonymous", "user": None}


def test_anonymous_everywhere_when_auth_is_off():
    seen = {}

    async def invoke(prompt, context):
        seen["caller"] = get_caller(context)
        return "ok"

    app = FastAPI()
    card = AgentCard(name="Echo", version="1", capabilities=AgentCapabilities(streaming=False))
    app.mount("/a2a", build_a2a_app(agent_card=card, invoke=build_invoke(invoke)))
    _rpc(TestClient(app), {})
    assert seen["caller"].is_anonymous
