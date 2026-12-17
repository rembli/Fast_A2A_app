"""
auth.py — Microsoft Entra ID single sign-on (SPA) for a fast_a2a_app FastAPI app

The browser signs the user in with MSAL.js (single-page-application flow, no
client secret) and sends the signed-in user's **ID token** as
``Authorization: Bearer`` on every call to the A2A server and the other API
routes. This module validates that token on the server: RS256 signature
against the Entra JWKS, issuer, audience (= the app's client id), and expiry.

Service-to-service callers go through the same gate with an access token
minted for ``<client id>/.default`` (client-credentials flow: a managed or
workload identity, or a client secret), or with a delegated token obtained
on behalf of a signed-in user (authorization-code or on-behalf-of flow).

WHO MAY CALL
------------
``A2A_CALLERS`` names the kinds of caller the agent admits, any combination of:

    anonymous   no token at all (intranet-only agents, local dev)
    app         an application token: the caller is a service acting as itself
    user        a delegated token: the caller acts for a signed-in user (the chat
                UI's ID token, or an on-behalf-of token minted by another service)

The agent card advertises exactly that set, so a remote client can pick the right
flow, and the gate turns every admitted request into a :class:`Caller` the agent
can read: ``get_caller(context)`` inside ``invoke`` / ``stream_invoke`` /
``prompt_builder``, ``current_caller()`` from anywhere in the request (tools,
helpers), or ``request.state.caller`` on any route. A ``user`` caller that came
through on-behalf-of carries both the user's identity and the service's.

ONE CALL
--------
::

    from fast_a2a_app.auth import install_auth, auth_ui_kwargs

    app = FastAPI(lifespan=lifespan)
    settings = install_auth(app)          # reads config from the environment
    app.mount("/", build_a2a_ui(..., **auth_ui_kwargs(settings)))

CONFIGURATION (environment variables)
-------------------------------------
::

    ENTRA_CLIENT_ID          # app registration (client) id of the SPA
    ENTRA_TENANT_ID          # directory (tenant) id
    A2A_CALLERS              # optional: comma list of anonymous | app | user; default "app,user"
    A2A_BEARER_USER_SCOPE    # optional: delegated scope name, default "access_as_user"
    A2A_BEARER_FLOW          # deprecated: "app" or "user" → A2A_CALLERS with that one kind
    A2A_BEARER_OPTIONAL      # deprecated: "true" → adds anonymous to A2A_CALLERS

Sign-in turns **on** only when ``ENTRA_CLIENT_ID`` and ``ENTRA_TENANT_ID`` are
set. When they're absent — the normal local-dev case — the app runs open and
no auth UI is shown. Setting only one of the two is an error.

APP REGISTRATION
----------------
Register the app's origin (``https://<app-host>/``) as a **Single-page
application** redirect URI. Do not create a client secret; the SPA never uses one.

GATE
----
The gate is a **pure ASGI middleware**, not a ``BaseHTTPMiddleware``: the
latter buffers responses, which would break the A2A SSE stream on ``/a2a``.
Every request needs a valid bearer token except the public paths (health
probes, the auth config, the UI shell and its assets, and the agent card), and
the API prefixes when ``anonymous`` is an admitted caller kind. The verified
caller is available as ``request.state.caller`` (a :class:`Caller`) and, for
compatibility, ``request.state.user`` (a plain dict).
"""
from __future__ import annotations

import logging
import os
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Mapping

from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from fastapi import FastAPI
from starlette.responses import Response

log = logging.getLogger(__name__)

_ENTRA_LOGIN_HOST = "https://login.microsoftonline.com"
# Scopes the SPA requests. Requesting only OpenID scopes makes Entra return an
# ID token, which is the bearer the gate accepts.
_LOGIN_SCOPES = ["openid", "profile"]

