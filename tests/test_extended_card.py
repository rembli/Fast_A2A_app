"""Authenticated extended agent card (0.16.0): ``GetExtendedAgentCard`` (v1) and
``agent/getAuthenticatedExtendedCard`` (v0.3) through ``build_a2a_app``, the
``extended_card_extra`` fields for platforms (AI Hub owner / ACL), and the gate's
opt-in acceptance of other-audience tenant tokens for this one call."""

import time

import pytest
from a2a.types import AgentCapabilities, AgentCard, AgentInterface
from fastapi import FastAPI
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey

from fast_a2a_app import build_a2a_app, build_invoke, get_caller
from fast_a2a_app._bearer import BearerValidator
from fast_a2a_app.auth import EXTENDED_CARD_METHODS, Caller, OIDCSettings, install_auth

ISSUER = "https://login.microsoftonline.com/tenant/v2.0"
AUD = "api://agent-app-id"
V1 = {"A2A-Version": "1.0"}


@pytest.fixture(scope="module")
def keys():
    key = RSAKey.generate_key(2048, {"kid": "k1"})
    return key, {"keys": [key.as_dict(private=False)]}


def _token(key, aud=AUD, iss=ISSUER, **claims):
    now = int(time.time())
    payload = {"iss": iss, "aud": aud, "iat": now, "nbf": now, "exp": now + 3600, "tid": "tenant", "oid": "user-oid",
               "sub": "pairwise", "name": "Dani Doe", "preferred_username": "dani@x", "scp": "access_as_user", **claims}
    return jwt.encode({"alg": "RS256", "kid": "k1"}, payload, key)


URL = "https://echo.example/a2a/"


def _card(name="Echo", description="public"):
    return AgentCard(name=name, description=description, version="1", capabilities=AgentCapabilities(streaming=False),
                     supported_interfaces=[AgentInterface(url=URL, protocol_binding="JSONRPC", protocol_version="1.0")])


async def _echo(prompt, context):
    return f"echo {prompt.strip().splitlines()[-1]} as {get_caller(context).display}"


def _call(client, method, headers=None):
    body = {"jsonrpc": "2.0", "id": "c1", "method": method, "params": {}}
    extra = V1 if method == "GetExtendedAgentCard" else {}
    return client.post("/a2a/", json=body, headers={**extra, **(headers or {})})


def _send(client, headers=None, text="hi"):
    body = {"jsonrpc": "2.0", "id": "s1", "method": "SendMessage", "params": {"message": {
        "messageId": "m1", "role": "ROLE_USER", "parts": [{"text": text}]}}}
    return client.post("/a2a/", json=body, headers={**V1, **(headers or {})})


def _open_app(**kwargs):
    app = FastAPI()
    app.mount("/a2a", build_a2a_app(agent_card=_card(), invoke=build_invoke(_echo), **kwargs))
    return TestClient(app)


def test_methods_are_the_v03_and_v1_names():
    assert EXTENDED_CARD_METHODS == {"agent/getAuthenticatedExtendedCard", "GetExtendedAgentCard"}


def test_off_by_default():
    client = _open_app()
    assert not client.get("/a2a/.well-known/agent-card.json").json()["capabilities"].get("extendedAgentCard")
    for method in EXTENDED_CARD_METHODS:
        r = _call(client, method).json()
        assert "error" in r and "result" not in r, (method, r)


@pytest.mark.parametrize("method", sorted(EXTENDED_CARD_METHODS))
def test_extra_fields_on_both_dialects(method):
    seen = []

    async def extra(caller: Caller) -> dict:
        seen.append(caller)
        return {"owner": "boss@x", "acl": {"groups_use": ["*"]}}

    client = _open_app(extended_card_extra=extra)
    assert client.get("/a2a/.well-known/agent-card.json").json()["capabilities"]["extendedAgentCard"] is True
    r = _call(client, method).json()
    assert r["id"] == "c1"
    res = r["result"]
    assert res["name"] == "Echo" and res["owner"] == "boss@x" and res["acl"] == {"groups_use": ["*"]}
    if method == "agent/getAuthenticatedExtendedCard":                       # v0.3 shape: the interface as `url`
        assert res["url"] == URL and res["supportsAuthenticatedExtendedCard"] is True
    else:
        assert {i["protocolVersion"] for i in res["supportedInterfaces"]} == {"1.0", "0.3"}
    assert seen and seen[0].is_anonymous
    # other calls are untouched
    assert _send(client).json()["result"]["task"]["artifacts"][0]["parts"][0]["text"].startswith("echo hi")


