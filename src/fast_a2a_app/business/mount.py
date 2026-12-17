"""``mount_business_agents``: the Agent Library contract and one A2A endpoint per business agent."""
from __future__ import annotations

import inspect
import json
import logging
import re
from typing import Any

from starlette.convertors import Convertor, register_url_convertor
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Match, Route, get_route_path

from ..auth import EXTENDED_CARD_METHODS, Caller, get_caller, jsonrpc_method
from . import commands
from .config_stores import config_store_for
from .context import _current, get_business_agent
from .records import BusinessAgentRecord
from .service import ID_PATTERN, BusinessAgentService, ServiceError
from .settings import BusinessAgents

log = logging.getLogger(__name__)

SCHEMA_PATH = "/.well-known/business-config-schema.json"
_CARD_NAMES = ("agent.json", "agent-card.json")


class _BusinessAgentIdConvertor(Convertor):
    regex = ID_PATTERN

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


register_url_convertor("business_agent_id", _BusinessAgentIdConvertor())


def mount_business_agents(app, a2a, settings: BusinessAgents, *, config_store=None, path: str = "/a2a",
                          auth_settings=None) -> BusinessAgentService:
    """Serve business agents next to the foundational agent ``a2a`` (what :func:`build_a2a_app` returned).

    Adds the Agent Library routes (schema, cards, health, ``GET``/``POST``/``DELETE /{id}``,
    ``/{id}/business-config.json``) and one A2A endpoint per business agent at ``/{id}/a2a``, built
    from the same ``build_a2a_app`` arguments as ``a2a`` with the business agent's card. The routes go
    to the front of ``app``'s routes; call it before or after :func:`mount_a2a`, either works.

    The business agents are kept in ``config_store``, by default the config store on ``a2a``'s task
    store database (:func:`config_store_for`). Returns the service, e.g. for tests or admin tooling.
    """
    store = config_store if config_store is not None else config_store_for(a2a.task_store)
    mount_segment = path.strip("/").split("/")[0]

    def reserved() -> set[str]:
        return _first_segments(app) | {mount_segment}

    original = dict(a2a.build_kwargs)
    service = BusinessAgentService(settings, store, original["agent_card"], auth_settings=auth_settings,
                                   reserved=reserved)
    wrapped = _wrapped_kwargs(original, service)
    author_extra = original.get("extended_card_extra")

    # The foundational endpoint, in place: commands, the business-agent context and owner/ACL on its extended card.
    a2a.adopt(a2a.variant(**{**wrapped, "extended_card_extra": _extra(service, None, author_extra)}))
    endpoints = _Endpoints(service, wrapped, author_extra)
    app.router.routes[0:0] = _routes(service, endpoints, path)
    app.state.fast_a2a_path_policy = _PathPolicy(service, path)
    app.state.fast_a2a_business_agents = service
    return service


# ── the agent code's view: commands and get_business_agent ─────────────────────
def _wrapped_kwargs(kwargs: dict, service: BusinessAgentService) -> dict:
    out = dict(kwargs)
    invoke, stream = kwargs.get("invoke"), kwargs.get("stream_invoke")

    async def command_reply(context) -> str | None:
        if not service.settings.commands:
            return None
        text = context.get_user_input() if hasattr(context, "get_user_input") else ""
        return await commands.handle(service, text or "", get_caller(context), get_business_agent(context))

    if invoke is not None:
        async def wrapped_invoke(prompt, context):
            reply = await command_reply(context)
            if reply is not None:
                return reply
            token = _current.set(get_business_agent(context))
            try:
                return await invoke(prompt, context)
            finally:
                _reset(token)

        out["invoke"] = wrapped_invoke
    if stream is not None:
        async def wrapped_stream(prompt, context):
            reply = await command_reply(context)
            if reply is not None:
                yield reply
                return
            token = _current.set(get_business_agent(context))
            try:
                async for chunk in stream(prompt, context):
                    yield chunk
            finally:
                _reset(token)

        out["stream_invoke"] = wrapped_stream
    return out