# Reachable without a bearer token: health probes, the auth config the SPA reads
# before it can sign anyone in, and the UI shell and its assets (the browser must
# load them to start the sign-in).
_DEFAULT_PUBLIC_PATHS = frozenset({
    "/health", "/ready", "/api/auth-config",
    "/", "/app.js", "/styles.css", "/a2a-ui.png", "/vendor/msal-browser.min.js",
})
# Surfaces that are only reached through the API. In optional (open) mode these
# are admitted anonymously.
_DEFAULT_API_PREFIXES = ("/a2a", "/api/", "/uploads", "/sandbox")
# The A2A agent card is a discovery document the spec serves unauthenticated at
# ``<base>/.well-known/agent-card.json`` (suffix owned by the a2a-sdk). Matched
# by suffix so it stays public regardless of the mount base (``/a2a`` or root).
_AGENT_CARD_SUFFIX = AGENT_CARD_WELL_KNOWN_PATH


# The JSON-RPC methods that fetch the authenticated extended agent card: the A2A
# v0.3 name and the v1 name of the same call.
EXTENDED_CARD_METHODS = frozenset({"agent/getAuthenticatedExtendedCard", "GetExtendedAgentCard"})


CALLER_KINDS = ("anonymous", "app", "user")
_DEFAULT_CALLERS = frozenset({"app", "user"})


@dataclass(frozen=True)
class Caller:
    """Who is calling the agent, as established by the bearer gate.

    ``kind`` is one of :data:`CALLER_KINDS`:

    * ``anonymous`` — no (valid) token; admitted because the agent allows it.
    * ``app`` — an application token (client credentials, managed or workload
      identity). ``app_id`` is the calling service's client id.
    * ``user`` — a delegated token: the chat UI's ID token, or an access token a
      service obtained for the user (authorization-code or on-behalf-of flow).
      ``user_*`` describe the user; ``app_id`` is the client that obtained the
      token (the chat SPA itself, or the service acting on the user's behalf).

    ``token`` is the raw bearer, so an agent that must call a downstream API on
    the user's behalf can exchange it (on-behalf-of) without re-reading headers.
    ``claims`` holds every verified claim for anything not surfaced here.
    """

    kind: str = "anonymous"
    app_id: str | None = None          # azp / appid: the client that obtained the token
    app_name: str | None = None        # app_displayname, when the registration emits it
    tenant_id: str | None = None       # tid
    user_id: str | None = None         # oid of the user (user kind only)
    user_name: str | None = None       # name, else preferred_username
    user_email: str | None = None      # preferred_username / email / upn
    scopes: tuple[str, ...] = ()       # scp, split (user kind)
    roles: tuple[str, ...] = ()        # roles (app roles granted to the caller)
    claims: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)
    token: str | None = field(default=None, repr=False, compare=False)

    @property
    def is_anonymous(self) -> bool:
        return self.kind == "anonymous"

    @property
    def is_app(self) -> bool:
        return self.kind == "app"

    @property
    def is_user(self) -> bool:
        return self.kind == "user"

    @property
    def display(self) -> str:
        """A short label for logs and prompts: the user, the app, or ``anonymous``."""
        if self.kind == "user":
            who = self.user_name or self.user_email or self.user_id or "user"
            return f"{who} (via {self.app_name or self.app_id})" if self.app_id else who
        if self.kind == "app":
            return self.app_name or self.app_id or "app"
        return "anonymous"

    @classmethod
    def anonymous(cls) -> "Caller":
        return cls()

    @classmethod
    def from_claims(cls, claims: Mapping[str, Any], token: str | None = None) -> "Caller":
        """Classify verified Entra claims into an ``app`` or ``user`` caller.

        An application token (client credentials) carries no ``scp`` and its
        ``sub`` is the service principal's ``oid`` (Entra also sets ``idtyp=app``
        when that optional claim is configured). Anything with ``scp``, or with a
        user profile, is a delegated token for a user.
        """
        scp = str(claims.get("scp") or "").split()
        roles = claims.get("roles") or ()
        if isinstance(roles, str):
            roles = (roles,)
        has_profile = any(claims.get(k) for k in ("preferred_username", "upn", "email", "name"))
        is_app = (
            claims.get("idtyp") == "app"
            or (not scp and claims.get("oid") and claims.get("sub") == claims.get("oid"))
            or (not scp and bool(roles) and not has_profile)
        )
        app_id = claims.get("azp") or claims.get("appid")
        common = dict(
            app_id=app_id, app_name=claims.get("app_displayname"), tenant_id=claims.get("tid"),
            roles=tuple(roles), claims=dict(claims), token=token,
        )
        if is_app:
            return cls(kind="app", **common)
        return cls(
            kind="user",
            user_id=claims.get("oid") or claims.get("sub"),
            user_name=claims.get("name") or claims.get("preferred_username"),
            user_email=claims.get("email") or claims.get("preferred_username") or claims.get("upn"),
            scopes=tuple(scp),
            **common,
        )

    def as_user_dict(self) -> dict | None:
        """The pre-0.15 ``request.state.user`` shape (``None`` for anonymous)."""
        if self.kind == "user":
            return {"sub": self.user_id, "name": self.user_name, "email": self.user_email}
        if self.kind == "app":
            return {"sub": self.claims.get("oid") or self.claims.get("sub"), "name": self.app_name or self.app_id, "email": None}
        return None


