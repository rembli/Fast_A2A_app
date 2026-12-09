"""Public agent-card gate behavior (0.10.0).

The A2A agent card is a discovery document the spec serves unauthenticated.
The auth gate admits an anonymous request for ``<base>/.well-known/agent-card.json``
by default (``public_agent_card=True``), regardless of mount base, while still
401ing other API paths. Setting ``public_agent_card=False`` restores the old
behavior where the card is gated like the rest of the API.
"""

import asyncio

import pytest
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fast_a2a_app.auth import OIDCSettings, RequireAuthMiddleware, install_auth


def _run_gate(mw, path, headers=None):
    scope = {"type": "http", "path": path,
             "headers": [(k.encode(), v.encode()) for k, v in (headers or {}).items()]}
    status = {}
    async def receive():
        return {"type": "http.request"}
    async def send(msg):
        if msg["type"] == "http.response.start":
            status["code"] = msg["status"]
    asyncio.run(mw(scope, receive, send))
    return status.get("code")


class _NoBearer:
    async def validate(self, token):
        return None


def _gate(settings):
    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    return RequireAuthMiddleware(inner, settings, bearer=_NoBearer())


_ENABLED = {"client_id": "c", "tenant_id": "t"}
_CARD_AT_A2A = "/a2a" + AGENT_CARD_WELL_KNOWN_PATH


def test_card_public_by_default():
    mw = _gate(OIDCSettings(**_ENABLED))
    assert _run_gate(mw, _CARD_AT_A2A) == 200          # under /a2a mount
    assert _run_gate(mw, AGENT_CARD_WELL_KNOWN_PATH) == 200  # at site root


def test_other_api_paths_still_gated():
    mw = _gate(OIDCSettings(**_ENABLED))
    assert _run_gate(mw, "/a2a") == 401
    assert _run_gate(mw, "/a2a/uploads") == 401


def test_card_gated_when_opted_out():
    mw = _gate(OIDCSettings(**_ENABLED, public_agent_card=False))
    assert _run_gate(mw, _CARD_AT_A2A) == 401


def _app_with_auth(settings):
    app = FastAPI()
    install_auth(app, settings=settings)

    @app.get("/a2a/tasks")
    async def tasks():
        return {"ok": True}

    return TestClient(app)


def test_auth_config_disabled_reports_open():
    client = _app_with_auth(OIDCSettings())
    assert client.get("/api/auth-config").json() == {"enabled": False}
    assert client.get("/a2a/tasks").status_code == 200  # no gate when disabled


def test_auth_config_enabled_exposes_spa_settings_only():
    client = _app_with_auth(OIDCSettings(client_id="cid", tenant_id="tid"))
    resp = client.get("/api/auth-config")
    assert resp.status_code == 200
    assert resp.json() == {
        "enabled": True,
        "clientId": "cid",
        "authority": "https://login.microsoftonline.com/tid/v2.0",
        "scopes": ["openid", "profile"],
    }


def test_enabled_gate_401s_protected_route_without_bearer():
    client = _app_with_auth(OIDCSettings(client_id="cid", tenant_id="tid"))
    resp = client.get("/a2a/tasks")
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"].startswith("Bearer ")


def test_half_configured_entra_refuses_to_start():
    with pytest.raises(ValueError, match="ENTRA_CLIENT_ID and ENTRA_TENANT_ID"):
        install_auth(FastAPI(), settings=OIDCSettings(client_id="cid"))
