"""Bearer-token validation for the auth gate.

The gate (``RequireAuthMiddleware``) admits a request only when it carries a
valid ``Authorization: Bearer <jwt>``. The browser sends the Entra ID token it
obtained at sign-in; a backend caller that shares that login sends the same
token, so no browser is needed.

The token's signature (provider JWKS), issuer, audience, and expiry are verified.
The audience is the configured client id, unless ``accept_any_audience`` is set.
Keys come from the OpenID discovery document, are cached in memory, and are
refetched when an unknown ``kid`` appears (provider rotation).
"""
from __future__ import annotations

import logging
import time

import httpx
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

log = logging.getLogger("fast_a2a_app.auth")

# Only RS256 (what Entra and the common OIDC providers sign access tokens with).
_ALGORITHMS = ["RS256"]
_JWKS_MIN_REFETCH_S = 60  # don't hammer the JWKS endpoint on a burst of bad kids


class BearerValidator:
    """Validates provider-issued access tokens against a fixed audience.

    ``discovery_url`` is the OIDC ``.well-known`` document; ``issuer`` and the
    JWKS URI are read from it (``issuer`` may be overridden). Construct with
    ``issuer`` + ``jwks`` pre-set to bypass network (tests).
    """

    def __init__(self, discovery_url: str | None, audience: str, *,
                 issuer: str | None = None, jwks: dict | None = None,
                 accept_any_audience: bool = False) -> None:
        self._discovery_url = discovery_url
        self._audience = audience
        # When True the ``aud`` claim is NOT checked — signature, issuer and expiry
        # still are. Used by the optional/open bearer mode to read a caller's
        # profile from a token minted for any audience (e.g. a different app in the
        # same tenant). Off by default: normal mode pins the audience.
        self._accept_any_audience = accept_any_audience
        self._issuer = issuer
        self._jwks_uri: str | None = None
        self._keyset = KeySet.import_key_set(jwks) if jwks else None
        self._fetched_at = 0.0

    async def _load_metadata(self, client: httpx.AsyncClient) -> None:
        if self._issuer and self._jwks_uri:
            return
        if not self._discovery_url:
            raise RuntimeError("bearer validation needs a discovery_url or an explicit issuer+jwks")
        resp = await client.get(self._discovery_url)
        resp.raise_for_status()
        meta = resp.json()
        self._issuer = self._issuer or meta.get("issuer")
        self._jwks_uri = meta.get("jwks_uri")

    async def _ensure_keys(self, *, kid: str | None = None) -> None:
        # Refetch when we have no keys, or an unknown kid shows up (rotation) —
        # rate-limited so a storm of bad tokens can't trigger a fetch storm.
        have_kid = False
        if self._keyset is not None and kid:
            try:
                have_kid = self._keyset.get_by_kid(kid) is not None
            except (ValueError, KeyError, JoseError):
                have_kid = False
        if self._keyset is not None and (kid is None or have_kid):
            return
        if time.monotonic() - self._fetched_at < _JWKS_MIN_REFETCH_S and self._keyset is not None:
            return
        async with httpx.AsyncClient(timeout=10.0) as client:
            await self._load_metadata(client)
            resp = await client.get(self._jwks_uri)
            resp.raise_for_status()
            self._keyset = KeySet.import_key_set(resp.json())
            self._fetched_at = time.monotonic()

    async def validate(self, token: str) -> dict | None:
        """Return the token's claims if valid for this audience, else ``None``."""
        if not token:
            return None
        try:
            kid = _peek_kid(token)
            await self._ensure_keys(kid=kid)
            options = {
                "iss": {"essential": True, "values": [self._issuer]} if self._issuer else {},
                "exp": {"essential": True},
            }
            # Pin the audience unless this validator was asked to accept any (the
            # open/optional mode, where the token is only a profile, not a grant).
            if not self._accept_any_audience:
                options["aud"] = {"essential": True, "value": self._audience}
            decoded = jwt.decode(token, self._keyset, algorithms=_ALGORITHMS)
            # exp/nbf/iat + the options above; raises on failure
            jwt.JWTClaimsRegistry(**options).validate(decoded.claims)
            return dict(decoded.claims)
        except (JoseError, httpx.HTTPError, ValueError, KeyError) as exc:
            log.info("bearer token rejected: %s", exc)
            return None


def _peek_kid(token: str) -> str | None:
    """Read the ``kid`` from a JWT header without verifying (to pick the key)."""
    import base64
    import json

    try:
        header_b64 = token.split(".", 1)[0]
        pad = "=" * (-len(header_b64) % 4)
        return json.loads(base64.urlsafe_b64decode(header_b64 + pad)).get("kid")
    except Exception:  # noqa: BLE001 — malformed header → let decode reject it
        return None
