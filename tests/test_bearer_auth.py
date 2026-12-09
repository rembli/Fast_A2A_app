"""Bearer-token validation for the auth gate (0.9.0).

Validates ``fast_a2a_app._bearer.BearerValidator`` end-to-end with a self-signed
RSA key (no network): a token with the right audience + issuer is accepted; a
wrong audience, wrong issuer, expired token, or bad signature is rejected. Then
checks the gate admits a request carrying a valid bearer and 401s an invalid one.
"""

import asyncio
import time

import pytest
from authlib.jose import JsonWebKey, jwt

from fast_a2a_app._bearer import BearerValidator

ISSUER = "https://login.microsoftonline.com/tenant/v2.0"
AUD = "api://agent-app-id"


@pytest.fixture(scope="module")
def keys():
    key = JsonWebKey.generate_key("RSA", 2048, {"kid": "k1"}, is_private=True)
    jwks = {"keys": [key.as_dict(is_private=False)]}
    return key, jwks


def _token(key, *, aud=AUD, iss=ISSUER, exp_delta=3600, kid="k1"):
    now = int(time.time())
    header = {"alg": "RS256", "kid": kid}
    payload = {"iss": iss, "aud": aud, "sub": "user-1", "email": "u@x",
               "iat": now, "nbf": now, "exp": now + exp_delta}
    return jwt.encode(header, payload, key).decode("ascii")


def _validator(jwks):
    return BearerValidator(None, AUD, issuer=ISSUER, jwks=jwks)


def test_valid_token_accepted(keys):
    key, jwks = keys
    claims = asyncio.run(_validator(jwks).validate(_token(key)))
    assert claims and claims["sub"] == "user-1" and claims["email"] == "u@x"


def test_wrong_audience_rejected(keys):
    key, jwks = keys
    assert asyncio.run(_validator(jwks).validate(_token(key, aud="api://someone-else"))) is None


def _validator_any_aud(jwks):
    return BearerValidator(None, AUD, issuer=ISSUER, jwks=jwks, accept_any_audience=True)


def test_accept_any_audience_ignores_aud(keys):
    # Open/optional mode: a token minted for ANY audience is accepted (its profile
    # is read) as long as signature + issuer + expiry are valid.
    key, jwks = keys
    claims = asyncio.run(_validator_any_aud(jwks).validate(_token(key, aud="api://some-other-app")))
    assert claims and claims["sub"] == "user-1" and claims["email"] == "u@x"


def test_accept_any_audience_still_enforces_issuer_expiry_signature(keys):
    key, jwks = keys
    v = _validator_any_aud(jwks)
    assert asyncio.run(v.validate(_token(key, iss="https://evil/v2.0"))) is None   # wrong issuer
    assert asyncio.run(v.validate(_token(key, exp_delta=-10))) is None             # expired
    other = JsonWebKey.generate_key("RSA", 2048, {"kid": "k1"}, is_private=True)
    assert asyncio.run(v.validate(_token(other, aud="api://whatever"))) is None    # bad signature


def test_wrong_issuer_rejected(keys):
    key, jwks = keys
    assert asyncio.run(_validator(jwks).validate(_token(key, iss="https://evil/v2.0"))) is None


def test_expired_token_rejected(keys):
    key, jwks = keys
    assert asyncio.run(_validator(jwks).validate(_token(key, exp_delta=-10))) is None


def test_bad_signature_rejected(keys):
    _key, jwks = keys
    other = JsonWebKey.generate_key("RSA", 2048, {"kid": "k1"}, is_private=True)
    forged = _token(other)  # signed by a key not in the JWKS
    assert asyncio.run(_validator(jwks).validate(forged)) is None


def test_garbage_token_rejected(keys):
    _key, jwks = keys
    assert asyncio.run(_validator(jwks).validate("not-a-jwt")) is None
    assert asyncio.run(_validator(jwks).validate("")) is None


# --- gate integration -------------------------------------------------------

from fast_a2a_app.auth import OIDCSettings, RequireAuthMiddleware


def _run_gate(mw, path, headers=None, *, capture=None):
    scope = {"type": "http", "path": path,
             "headers": [(k.encode(), v.encode()) for k, v in (headers or {}).items()]}
    status = {}
    async def receive():
        return {"type": "http.request"}
    async def send(msg):
        if msg["type"] == "http.response.start":
            status["code"] = msg["status"]
            status["headers"] = {k.decode(): v.decode() for k, v in msg["headers"]}
    asyncio.run(mw(scope, receive, send))
    if capture is not None:
        capture.update(scope=scope, headers=status.get("headers", {}))
    return status.get("code")


def _inner_ok(seen=None):
    async def inner(scope, receive, send):
        if seen is not None:
            seen.append(scope)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    return inner


_DISCOVERY = "https://login.microsoftonline.com/tenant/v2.0/.well-known/openid-configuration"
_SETTINGS = OIDCSettings(client_id=AUD, tenant_id="tenant")


def test_gate_admits_valid_bearer_and_blocks_invalid(keys):
    key, jwks = keys
    seen = []
    mw = RequireAuthMiddleware(_inner_ok(seen), _SETTINGS, bearer=_validator(jwks))

    assert _run_gate(mw, "/a2a", {"authorization": f"Bearer {_token(key)}"}) == 200
    assert len(seen) == 1
    assert seen[0]["state"]["user"] == {"sub": "user-1", "name": None, "email": "u@x"}
    assert _run_gate(mw, "/a2a", {"authorization": "Bearer bad"}) == 401
    assert _run_gate(mw, "/a2a", {}) == 401  # no token at all
    assert len(seen) == 1  # rejected requests never reach the app


def test_gate_401_carries_rfc6750_challenge(keys):
    _key, jwks = keys
    mw = RequireAuthMiddleware(_inner_ok(), _SETTINGS, bearer=_validator(jwks))
    out: dict = {}
    assert _run_gate(mw, "/a2a", {}, capture=out) == 401
    challenge = out["headers"]["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert f'resource="{AUD}"' in challenge
    assert f'scope="{AUD}/.default"' in challenge
    assert f'authorization_uri="{_DISCOVERY}"' in challenge


def test_gate_challenge_advertises_user_scope_in_user_flow(keys):
    _key, jwks = keys
    settings = OIDCSettings(client_id=AUD, tenant_id="tenant", bearer_flow="user")
    mw = RequireAuthMiddleware(_inner_ok(), settings, bearer=_validator(jwks))
    out: dict = {}
    _run_gate(mw, "/a2a", {}, capture=out)
    assert f'scope="{AUD}/access_as_user"' in out["headers"]["www-authenticate"]


def test_gate_open_mode_admits_anonymous_api_but_not_other_paths(keys):
    _key, jwks = keys
    settings = OIDCSettings(client_id=AUD, tenant_id="tenant", bearer_optional=True)
    mw = RequireAuthMiddleware(_inner_ok(), settings, bearer=_validator(jwks))
    assert _run_gate(mw, "/a2a", {}) == 200
    assert _run_gate(mw, "/api/tasks", {}) == 200
    assert _run_gate(mw, "/secret", {}) == 401  # not under an API prefix


def test_gate_public_paths_need_no_bearer(keys):
    _key, jwks = keys
    mw = RequireAuthMiddleware(_inner_ok(), _SETTINGS, bearer=_validator(jwks))
    for path in ("/health", "/ready", "/api/auth-config", "/", "/vendor/msal-browser.min.js"):
        assert _run_gate(mw, path, {}) == 200, path
