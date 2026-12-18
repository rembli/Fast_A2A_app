"""OpenTelemetry tracing: the server span per A2A call (caller, method, JSON-RPC error), the task
span below it, trace context continued from ``traceparent``, and the helpers for agent code."""

import pytest
from a2a.types import AgentCapabilities, AgentCard, AgentInterface
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from fast_a2a_app import (
    Caller,
    build_a2a_app,
    build_invoke,
    build_stream_invoke,
    inject_trace_headers,
    mount_a2a,
    traced_tool,
)
from fast_a2a_app import tracing

V1 = {"A2A-Version": "1.0"}
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
TRACEPARENT = f"00-{TRACE_ID}-00f067aa0ba902b7-01"

_exporter = InMemorySpanExporter()
if isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider):
    _provider = TracerProvider()
    _provider.add_span_processor(SimpleSpanProcessor(_exporter))
    trace.set_tracer_provider(_provider)
else:  # another module installed one first
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(_exporter))


@pytest.fixture(autouse=True)
def spans():
    _exporter.clear()
    yield _exporter
    _exporter.clear()


seen_headers: list[dict] = []


async def _echo(prompt, context):
    seen_headers.append(inject_trace_headers())
    return "pong"


async def _stream(prompt):
    yield "po"
    yield "ng"


async def _boom(prompt):
    raise RuntimeError("tool exploded")


def _card(name="Echo Agent"):
    return AgentCard(name=name, description="d", version="1", capabilities=AgentCapabilities(streaming=True),
                     default_input_modes=["text"], default_output_modes=["text"],
                     supported_interfaces=[AgentInterface(url="http://x/a2a/", protocol_binding="JSONRPC",
                                                          protocol_version="1.0")])


def _client(caller: Caller | None = None, **build) -> TestClient:
    app = FastAPI()
    if caller is not None:
        @app.middleware("http")
        async def gate(request, call_next):  # stands in for install_auth's bearer gate
            request.scope.setdefault("state", {})["caller"] = caller
            return await call_next(request)
    mount_a2a(app, build_a2a_app(agent_card=_card(), **(build or {"invoke": build_invoke(_echo)})))
    return TestClient(app)


def _send(method="SendMessage", text="ping"):
    return {"jsonrpc": "2.0", "id": "r1", "method": method, "params": {"message": {
        "messageId": "m1", "role": "ROLE_USER", "parts": [{"text": text}]}}}


def _by_name(exporter, name):
    found = [s for s in exporter.get_finished_spans() if s.name == name]
    assert found, [s.name for s in exporter.get_finished_spans()]
    return found[0]


def _descends_from(exporter, span, ancestor) -> bool:
    by_id = {s.context.span_id: s for s in exporter.get_finished_spans()}
    while span.parent is not None:
        if span.parent.span_id == ancestor.context.span_id:
            return True
        span = by_id.get(span.parent.span_id)
        if span is None:
            return False
    return False


def test_send_message_continues_the_callers_trace(spans):
    seen_headers.clear()
    r = _client().post("/a2a", json=_send(), headers={**V1, "traceparent": TRACEPARENT, "user-agent": "vi/1"})
    assert r.status_code == 200

    server = _by_name(spans, "a2a SendMessage")
    assert server.kind == trace.SpanKind.SERVER
    assert format(server.context.trace_id, "032x") == TRACE_ID
    assert server.attributes["rpc.system"] == "jsonrpc"
    assert server.attributes["rpc.method"] == "SendMessage"
    assert server.attributes["rpc.jsonrpc.request_id"] == "r1"
    assert server.attributes["http.response.status_code"] == 200
    assert server.attributes["user_agent.original"] == "vi/1"
    assert server.attributes["a2a.agent.name"] == "Echo Agent"
    assert server.status.status_code != StatusCode.ERROR

    task = _by_name(spans, "a2a.execute")
    assert _descends_from(spans, task, server)
    assert task.attributes["a2a.task.state"] == "completed"
    assert task.attributes["a2a.task_id"] == r.json()["result"]["task"]["id"]

    # what an outgoing call made by the agent carries: the same trace
    assert seen_headers and TRACE_ID in seen_headers[0]["traceparent"]