def _reset(token) -> None:
    try:
        _current.reset(token)
    except ValueError:  # an async generator finished in another context
        pass


def _extra(service: BusinessAgentService, record: BusinessAgentRecord | None, author_extra, base: str | None = None):
    async def extra(caller: Caller) -> dict:
        data = service.extended_extra(record, base if base is not None else service.base())
        if author_extra is not None:
            more = author_extra(caller)
            if inspect.isawaitable(more):
                more = await more
            data.update(more or {})
        return data

    return extra


# ── per-business-agent A2A endpoints ───────────────────────────────────────────
class _Endpoints:
    """Builds and caches the A2A app of each business agent by (id, version, base). Every request reads
    the record, so a change made by another replica is served from the next request on."""

    def __init__(self, service: BusinessAgentService, kwargs: dict, author_extra) -> None:
        self._service = service
        self._kwargs = kwargs
        self._author_extra = author_extra
        self._cache: dict[str, tuple[tuple[int, str], Any]] = {}

    def app_for(self, record: BusinessAgentRecord, base: str):
        from ..server.route import build_a2a_app

        key = (record.version, base)
        cached = self._cache.get(record.id)
        if cached is not None and cached[0] == key:
            return cached[1]
        app = build_a2a_app(**{
            **self._kwargs,
            "agent_card": self._service.scoped_a2a_card(record, base),
            "extended_agent_card": None,
            "extended_card_extra": _extra(self._service, record, self._author_extra, base),
        })
        self._cache[record.id] = (key, app)
        return app

    def forget(self, id: str) -> None:
        self._cache.pop(id, None)


class _ScopedA2ARoute(BaseRoute):
    """``/{id}/a2a`` and everything below it: the A2A endpoint of one business agent."""

    _fast_a2a_business = True

    def __init__(self, service: BusinessAgentService, endpoints: _Endpoints) -> None:
        self._service = service
        self._endpoints = endpoints
        self._regex = re.compile(rf"^/(?P<id>{ID_PATTERN})/a2a(?P<rest>/.*)?$")

    def matches(self, scope) -> tuple[Match, dict]:
        if scope["type"] != "http":
            return Match.NONE, {}
        route_path = get_route_path(scope)
        m = self._regex.match(route_path)
        if not m or self._service.is_reserved(m["id"]):
            return Match.NONE, {}
        root_path = scope.get("root_path", "")
        child = {
            "path_params": {**scope.get("path_params", {}), "business_agent_id": m["id"]},
            "app_root_path": scope.get("app_root_path", root_path),
            "root_path": root_path + f"/{m['id']}/a2a",
        }
        if not m["rest"]:  # the bare /{id}/a2a: served as /{id}/a2a/, without a redirect
            child["path"] = scope["path"] + "/"
            child["raw_path"] = (scope.get("raw_path") or scope["path"].encode()) + b"/"
        return Match.FULL, child

    def url_path_for(self, name: str, /, **path_params):
        from starlette.routing import NoMatchFound

        raise NoMatchFound(name, path_params)

    async def handle(self, scope, receive, send) -> None:
        service = self._service
        agent_id = scope["path_params"]["business_agent_id"]
        record = await service.get(agent_id)
        if record is None:
            await _error(404, f"Business agent not found: {agent_id}")(scope, receive, send)
            return
        caller = (scope.get("state") or {}).get("caller")
        caller = caller if isinstance(caller, Caller) else Caller.anonymous()
        level = None
        if scope.get("method") == "POST":
            from ..auth import _read_body, _replay

            body = await _read_body(receive)
            if body is None:
                return
            receive = _replay(body, receive)
            level = "see" if jsonrpc_method(body) in EXTENDED_CARD_METHODS else "use"
        if level is not None and not await service.allowed(caller, level, record):
            status = 401 if caller.is_anonymous and service.auth_on else 403
            await _error(status, f"You may not {level} the business agent '{agent_id}'.")(scope, receive, send)
            return
        base = service.base(_request_base(scope))
        scope.setdefault("state", {})["business_agent"] = service.view(record, base)
        await self._endpoints.app_for(record, base)(scope, receive, send)


