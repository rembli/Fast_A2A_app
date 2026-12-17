"""``mount_a2a`` (0.16.1): the A2A app answers at the mount path with and without the
trailing slash, whatever else is mounted (the chat UI at ``/``) and in which order."""

import pytest
from a2a.types import AgentCapabilities, AgentCard, AgentInterface
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fast_a2a_app import build_a2a_app, build_a2a_ui, build_invoke, mount_a2a

V1 = {"A2A-Version": "1.0"}


async def _echo(prompt, context):
    return "pong"


def _a2a_app():
    card = AgentCard(name="Echo", description="d", version="1", capabilities=AgentCapabilities(),
                     default_input_modes=["text"], default_output_modes=["text"],
                     supported_interfaces=[AgentInterface(url="http://x/a2a/", protocol_binding="JSONRPC", protocol_version="1.0")])
    return build_a2a_app(agent_card=card, invoke=build_invoke(_echo), extended_card_extra=lambda caller: {"owner": "o"})


def _send():
    return {"jsonrpc": "2.0", "id": "s1", "method": "SendMessage", "params": {"message": {
        "messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "ping"}]}}}


@pytest.mark.parametrize("ui", ["none", "after", "before"])
def test_bare_and_slashed_path_reach_the_a2a_app(ui):
    app = FastAPI()
    if ui == "before":
        app.mount("/", build_a2a_ui())
    mount_a2a(app, _a2a_app())
    if ui == "after":
        app.mount("/", build_a2a_ui())
    client = TestClient(app)
    for path in ("/a2a", "/a2a/"):
        r = client.post(path, json=_send(), headers=V1, follow_redirects=False)
        assert r.status_code == 200, (ui, path, r.status_code)
        assert r.json()["result"]["task"]["artifacts"][0]["parts"][0]["text"] == "pong"
        card = client.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "agent/getAuthenticatedExtendedCard"},
                           follow_redirects=False)
        assert card.status_code == 200 and card.json()["result"]["owner"] == "o", (ui, path)
    assert client.get("/a2a/.well-known/agent-card.json").json()["name"] == "Echo"
    if ui != "none":
        assert client.get("/").status_code == 200                              # the UI still serves the root


def test_plain_mount_still_misses_the_bare_path():
    """Why the helper exists: Starlette's Mount alone does not match `/a2a`; with the UI at `/` it is a 404."""
    app = FastAPI()
    app.mount("/a2a", _a2a_app())
    app.mount("/", build_a2a_ui())
    assert TestClient(app).post("/a2a", json=_send(), headers=V1, follow_redirects=False).status_code == 404


def test_custom_path_and_root_path():
    """Behind a proxy (`uvicorn --root-path /proxy`) the ASGI path carries the root path: /proxy/agents/echo."""
    app = FastAPI(root_path="/proxy")
    mount_a2a(app, _a2a_app(), path="agents/echo/")
    client = TestClient(app)
    for path in ("/proxy/agents/echo", "/proxy/agents/echo/"):
        r = client.post(path, json=_send(), headers=V1, follow_redirects=False)
        assert r.status_code == 200, (path, r.status_code, r.text[:200])


def test_root_path_is_refused():
    with pytest.raises(ValueError):
        mount_a2a(FastAPI(), _a2a_app(), path="/")