_current_caller: ContextVar[Caller | None] = ContextVar("fast_a2a_app.current_caller", default=None)


def current_caller() -> Caller:
    """The :class:`Caller` of the request being executed, or an anonymous one outside a request.

    Set by the executor for the duration of ``execute()``; tools, helpers and any
    task spawned inside the request inherit it (ContextVar semantics), so no
    plumbing is needed::

        def my_tool(...):
            if not current_caller().is_user:
                raise PermissionError("needs a signed-in user")
    """
    return _current_caller.get() or Caller.anonymous()


def get_caller(context) -> Caller:
    """The :class:`Caller` behind an A2A ``RequestContext`` (``invoke``, ``stream_invoke``, ``prompt_builder``).

    Reads what the gate stored on the server call context; anonymous when the
    gate is not installed (auth off) or the request carried no admitted token.
    """
    call_context = getattr(context, "call_context", None)
    state = getattr(call_context, "state", None) or {}
    caller = state.get("caller") if hasattr(state, "get") else None
    return caller if isinstance(caller, Caller) else Caller.anonymous()


def parse_callers(value: str | None, *, flow: str | None = None, optional: bool = False) -> frozenset[str]:
    """Resolve the admitted caller kinds from ``A2A_CALLERS`` (with the deprecated
    ``A2A_BEARER_FLOW`` / ``A2A_BEARER_OPTIONAL`` as fallbacks).

    Raises ``ValueError`` on an unknown kind.
    """
    kinds: set[str] = set()
    if value and value.strip():
        for raw in value.split(","):
            k = raw.strip().lower()
            if not k:
                continue
            if k not in CALLER_KINDS:
                raise ValueError(f"A2A_CALLERS: unknown caller kind {k!r}; use any of {', '.join(CALLER_KINDS)}")
            kinds.add(k)
    else:
        if flow:
            f = flow.strip().lower()
            if f not in ("app", "user"):
                raise ValueError(f"A2A_BEARER_FLOW must be 'app' or 'user', not {flow!r}")
            kinds.add(f)
        else:
            kinds |= _DEFAULT_CALLERS
        if optional:
            kinds.add("anonymous")
    return frozenset(kinds)