def test_unknown_method_is_an_error_span_naming_the_caller(spans):
    caller = Caller(kind="app", app_id="client-123", app_name="vi", tenant_id="t1")
    r = _client(caller).post("/a2a", json=_send(method="tasks/bogus"), headers=V1)
    assert r.json()["error"]["code"] == -32601

    server = _by_name(spans, "a2a tasks/bogus")
    assert server.attributes["rpc.jsonrpc.error_code"] == -32601
    assert server.status.status_code == StatusCode.ERROR
    assert server.attributes["a2a.caller.kind"] == "app"
    assert server.attributes["a2a.caller.app_id"] == "client-123"
    assert server.attributes["a2a.caller.app_name"] == "vi"


def test_user_caller_records_the_oid_but_no_name_or_email(spans):
    caller = Caller(kind="user", app_id="spa", user_id="oid-1", user_name="Ada", user_email="ada@example.com")
    _client(caller).post("/a2a", json=_send(), headers=V1)
    attributes = _by_name(spans, "a2a SendMessage").attributes
    assert attributes["a2a.caller.user_id"] == "oid-1"
    assert "Ada" not in attributes.values() and "ada@example.com" not in attributes.values()


def test_streamed_answer_is_timed_to_its_end(spans):
    client = _client(stream_invoke=build_stream_invoke(_stream))
    with client.stream("POST", "/a2a", json=_send(method="SendStreamingMessage"), headers=V1) as r:
        body = "".join(r.iter_text())
    assert "po" in body
    server = _by_name(spans, "a2a SendStreamingMessage")
    task = _by_name(spans, "a2a.execute")
    assert _descends_from(spans, task, server)
    assert task.attributes["a2a.task.state"] == "completed"
    assert server.end_time >= task.end_time


def test_failed_agent_marks_the_task_span(spans):
    _client(invoke=build_invoke(_boom)).post("/a2a", json=_send(), headers=V1)
    task = _by_name(spans, "a2a.execute")
    assert task.attributes["a2a.task.state"] == "failed"
    assert task.status.status_code == StatusCode.ERROR
    assert any(e.name == "exception" for e in task.events)


def test_agent_card_get_is_traced_without_rpc_attributes(spans):
    assert _client().get("/a2a/.well-known/agent-card.json").status_code == 200
    span = _by_name(spans, "GET a2a")
    assert "rpc.method" not in span.attributes


@pytest.mark.asyncio
async def test_traced_tool_async_and_sync(spans):
    @traced_tool
    async def search(q):
        return q * 2

    @traced_tool(name="weather")
    def get_weather(city):
        raise ValueError(city)

    assert await search("a") == "aa"
    with pytest.raises(ValueError):
        get_weather("Vienna")

    ok = _by_name(spans, "execute_tool search")
    assert ok.attributes["gen_ai.tool.name"] == "search"
    failed = _by_name(spans, "execute_tool weather")
    assert failed.status.status_code == StatusCode.ERROR


def test_httpx_is_instrumented():
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    tracing.configure_tracing()
    assert HTTPXClientInstrumentor().is_instrumented_by_opentelemetry


@pytest.mark.parametrize("env, expected", [({}, "my-agent"), ({"OTEL_SERVICE_NAME": "obsy-agent"}, "obsy-agent")])
def test_otlp_provider_service_name(monkeypatch, env, expected):
    installed = []
    monkeypatch.setattr(trace, "set_tracer_provider", installed.append)
    monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)
    monkeypatch.delenv("OTEL_RESOURCE_ATTRIBUTES", raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://tempo.observability:4318")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert tracing._install_otlp_provider("My Agent!") == "http://tempo.observability:4318"
    provider = installed[0]
    try:
        assert provider.resource.attributes["service.name"] == expected
    finally:
        provider.shutdown()


def test_no_endpoint_no_exporter(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    assert tracing._install_otlp_provider("x") is None


def test_default_endpoint_only_in_kubernetes(monkeypatch):
    for k in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "KUBERNETES_SERVICE_HOST"):
        monkeypatch.delenv(k, raising=False)
    tracing._apply_default_endpoint()
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in __import__("os").environ

    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    tracing._apply_default_endpoint()
    assert __import__("os").environ["OTEL_EXPORTER_OTLP_ENDPOINT"] == tracing.DEFAULT_OTLP_ENDPOINT

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://own:4318")
    tracing._apply_default_endpoint()
    assert __import__("os").environ["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://own:4318"


def test_a2a_sdk_spans_are_kept_in_the_same_trace(spans):
    _client().post("/a2a", json=_send(), headers={**V1, "traceparent": TRACEPARENT})
    sdk = [s for s in spans.get_finished_spans() if s.instrumentation_scope.name == "a2a-python-sdk"]
    assert sdk and all(format(s.context.trace_id, "032x") == TRACE_ID for s in sdk)
