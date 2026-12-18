"""OpenTelemetry tracing for every agent built on fast_a2a_app.

:func:`build_a2a_app` calls :func:`configure_tracing` once per process, so an agent gets traces
without code of its own:

* **A2A server span** per request to the A2A endpoint (``a2a SendMessage``, ``a2a GetTask``, …),
  continuing the caller's trace from the W3C ``traceparent`` header. It carries the JSON-RPC
  method, request id and error code, and who called (``a2a.caller.*`` from the bearer gate).
  It ends when the response ends, so a streamed answer is timed to its last event.
* **Task span** ``a2a.execute`` around the agent run, with task id, context id and final state.
* **Outgoing HTTP** through httpx (A2A clients, LLM SDKs, any REST call) gets a client span and
  carries ``traceparent``, so the agent that answers joins the same trace.
* **Tool calls**: pydantic-ai agents are instrumented (one span per model request and per tool
  call). Other frameworks wrap their tools with :func:`traced_tool`.

The spans the a2a-sdk and pydantic-ai emit themselves are kept; everything uses the one global
tracer provider, so it all reaches the same endpoint in the same trace.

Export follows the standard OpenTelemetry environment variables. Spans go over OTLP/HTTP to
``OTEL_EXPORTER_OTLP_ENDPOINT`` (or ``OTEL_EXPORTER_OTLP_TRACES_ENDPOINT``), as
``OTEL_SERVICE_NAME`` (default: the agent card's name as a slug). In Kubernetes without either
variable, the default is the cluster collector :data:`DEFAULT_OTLP_ENDPOINT`; elsewhere nothing is
exported. ``OTEL_TRACES_EXPORTER=none`` stops the export, ``OTEL_SDK_DISABLED=true`` turns
everything off. When the app installed its own tracer provider first (e.g. logfire), that provider
is kept and used.

Prompts, tool arguments and results are not recorded unless
``OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true``.
"""
from __future__ import annotations

import contextlib
import functools
import inspect
import json
import logging
import os
import re
import threading
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, TypeVar

from opentelemetry import propagate, trace
from opentelemetry.trace import NoOpTracerProvider, ProxyTracerProvider, SpanKind, Status, StatusCode

log = logging.getLogger(__name__)

_tracer = trace.get_tracer("fast_a2a_app")

_lock = threading.Lock()
_configured = False
_enabled = False

# Where spans go inside the AI Hub Kubernetes clusters when no OTLP endpoint is configured: the
# cluster's OpenTelemetry collector, which forwards traces to Tempo.
DEFAULT_OTLP_ENDPOINT = "http://otel-collector.observability:4318"

# JSON responses up to this size are read for a JSON-RPC error; larger ones are passed through.
_MAX_SNIFFED_RESPONSE = 256 * 1024

F = TypeVar("F", bound=Callable[..., Any])


# ── Setup ────────────────────────────────────────────────────────────────────