@dataclass(frozen=True)
class OIDCSettings:
    """Resolved Entra ID configuration for the SPA sign-in and the bearer gate.

    Build one with :meth:`from_env` (the common path) or construct it directly.
    ``enabled`` is ``True`` only when both a client id and a tenant id are set.
    """

    client_id: str | None = None
    tenant_id: str | None = None
    public_paths: frozenset[str] = field(default_factory=lambda: _DEFAULT_PUBLIC_PATHS)
    api_prefixes: tuple[str, ...] = _DEFAULT_API_PREFIXES
    # The A2A agent card is a discovery document; by spec it's served
    # unauthenticated at ``<base>/.well-known/agent-card.json`` so anonymous
    # clients can learn the agent before authenticating (the richer
    # authenticated extended card stays behind the gate). Set False to gate the
    # card behind the same login as the rest of the API (internal-only agents).
    public_agent_card: bool = True
    # Which kinds of caller the agent admits (see :data:`CALLER_KINDS`), from
    # A2A_CALLERS. Empty means "derive": the deprecated ``bearer_flow`` /
    # ``bearer_optional`` below, else the default ``{app, user}``.
    #   app  — a service acting as itself: an application token for
    #          ``<client_id>/.default`` (client credentials, managed/workload identity).
    #   user — a delegated token for ``<client_id>/<bearer_user_scope>`` (the chat
    #          UI's sign-in, or on-behalf-of from another service). The agent must
    #          Expose that scope. For agents that act on the user's own data.
    #   anonymous — no token. Only where the network is the trust boundary.
    # The agent card advertises exactly this set; the gate enforces it.
    callers: frozenset[str] = frozenset()
    # Deprecated (0.15): ``bearer_flow`` ("app" | "user") and ``bearer_optional`` are
    # folded into ``callers`` when ``callers`` is empty. ``bearer_flow=None`` means unset.
    bearer_flow: str | None = None
    # The delegated scope name the agent exposes (user callers).
    bearer_user_scope: str = "access_as_user"
    bearer_optional: bool = False
    # Accept a token of ANY audience from the tenant (signature, issuer and expiry
    # still verified) for the extended-card call only (:data:`EXTENDED_CARD_METHODS`).
    # For platforms that forward their own users' tokens to read an agent's
    # extended card (e.g. the AI Hub reading owner and ACL). Every other call keeps
    # the pinned audience. On by default; A2A_EXTENDED_CARD_ANY_AUDIENCE=false pins
    # the audience for this call too.
    extended_card_any_audience: bool = True

    def __post_init__(self) -> None:
        if not self.callers:
            object.__setattr__(self, "callers", parse_callers(None, flow=self.bearer_flow, optional=self.bearer_optional))
        else:
            unknown = set(self.callers) - set(CALLER_KINDS)
            if unknown:
                raise ValueError(f"callers: unknown kind(s) {sorted(unknown)}; use any of {', '.join(CALLER_KINDS)}")
            object.__setattr__(self, "callers", frozenset(self.callers))

    @property
    def accepts_anonymous(self) -> bool:
        return "anonymous" in self.callers

    @property
    def accepts_app(self) -> bool:
        return "app" in self.callers

    @property
    def accepts_user(self) -> bool:
        return "user" in self.callers

    @property
    def app_scope(self) -> str:
        return f"{self.client_id}/.default"

    @property
    def user_scope(self) -> str:
        return f"{self.client_id}/{self.bearer_user_scope}"

    @property
    def enabled(self) -> bool:
        return bool(self.client_id and self.tenant_id)

    @property
    def authority(self) -> str | None:
        if not self.enabled:
            return None
        return f"{_ENTRA_LOGIN_HOST}/{self.tenant_id}/v2.0"

    @property
    def discovery_url(self) -> str | None:
        if not self.enabled:
            return None
        return f"{self.authority}/.well-known/openid-configuration"

    @property
    def bearer_audience(self) -> str | None:
        """Entra ID tokens carry the app's client id as ``aud``."""
        return self.client_id

    @classmethod
    def from_env(cls) -> "OIDCSettings":
        """Resolve settings from ``ENTRA_*`` and ``A2A_BEARER_*`` environment variables."""
        flow = (os.environ.get("A2A_BEARER_FLOW") or "").strip().lower() or None
        optional = _env_flag("A2A_BEARER_OPTIONAL")
        if flow or optional:
            log.warning("A2A_BEARER_FLOW / A2A_BEARER_OPTIONAL are deprecated; set A2A_CALLERS instead")
        return cls(
            client_id=os.environ.get("ENTRA_CLIENT_ID", "").strip() or None,
            tenant_id=os.environ.get("ENTRA_TENANT_ID", "").strip() or None,
            callers=parse_callers(os.environ.get("A2A_CALLERS"), flow=flow, optional=optional),
            bearer_flow=flow,
            bearer_user_scope=(os.environ.get("A2A_BEARER_USER_SCOPE") or "access_as_user").strip(),
            bearer_optional=optional,
            extended_card_any_audience=_env_flag("A2A_EXTENDED_CARD_ANY_AUDIENCE", default=True),
        )