def _request_base(scope) -> str:
    request = Request(scope)
    return f"{request.url.scheme}://{request.url.netloc}{scope.get('app_root_path', '')}"


# ── the Library routes ─────────────────────────────────────────────────────────
class _BusinessRoute(Route):
    """A Library route; a reserved id (a path of the agent itself) never matches."""

    _fast_a2a_business = True

    def __init__(self, path: str, endpoint, *, methods, service: BusinessAgentService) -> None:
        super().__init__(path, endpoint, methods=methods, include_in_schema=False)
        self._service = service

    def matches(self, scope):
        match, child = super().matches(scope)
        agent_id = child.get("path_params", {}).get("business_agent_id") if match != Match.NONE else None
        if agent_id is not None and self._service.is_reserved(agent_id):
            return Match.NONE, {}
        return match, child


def _error(status: int, detail: str) -> Response:
    return JSONResponse({"detail": detail}, status_code=status)


def _caller(request: Request) -> Caller:
    caller = getattr(request.state, "caller", None)
    return caller if isinstance(caller, Caller) else Caller.anonymous()


def _if_match(request: Request) -> int | None:
    raw = (request.headers.get("if-match") or "").strip()
    if not raw or raw == "*":
        return None
    raw = raw.removeprefix("W/").strip('"')
    try:
        return int(raw)
    except ValueError:
        return -1  # never matches: answered with 409


def _etag(record: BusinessAgentRecord) -> dict[str, str]:
    return {"ETag": f'"{record.version}"'}


def _routes(service: BusinessAgentService, endpoints: _Endpoints, a2a_path: str) -> list[BaseRoute]:
    a2a_path = "/" + a2a_path.strip("/")

    def base_of(request: Request) -> str:
        return service.base(_request_base(request.scope))

    def guarded(fn):
        async def endpoint(request: Request) -> Response:
            try:
                return await fn(request)
            except ServiceError as exc:
                return _error(exc.status, exc.detail)

        return endpoint

    async def schema(request: Request) -> Response:
        return JSONResponse(service.schema())

    async def root_card(request: Request) -> Response:
        return JSONResponse(service.public_card(None, base_of(request)))

    async def root_health(request: Request) -> Response:
        return JSONResponse({"status": "OK", "agent_url": base_of(request)})

    async def existing(request: Request) -> BusinessAgentRecord:
        agent_id = request.path_params["business_agent_id"]
        record = await service.get(agent_id)
        if record is None:
            from .service import NotFound

            raise NotFound(f"Business agent not found: {agent_id}")
        return record

    async def card(request: Request) -> Response:
        record = await existing(request)
        return JSONResponse(service.public_card(record, base_of(request)))

    async def health(request: Request) -> Response:
        record = await existing(request)
        return JSONResponse({"status": "OK", "agent_url": f"{base_of(request)}/{record.id}"})

    async def business_config(request: Request) -> Response:
        record = await service.get_for(request.path_params["business_agent_id"], _caller(request), "manage")
        return JSONResponse({"business_config_schema": service.schema(),
                             "business_config_value": dict(record.business_config_value)}, headers=_etag(record))

    async def get_resource(request: Request) -> Response:
        record = await service.get_for(request.path_params["business_agent_id"], _caller(request), "manage")
        return JSONResponse(service.resource(record, base_of(request)), headers=_etag(record))

    async def post_resource(request: Request) -> Response:
        try:
            payload = json.loads(await request.body() or b"null")
        except ValueError:
            return _error(400, "Invalid JSON body.")
        base = base_of(request)
        record, created = await service.save(request.path_params["business_agent_id"], payload, _caller(request),
                                             base=base, if_match=_if_match(request))
        endpoints.forget(record.id)
        headers = _etag(record)
        if created:
            headers["Location"] = f"{base}/{record.id}"
        return JSONResponse(service.resource(record, base), status_code=201 if created else 200, headers=headers)

    async def delete_resource(request: Request) -> Response:
        agent_id = request.path_params["business_agent_id"]
        await service.delete(agent_id, _caller(request), if_match=_if_match(request))
        endpoints.forget(agent_id)
        return Response(status_code=204)

    ID = "{business_agent_id:business_agent_id}"

    def route(p, fn, methods=("GET",)):
        return _BusinessRoute(p, guarded(fn), methods=list(methods), service=service)

    routes: list[BaseRoute] = [
        route(SCHEMA_PATH, schema),
        route(a2a_path + SCHEMA_PATH, schema),
        route(f"/{ID}/a2a{SCHEMA_PATH}", schema),
        *[route(f"/.well-known/{n}", root_card) for n in _CARD_NAMES],
        route("/.well-known/health", root_health),
        *[route(f"/{ID}/.well-known/{n}", card) for n in _CARD_NAMES],
        route(f"/{ID}/.well-known/health", health),
        route(f"/{ID}/business-config.json", business_config),
        route(f"/{ID}", get_resource),
        route(f"/{ID}", post_resource, ("POST",)),
        route(f"/{ID}", delete_resource, ("DELETE",)),
        _ScopedA2ARoute(service, endpoints),
    ]
    return routes


