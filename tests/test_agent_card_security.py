"""Agent-card OAuth2 security advertisement (``apply_agent_card_security``).

The card advertises exactly the caller kinds the agent admits (``OIDCSettings.callers``):
an ``entra-app`` client-credentials scheme for application callers, an ``entra-user``
authorization-code scheme for delegated callers, one security requirement per scheme
(alternatives), and an EMPTY requirement when anonymous callers are admitted. Without
sign-in enabled, or when the author already declared security, the card is left untouched.
"""

from a2a.types import AgentCapabilities, AgentCard, SecurityScheme

from fast_a2a_app.auth import OIDCSettings, apply_agent_card_security

_TENANT = "e8701075-0d9e-4ea1-991d-5a0d110a5d29"
_CLIENT = "c0f9c2a6-95dd-4210-bce0-f7a65c80b0f1"
_ENTRA_DISCOVERY = f"https://login.microsoftonline.com/{_TENANT}/v2.0/.well-known/openid-configuration"
_APP_SCOPE = f"{_CLIENT}/.default"
_USER_SCOPE = f"{_CLIENT}/access_as_user"


def _card(name="Agent"):
    return AgentCard(name=name, version="1.0.0", capabilities=AgentCapabilities(streaming=True))


def _settings(**over):
    base = {"client_id": _CLIENT, "tenant_id": _TENANT}
    base.update(over)
    return OIDCSettings(**base)


def _requirements(card):
    return [dict((k, list(v.list)) for k, v in r.schemes.items()) for r in card.security_requirements]


def test_default_advertises_app_and_user_as_alternatives():
    card = apply_agent_card_security(_card("Data Analysis Agent"), _settings())
    assert set(card.security_schemes.keys()) == {"entra-app", "entra-user"}
    app = card.security_schemes["entra-app"].oauth2_security_scheme
    assert _APP_SCOPE in app.flows.client_credentials.scopes
    assert app.flows.client_credentials.token_url == f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/token"
    assert app.oauth2_metadata_url == _ENTRA_DISCOVERY
    assert not app.flows.HasField("authorization_code")
    user = card.security_schemes["entra-user"].oauth2_security_scheme
    assert _USER_SCOPE in user.flows.authorization_code.scopes
    assert user.flows.authorization_code.authorization_url.endswith("/oauth2/v2.0/authorize")
    assert not user.flows.HasField("client_credentials")
    # One requirement per scheme: a caller satisfies either.
    assert _requirements(card) == [{"entra-app": [_APP_SCOPE]}, {"entra-user": [_USER_SCOPE]}]


def test_app_only():
    card = apply_agent_card_security(_card(), _settings(callers={"app"}))
    assert set(card.security_schemes.keys()) == {"entra-app"}
    assert _requirements(card) == [{"entra-app": [_APP_SCOPE]}]


def test_user_only_with_custom_scope_name():
    card = apply_agent_card_security(_card("Status Agent"), _settings(callers={"user"}, bearer_user_scope="Agent.Call"))
    assert set(card.security_schemes.keys()) == {"entra-user"}
    assert _requirements(card) == [{"entra-user": [f"{_CLIENT}/Agent.Call"]}]


def test_anonymous_is_an_empty_requirement():
    # anonymous + app: the empty requirement says "no auth is also fine".
    card = apply_agent_card_security(_card(), _settings(callers={"anonymous", "app"}))
    assert set(card.security_schemes.keys()) == {"entra-app"}
    assert _requirements(card) == [{"entra-app": [_APP_SCOPE]}, {}]
    # anonymous only: no schemes, just the empty requirement.
    card = apply_agent_card_security(_card(), _settings(callers={"anonymous"}))
    assert len(card.security_schemes) == 0 and _requirements(card) == [{}]


def test_deprecated_flow_and_optional_still_shape_the_card():
    card = apply_agent_card_security(_card(), _settings(bearer_flow="user"))
    assert set(card.security_schemes.keys()) == {"entra-user"}
    card = apply_agent_card_security(_card(), _settings(bearer_flow="app", bearer_optional=True))
    assert _requirements(card) == [{"entra-app": [_APP_SCOPE]}, {}]


def test_noop_when_sign_in_disabled():
    card = apply_agent_card_security(_card(), OIDCSettings())
    assert len(card.security_schemes) == 0
    assert len(card.security_requirements) == 0


def test_respects_author_declared_security():
    card = _card()
    card.security_schemes["custom"].CopyFrom(SecurityScheme())
    apply_agent_card_security(card, _settings())
    assert set(card.security_schemes.keys()) == {"custom"}


def test_idempotent():
    card = apply_agent_card_security(_card(), _settings())
    apply_agent_card_security(card, _settings())
    assert len(card.security_requirements) == 2
    assert set(card.security_schemes.keys()) == {"entra-app", "entra-user"}