def _env_flag(name: str, *, default: bool = False) -> bool:
    value = (os.environ.get(name) or "").strip().lower()
    return value in ("1", "true", "yes", "on") if value else default


# The settings resolved by the most recent :func:`install_auth` call. Lets
# :func:`build_a2a_app` advertise the agent's OAuth2 requirement on the card
# without the agent author having to thread the settings through by hand (the
# common single-agent-per-process deployment). An explicit ``auth_settings=``
# argument always wins over this.
_INSTALLED_SETTINGS: "OIDCSettings | None" = None


# Names of the OAuth2 security schemes on the agent card, one per bearer kind.
_SCHEME_APP = "entra-app"
_SCHEME_USER = "entra-user"


def _advertised_scope(settings: OIDCSettings) -> str:
    """The scope the 401 challenge names: the application scope when apps may
    call, else the delegated one."""
    return settings.app_scope if settings.accepts_app or not settings.accepts_user else settings.user_scope


def apply_agent_card_security(agent_card, settings: "OIDCSettings | None" = None):
    """Advertise this agent's bearer requirement on its public AgentCard.

    When sign-in is enabled the ``/a2a`` surface requires an
    ``Authorization: Bearer`` token whose ``aud`` equals the client id. A caller
    (another backend) otherwise has no way to learn *which* audience to mint a
    token for except out of band. This stamps the card with a standard A2A
    OAuth2 security scheme carrying the ready-to-use scope
    (``<client_id>/.default``) and the OIDC metadata URL, so a client that
    resolves the card can acquire the right token with no pre-shared config.

    No-ops (returns the card unchanged) when sign-in is not enabled, or when
    the author already declared security on the card — an explicit declaration
    is always respected. Mutates and returns ``agent_card``.
    """
    settings = settings if settings is not None else _INSTALLED_SETTINGS
    if settings is None or not settings.enabled:
        return agent_card
    # Respect an author who declared their own security scheme.
    if len(agent_card.security_schemes) > 0 or len(agent_card.security_requirements) > 0:
        return agent_card

    from a2a.types import (
        AuthorizationCodeOAuthFlow,
        ClientCredentialsOAuthFlow,
        OAuth2SecurityScheme,
        OAuthFlows,
        SecurityRequirement,
        SecurityScheme,
        StringList,
    )

    agent_label = agent_card.name or "this agent"
    # Entra's v2.0 layout: ``{host}/{tenant}/oauth2/v2.0/{authorize,token}``.
    tenant_base = f"{_ENTRA_LOGIN_HOST}/{settings.tenant_id}"
    authorize_url = f"{tenant_base}/oauth2/v2.0/authorize"
    token_url = f"{tenant_base}/oauth2/v2.0/token"

    # One scheme per admitted bearer kind, and one requirement per scheme: the
    # requirement list is a set of alternatives, so a caller satisfies any one.
    # An EMPTY requirement means "no auth is also fine" (A2A/OpenAPI convention)
    # and is listed when anonymous callers are admitted.
    if settings.accepts_app:
        agent_card.security_schemes[_SCHEME_APP].CopyFrom(SecurityScheme(
            oauth2_security_scheme=OAuth2SecurityScheme(
                description=f"Microsoft Entra ID application token (client credentials / managed identity) to call {agent_label}.",
                flows=OAuthFlows(client_credentials=ClientCredentialsOAuthFlow(
                    token_url=token_url,
                    scopes={settings.app_scope: f"Call {agent_label} as an application"},
                )),
                oauth2_metadata_url=settings.discovery_url or "",
            )
        ))
        agent_card.security_requirements.append(
            SecurityRequirement(schemes={_SCHEME_APP: StringList(list=[settings.app_scope])})
        )
    if settings.accepts_user:
        agent_card.security_schemes[_SCHEME_USER].CopyFrom(SecurityScheme(
            oauth2_security_scheme=OAuth2SecurityScheme(
                description=f"Microsoft Entra ID delegated token (signed-in user, or on-behalf-of) to call {agent_label}.",
                flows=OAuthFlows(authorization_code=AuthorizationCodeOAuthFlow(
                    authorization_url=authorize_url,
                    token_url=token_url,
                    scopes={settings.user_scope: f"Act as the signed-in user when calling {agent_label}"},
                )),
                oauth2_metadata_url=settings.discovery_url or "",
            )
        ))
        agent_card.security_requirements.append(
            SecurityRequirement(schemes={_SCHEME_USER: StringList(list=[settings.user_scope])})
        )
    if settings.accepts_anonymous:
        agent_card.security_requirements.append(SecurityRequirement())
    return agent_card