def _first_segments(app) -> set[str]:
    """First path segments of the app's own routes (not the business routes): never business agent ids."""
    out: set[str] = set()
    for path in _route_paths(app.router.routes):
        seg = path.strip("/").split("/")[0]
        if seg and not seg.startswith("{"):
            out.add(seg)
    return out


def _route_paths(routes, prefix: str = ""):
    for r in routes:
        if getattr(r, "_fast_a2a_business", False):
            continue
        path = getattr(r, "path", None)
        if isinstance(path, str):
            yield prefix + path
            continue
        context = getattr(r, "include_context", None)  # FastAPI >= 0.168 keeps include_router() lazily
        router = getattr(context, "included_router", None)
        if router is not None:
            yield from _route_paths(router.routes, prefix + (getattr(context, "prefix", "") or ""))


# ── what the gate needs to know ────────────────────────────────────────────────
class _PathPolicy:
    """Tells the bearer gate how to treat a path (``RequireAuthMiddleware`` asks ``app.state``):

    ``public``   the schema, cards and health: no token needed.
    ``platform`` Library management (``/{id}``, ``/{id}/business-config.json``): a tenant token of any
                 audience (the AI Hub forwards its own), of an app or a user; never anonymous.
    ``api``      a business agent's A2A endpoint: like ``/a2a``.
    """

    def __init__(self, service: BusinessAgentService, a2a_path: str) -> None:
        self._service = service
        a2a_path = "/" + a2a_path.strip("/")
        well_known = r"\.well-known/(?:agent\.json|agent-card\.json|health|business-config-schema\.json)"
        self._public = re.compile(
            rf"^(?:/{well_known}|{re.escape(a2a_path)}/\.well-known/business-config-schema\.json"
            rf"|/(?P<pid>{ID_PATTERN})/(?:{well_known}|a2a/\.well-known/business-config-schema\.json))$")
        self._platform = re.compile(rf"^/(?P<id>{ID_PATTERN})(?:/business-config\.json)?$")
        self._api = re.compile(rf"^/(?P<id>{ID_PATTERN})/a2a(?:/.*)?$")

    def __call__(self, scope) -> str | None:
        path = get_route_path(scope)
        for name, regex in (("public", self._public), ("platform", self._platform), ("api", self._api)):
            m = regex.match(path)
            if m:
                agent_id = m.groupdict().get("id") or m.groupdict().get("pid")
                if agent_id is not None and self._service.is_reserved(agent_id):
                    return None
                return name
        return None