def test_distinct_card_modifier_and_sync_extra():
    extended = _card("Echo (full)", "for members")

    async def modifier(card, context):
        card.description = f"{card.description}, asked by {get_caller(context).display}"
        return card

    client = _open_app(extended_agent_card=extended, extended_card_modifier=modifier, extended_card_extra=lambda c: {"owner": "o"})
    res = _call(client, "GetExtendedAgentCard").json()["result"]
    assert res["name"] == "Echo (full)" and res["description"] == "for members, asked by anonymous" and res["owner"] == "o"
    assert res["capabilities"]["extendedAgentCard"] is True
    public = client.get("/a2a/.well-known/agent-card.json").json()
    assert public["name"] == "Echo" and "owner" not in public                 # the public card stays public


def _secured(keys, monkeypatch, *, any_audience: bool, callers=("app", "user")):
    key, jwks = keys
    # install_auth builds validators from the discovery URL; use the in-memory JWKS instead.
    monkeypatch.setattr("fast_a2a_app._bearer.BearerValidator",
                        lambda discovery_url, audience, **kw: BearerValidator(None, audience, issuer=ISSUER, jwks=jwks, **kw))
    app = FastAPI()
    settings = OIDCSettings(client_id=AUD, tenant_id="tenant", callers=frozenset(callers),
                            extended_card_any_audience=any_audience)
    install_auth(app, settings=settings)
    app.mount("/a2a", build_a2a_app(agent_card=_card(), invoke=build_invoke(_echo), auth_settings=settings,
                                    extended_card_extra=lambda caller: {"owner": "boss@x", "asked_by": caller.display}))
    return TestClient(app)


def _bearer(tok):
    return {"authorization": f"Bearer {tok}"}


def test_gate_pins_the_audience_unless_opted_in(keys, monkeypatch):
    key, _ = keys
    client = _secured(keys, monkeypatch, any_audience=False)
    foreign = _bearer(_token(key, aud="api://the-platform"))
    assert _call(client, "agent/getAuthenticatedExtendedCard").status_code == 401
    assert _call(client, "agent/getAuthenticatedExtendedCard", foreign).status_code == 401
    res = _call(client, "agent/getAuthenticatedExtendedCard", _bearer(_token(key))).json()["result"]
    assert res["owner"] == "boss@x" and res["asked_by"] == "Dani Doe"


def test_platform_tokens_of_any_audience_read_only_the_extended_card(keys, monkeypatch):
    key, _ = keys
    client = _secured(keys, monkeypatch, any_audience=True)
    foreign = _bearer(_token(key, aud="api://the-platform"))
    for method in EXTENDED_CARD_METHODS:
        res = _call(client, method, foreign).json()["result"]
        assert res["owner"] == "boss@x" and res["asked_by"] == "Dani Doe"
    assert _send(client, foreign).status_code == 401                          # everything else keeps the pinned audience
    assert _call(client, "GetExtendedAgentCard").status_code == 401           # no token
    for bad in (_token(key, aud="api://the-platform", iss="https://login.microsoftonline.com/other/v2.0"), "garbage"):
        assert _call(client, "GetExtendedAgentCard", _bearer(bad)).status_code == 401
    assert _send(client, _bearer(_token(key))).status_code == 200            # the agent's own audience as before


def test_peeked_body_is_replayed_to_the_agent(keys, monkeypatch):
    """A foreign token on a normal call with anonymous admitted: the gate read the body to check the method; the
    agent must still get the whole message."""
    key, _ = keys
    client = _secured(keys, monkeypatch, any_audience=True, callers=("anonymous", "app", "user"))
    r = _send(client, _bearer(_token(key, aud="api://the-platform")), text="the full message").json()
    assert r["result"]["task"]["artifacts"][0]["parts"][0]["text"] == "echo the full message as anonymous"


def test_settings_from_env(monkeypatch):
    monkeypatch.delenv("A2A_EXTENDED_CARD_ANY_AUDIENCE", raising=False)
    assert OIDCSettings.from_env().extended_card_any_audience is True           # on by default
    assert OIDCSettings().extended_card_any_audience is True
    monkeypatch.setenv("A2A_EXTENDED_CARD_ANY_AUDIENCE", "false")
    assert OIDCSettings.from_env().extended_card_any_audience is False
    monkeypatch.setenv("A2A_EXTENDED_CARD_ANY_AUDIENCE", "true")
    assert OIDCSettings.from_env().extended_card_any_audience is True