class RequireAuthMiddleware:
    """Pure-ASGI gate: admit the caller kinds the agent accepts, reject the rest.

    Public paths and the agent card pass without a token. Everything else needs
    an ``Authorization: Bearer`` token that :class:`BearerValidator` accepts
    (signature, issuer, audience = this app, expiry) **and** whose kind
    (``app`` or ``user``) is in ``settings.callers``; a token of a kind the agent
    does not admit gets ``403``. Without a token, API prefixes are admitted only
    when ``anonymous`` is in ``settings.callers``; otherwise ``401`` with an RFC
    6750 ``WWW-Authenticate`` challenge. The resolved :class:`Caller` is exposed
    as ``request.state.caller`` (and the legacy ``request.state.user`` dict).
    Admitted requests are handed straight to the inner app with no response
    wrapping, so SSE on ``/a2a`` streams unimpeded.
    """

    def __init__(self, app, settings: OIDCSettings, bearer, extended_card_bearer=None, platform_bearer=None) -> None:
        self.app = app
        # Validates any-audience tokens for the extended-card call (None: off).
        self._extended_card_bearer = extended_card_bearer
        # Validates any-audience tenant tokens on business-agent management paths (mount_business_agents).
        self._platform_bearer = platform_bearer
        self._settings = settings
        self._public_paths = settings.public_paths
        self._api_prefixes = settings.api_prefixes
        self._public_agent_card = settings.public_agent_card
        self._bearer = bearer
        self._accept_anonymous = settings.accepts_anonymous
        # Advertised on the 401 challenge so a service-to-service caller can
        # discover which audience to mint a token for (see _challenge_headers).
        self._bearer_audience = settings.bearer_audience
        self._discovery_url = settings.discovery_url
        self._challenge_scope = _advertised_scope(settings)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path in self._public_paths:
            await self.app(scope, receive, send)
            return
        # Paths registered by mount_business_agents: public Library documents, platform management, or
        # a business agent's A2A endpoint (treated like an API prefix).
        policy = _path_policy(scope)
        if policy == "public":
            await self.app(scope, receive, send)
            return
        if policy == "platform":
            await self._platform(scope, receive, send)
            return
        # The A2A agent card is a public discovery document (spec convention):
        # let anonymous callers fetch it so they can learn the agent before
        # authenticating. Matched by suffix so any mount base works.
        if self._public_agent_card and path.endswith(_AGENT_CARD_SUFFIX):
            await self.app(scope, receive, send)
            return

        token = _bearer_token(scope)
        claims = await self._bearer.validate(token) if token else None
        if claims is None and token and self._extended_card_bearer is not None and scope.get("method") == "POST":
            # A platform token of another audience may still read the extended card.
            body = await _read_body(receive)
            if body is None:
                return
            receive = _replay(body, receive)
            if jsonrpc_method(body) in EXTENDED_CARD_METHODS:
                claims = await self._extended_card_bearer.validate(token)
                if claims is not None:
                    log.info("extended card: admitted a token of audience %r", claims.get("aud"))
        if claims is not None:
            caller = Caller.from_claims(claims, token)
            if caller.kind not in self._settings.callers:
                log.info("bearer of kind %r refused: this agent admits %s", caller.kind, sorted(self._settings.callers))
                response = Response(
                    content=_json_bytes({
                        "error": "caller_not_allowed",
                        "detail": f"a {caller.kind} token is not accepted here",
                        "accepted": sorted(self._settings.callers),
                    }),
                    status_code=403,
                    media_type="application/json",
                )
                await response(scope, receive, send)
                return
            self._admit(scope, caller)
            await self.app(scope, receive, send)
            return
        # No or invalid token. Anonymous callers are admitted on the API surfaces
        # only when the agent says so (the network is then the trust boundary).
        if self._accept_anonymous and (path.startswith(self._api_prefixes) or policy == "api"):
            if token:
                log.info("bearer rejected; admitted anonymously because this agent accepts anonymous callers")
            self._admit(scope, Caller.anonymous())
            await self.app(scope, receive, send)
            return
        response = Response(status_code=401, headers=self._challenge_headers())
        await response(scope, receive, send)

    async def _platform(self, scope, receive, send) -> None:
        """Business-agent management: a verified tenant token (this app's audience or any other) of
        an app or a user. The routes check owner and ACL themselves."""
        token = _bearer_token(scope)
        claims = await self._bearer.validate(token) if token else None
        if claims is None and token:
            validator = self._platform_bearer or self._extended_card_bearer
            claims = await validator.validate(token) if validator is not None else None
        if claims is None:
            await Response(status_code=401, headers=self._challenge_headers())(scope, receive, send)
            return
        self._admit(scope, Caller.from_claims(claims, token))
        await self.app(scope, receive, send)

    @staticmethod
    def _admit(scope, caller: Caller) -> None:
        state = scope.setdefault("state", {})
        state["caller"] = caller
        state["user"] = caller.as_user_dict()

    def _challenge_headers(self) -> dict:
        """RFC 6750 ``WWW-Authenticate`` challenge for a rejected request.

        Advertises the ``resource`` (the audience a token must carry), a
        ready-to-use ``scope`` (the application scope when apps may call, else
        the delegated one), and the ``authorization_uri`` (the OIDC discovery
        document). A service-to-service client can then mint the right token
        and retry without the operator pre-sharing the audience out of band.
        """
        parts = [
            f'resource="{self._bearer_audience}"',
            f'scope="{self._challenge_scope}"',
        ]
        if self._discovery_url:
            parts.append(f'authorization_uri="{self._discovery_url}"')
        return {"WWW-Authenticate": "Bearer " + ", ".join(parts)}