def _env_true(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _has_real_provider() -> bool:
    return not isinstance(trace.get_tracer_provider(), (ProxyTracerProvider, NoOpTracerProvider))


def _service_name_from_env() -> bool:
    if os.environ.get("OTEL_SERVICE_NAME"):
        return True
    return "service.name=" in os.environ.get("OTEL_RESOURCE_ATTRIBUTES", "")


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "a2a-agent"


def configure_tracing(service_name: str | None = None) -> bool:
    """Set up tracing for this process, once; later calls return the first result.

    Returns ``True`` when spans are recorded (an exporter is configured here, or the app installed
    a tracer provider of its own). ``service_name`` is used only when neither ``OTEL_SERVICE_NAME``
    nor ``service.name`` in ``OTEL_RESOURCE_ATTRIBUTES`` is set. Call it yourself before
    :func:`build_a2a_app` to pick the name; :func:`build_a2a_app` uses the agent card's name.
    """
    global _configured, _enabled
    with _lock:
        if _configured:
            return _enabled
        _configured = True
        if _env_true("OTEL_SDK_DISABLED"):
            _enabled = False
            return False

        _apply_default_endpoint()
        exporting_to = None
        if not _has_real_provider():
            exporting_to = _install_otlp_provider(service_name)
        _enabled = _has_real_provider()

        _instrument_httpx()
        if _enabled:
            _instrument_pydantic_ai()
        if exporting_to:
            log.info("Tracing: exporting spans over OTLP/HTTP to %s", exporting_to)
        elif _enabled:
            log.info("Tracing: using the tracer provider the app installed")
        return _enabled


def _apply_default_endpoint() -> None:
    """In Kubernetes, without an endpoint of the app's own, export to :data:`DEFAULT_OTLP_ENDPOINT`.

    Set in the process environment, so every OpenTelemetry setup in the process (ours, logfire, an
    SDK's own) sends to the same collector."""
    if os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    if os.environ.get("KUBERNETES_SERVICE_HOST"):
        os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = DEFAULT_OTLP_ENDPOINT
        os.environ.setdefault("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")


def _install_otlp_provider(service_name: str | None) -> str | None:
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.environ.get(
        "OTEL_EXPORTER_OTLP_ENDPOINT"
    )
    if not endpoint or os.environ.get("OTEL_TRACES_EXPORTER", "").strip().lower() == "none":
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    attributes = {}
    if service_name and not _service_name_from_env():
        attributes["service.name"] = _slug(service_name)
    provider = TracerProvider(resource=Resource.create(attributes))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    return endpoint


def _instrument_httpx() -> None:
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        instrumentor = HTTPXClientInstrumentor()
        if not instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.instrument()
    except Exception:  # never let tracing stop the agent from starting
        log.warning("Tracing: httpx instrumentation failed", exc_info=True)


def _instrument_pydantic_ai() -> None:
    try:
        from pydantic_ai import Agent
        from pydantic_ai.models.instrumented import InstrumentationSettings
    except ImportError:
        return
    if getattr(Agent, "_instrument_default", False):
        return  # the app (or logfire) instrumented pydantic-ai already
    try:
        include_content = _env_true("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT")
        Agent.instrument_all(
            InstrumentationSettings(include_content=include_content, include_binary_content=False)
        )
    except Exception:
        log.warning("Tracing: pydantic-ai instrumentation failed", exc_info=True)


# ── Helpers for agent code ───────────────────────────────────────────────────


def inject_trace_headers(headers: dict[str, str] | None = None) -> dict[str, str]:
    """Add ``traceparent`` (and ``tracestate``) of the current span to ``headers`` and return them.

    httpx requests get these automatically; use this for other HTTP clients (aiohttp, requests)
    so the agent you call joins the trace.
    """
    carrier = headers if headers is not None else {}
    propagate.inject(carrier)
    return carrier


def traced_tool(fn: F | None = None, *, name: str | None = None) -> Any:
    """Record each call of a tool function as an ``execute_tool <name>`` span.

    For agents not built on pydantic-ai (which is traced already). Works on sync and async
    functions; an exception marks the span as failed and is re-raised::

        @traced_tool
        async def search_logs(query: str) -> list[str]: ...

        @traced_tool(name="weather")
        def get_weather(city: str) -> dict: ...
    """

    def wrap(f: F) -> F:
        tool = name or f.__name__
        span_name = f"execute_tool {tool}"
        attributes = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": tool}
        if inspect.iscoroutinefunction(f):

            @functools.wraps(f)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                with _tracer.start_as_current_span(span_name, attributes=attributes):
                    return await f(*args, **kwargs)

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(f)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with _tracer.start_as_current_span(span_name, attributes=attributes):
                return f(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return wrap(fn) if fn is not None else wrap


# ── Server side (used by build_a2a_app) ──────────────────────────────────────


def caller_attributes(caller: Any) -> dict[str, str]:
    """Span attributes naming who called. The user's oid only; no names or emails."""
    if caller is None or not hasattr(caller, "kind"):
        return {}
    attributes = {"a2a.caller.kind": caller.kind}
    for field in ("app_id", "app_name", "tenant_id", "user_id"):
        value = getattr(caller, field, None)
        if value:
            attributes[f"a2a.caller.{field}"] = str(value)
    return attributes


def _request_attributes(scope: dict, headers: dict[str, str]) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "http.request.method": scope.get("method", ""),
        "url.path": scope.get("path", ""),  # Starlette keeps the full path below a Mount
    }
    if headers.get("user-agent"):
        attributes["user_agent.original"] = headers["user-agent"]
    client = scope.get("client")
    if client:
        attributes["client.address"] = str(client[0])
    return attributes


def _state_attributes(scope: dict) -> dict[str, str]:
    state = scope.get("state") or {}
    attributes = caller_attributes(state.get("caller"))
    business_agent = state.get("business_agent")
    if business_agent is not None and getattr(business_agent, "id", None):
        attributes["a2a.business_agent.id"] = str(business_agent.id)
    return attributes


async def _read_body(receive: Callable[[], Awaitable[dict]]) -> tuple[bytes, list[dict]]:
    """The request body and the messages it came in, to replay them to the app."""
    messages, chunks = [], []
    while True:
        message = await receive()
        messages.append(message)
        if message["type"] != "http.request":
            break
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            break
    return b"".join(chunks), messages


def _parse_rpc(body: bytes) -> tuple[str | None, Any]:
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    method = payload.get("method")
    return (method if isinstance(method, str) else None), payload.get("id")


def _rpc_error(body: bytes) -> tuple[int | None, str | None]:
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None, None
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return None, None
    code = error.get("code")
    message = error.get("message")
    return (code if isinstance(code, int) else None), (message if isinstance(message, str) else None)


async def trace_a2a_request(
    app: Callable[[dict, Any, Any], Awaitable[None]],
    scope: dict,
    receive: Callable[[], Awaitable[dict]],
    send: Callable[[dict], Awaitable[None]],
    *,
    agent_name: str | None = None,
) -> None:
    """Serve one HTTP request of an A2A app inside a server span (see the module docstring)."""
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
    parent = propagate.extract(headers)
    http_method = scope.get("method", "GET")

    rpc_method, rpc_id = None, None
    if http_method == "POST":
        body, messages = await _read_body(receive)
        rpc_method, rpc_id = _parse_rpc(body)

        async def replay() -> dict:
            return messages.pop(0) if messages else await receive()

        downstream_receive = replay
    else:
        downstream_receive = receive

    attributes = _request_attributes(scope, headers)
    if agent_name:
        attributes["a2a.agent.name"] = agent_name
    if rpc_method:
        attributes["rpc.system"] = "jsonrpc"
        attributes["rpc.method"] = rpc_method
        if rpc_id is not None:
            attributes["rpc.jsonrpc.request_id"] = str(rpc_id)
    attributes.update(_state_attributes(scope))
    span_name = f"a2a {rpc_method}" if rpc_method else f"{http_method} a2a"

    status_code = 0
    sniff = False
    response_body: list[bytes] = []
    sniffed = 0

    async def send_traced(message: dict) -> None:
        nonlocal status_code, sniff, sniffed
        if message["type"] == "http.response.start":
            status_code = message.get("status", 0)
            content_type = dict(message.get("headers") or []).get(b"content-type", b"")
            sniff = content_type.startswith(b"application/json")
        elif message["type"] == "http.response.body" and sniff:
            chunk = message.get("body", b"")
            sniffed += len(chunk)
            if sniffed <= _MAX_SNIFFED_RESPONSE:
                response_body.append(chunk)
            else:
                sniff = False
                response_body.clear()
        await send(message)

    with _tracer.start_as_current_span(
        span_name, context=parent, kind=SpanKind.SERVER, attributes=attributes
    ) as span:
        await app(scope, downstream_receive, send_traced)

        span.set_attributes(_state_attributes(scope))
        if status_code:
            span.set_attribute("http.response.status_code", status_code)
        code, message = _rpc_error(b"".join(response_body)) if response_body else (None, None)
        if code is not None:
            span.set_attribute("rpc.jsonrpc.error_code", code)
            if message:
                span.set_attribute("rpc.jsonrpc.error_message", message)
            span.set_status(Status(StatusCode.ERROR, f"JSON-RPC {code}: {message or ''}".strip()))
        elif status_code >= 500:
            span.set_status(Status(StatusCode.ERROR, f"HTTP {status_code}"))


@contextlib.contextmanager
def task_span(task_id: str | None, context_id: str | None, scope_state: dict | None = None) -> Iterator[None]:
    """The ``a2a.execute`` span around one agent run."""
    attributes: dict[str, Any] = {}
    if task_id:
        attributes["a2a.task_id"] = task_id
    if context_id:
        attributes["a2a.context_id"] = context_id
    if scope_state:
        business_agent = scope_state.get("business_agent")
        if business_agent is not None and getattr(business_agent, "id", None):
            attributes["a2a.business_agent.id"] = str(business_agent.id)
    with _tracer.start_as_current_span("a2a.execute", attributes=attributes):
        yield


def set_task_state(state: str, exc: BaseException | None = None) -> None:
    """Record the task's final state (``completed``, ``failed``, ``canceled``) on the current span."""
    span = trace.get_current_span()
    span.set_attribute("a2a.task.state", state)
    if exc is not None:
        span.record_exception(exc)
        span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