def _path_policy(scope) -> str | None:
    """What :func:`~fast_a2a_app.mount_business_agents` registered for this path, if anything."""
    state = getattr(scope.get("app"), "state", None)
    policy = getattr(state, "fast_a2a_path_policy", None) if state is not None else None
    return policy(scope) if policy is not None else None


def jsonrpc_method(body: bytes) -> str | None:
    """The ``method`` of a JSON-RPC request body, or ``None`` (not JSON-RPC)."""
    import json

    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None
    method = payload.get("method") if isinstance(payload, dict) else None
    return method if isinstance(method, str) else None


async def _read_body(receive) -> bytes | None:
    """The whole request body, or ``None`` when the client disconnected."""
    chunks, more = [], True
    while more:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        chunks.append(message.get("body", b""))
        more = message.get("more_body", False)
    return b"".join(chunks)


def _replay(body: bytes, receive):
    """A ``receive`` that yields the already-read body once, then defers to the client."""
    sent = False

    async def replay():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay


def _json_bytes(obj) -> bytes:
    import json

    return json.dumps(obj).encode()


def _bearer_token(scope) -> str:
    """Extract the ``Authorization: Bearer`` token from an ASGI scope, or ``""``."""
    for name, value in scope.get("headers") or []:
        if name == b"authorization":
            raw = value.decode("latin-1")
            if raw[:7].lower() == "bearer ":
                return raw[7:].strip()
            return ""
    return ""


def install_auth(app: FastAPI, *, settings: OIDCSettings | None = None) -> OIDCSettings:
    """Install the bearer-token gate and the ``/api/auth-config`` route.

    Call once, right after creating the FastAPI app and before mounting the
    A2A server / UI, so the gate wraps everything.

    Args:
        app: the FastAPI application to secure.
        settings: explicit configuration. Defaults to
            :meth:`OIDCSettings.from_env`.

    Returns the resolved :class:`OIDCSettings` so the caller can branch on
    ``settings.enabled`` (e.g. to pass :func:`auth_ui_kwargs` to the UI).

    Raises:
        ValueError: only one of ``ENTRA_CLIENT_ID`` / ``ENTRA_TENANT_ID`` is set.
            Failing here keeps a half-configured deployment from starting open.
    """
    from ._bearer import BearerValidator

    settings = settings or OIDCSettings.from_env()
    if bool(settings.client_id) != bool(settings.tenant_id):
        raise ValueError(
            "Entra sign-in needs both ENTRA_CLIENT_ID and ENTRA_TENANT_ID; "
            "only one is set."
        )
    # Remember the resolved settings so build_a2a_app can stamp the agent card's
    # OAuth2 requirement without the author passing them through explicitly.
    global _INSTALLED_SETTINGS
    _INSTALLED_SETTINGS = settings
    log.info(
        "install_auth: Entra sign-in %s",
        "ON" if settings.enabled else "OFF (open access)",
    )

    @app.get("/api/auth-config")
    async def auth_config() -> dict:
        """Public: what the SPA needs to start the MSAL sign-in."""
        if not settings.enabled:
            return {"enabled": False}
        return {
            "enabled": True,
            "clientId": settings.client_id,
            "authority": settings.authority,
            "scopes": list(_LOGIN_SCOPES),
        }

    if settings.enabled:
        bearer = BearerValidator(settings.discovery_url, settings.client_id or "")
        log.info("install_auth: admitted callers: %s", ", ".join(sorted(settings.callers)))
        if settings.accepts_anonymous:
            log.info("install_auth: API prefixes admit anonymous callers — the network is the trust boundary")
        # Tenant tokens of any audience: business-agent management (always) and, unless turned off, the
        # extended-card call. Signature, issuer and expiry are verified as for every token.
        platform_bearer = BearerValidator(settings.discovery_url, settings.client_id or "", accept_any_audience=True)
        extended_card_bearer = None
        if settings.extended_card_any_audience:
            log.info("install_auth: the extended-card call accepts tenant tokens of any audience")
            extended_card_bearer = platform_bearer
        app.add_middleware(RequireAuthMiddleware, settings=settings, bearer=bearer,
                           extended_card_bearer=extended_card_bearer, platform_bearer=platform_bearer)
    return settings


def auth_ui_kwargs(
    settings: OIDCSettings | None = None,
    *,
    auth_config_url: str = "/api/auth-config",
) -> dict:
    """Return the ``build_a2a_ui`` kwargs that wire the UI's sign-in.

    When sign-in is enabled the UI loads ``auth_config_url``, signs the user in
    with MSAL.js and sends the ID token as a bearer. When it's disabled an empty
    dict is returned so the UI runs open with no auth UI::

        settings = install_auth(app)
        app.mount("/", build_a2a_ui(..., **auth_ui_kwargs(settings)))
    """
    settings = settings or OIDCSettings.from_env()
    if not settings.enabled:
        return {}
    return {"auth_config_url": auth_config_url}
