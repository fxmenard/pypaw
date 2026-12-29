import json
import time
from urllib.parse import parse_qs, urlparse

import pytest
import responses

from pypaw import OAuthAuthorizationCode, PAWAuthenticationException, PAWService

TOKEN_URL = "https://paw.example.com/oauth2/token"


def make(tmp_path=None, **kw):
    cache = tmp_path / "token.json" if tmp_path else None
    return OAuthAuthorizationCode("https://paw.example.com", "cid", "secret", token_cache=cache, **kw)


def test_authorization_url_has_scope_state_and_pkce():
    url = make().build_authorization_url("st", "challenge")
    q = parse_qs(urlparse(url).query)
    assert url.startswith("https://paw.example.com/oauth2/authorize?")
    assert q["scope"] == ["v0userContext"] and q["state"] == ["st"]
    assert q["code_challenge_method"] == ["S256"]


@responses.activate
def test_exchange_code_and_cache(tmp_path):
    responses.post(TOKEN_URL, json={"access_token": "A", "refresh_token": "R", "expires_in": 3600})
    auth = make(tmp_path)
    auth.exchange_code("code123", "verifier")
    assert auth.get_token() == "A"
    body = parse_qs(responses.calls[0].request.body)
    assert body["grant_type"] == ["authorization_code"] and body["code_verifier"] == ["verifier"]
    # a new provider reads the cache and does not prompt
    assert make(tmp_path).get_token() == "A"


@responses.activate
def test_refresh_when_expired(tmp_path):
    (tmp_path / "token.json").write_text(
        json.dumps({"access_token": "old", "refresh_token": "R", "expires_at": time.time() - 10})
    )
    responses.post(TOKEN_URL, json={"access_token": "new", "expires_in": 3600})
    auth = make(tmp_path)
    assert auth.get_token() == "new"
    assert auth._token["refresh_token"] == "R"


@responses.activate
def test_token_error_raises():
    responses.post(TOKEN_URL, status=400, json={"error": "invalid_grant"})
    with pytest.raises(PAWAuthenticationException):
        make().exchange_code("bad")


def test_service_requires_exactly_one_auth():
    with pytest.raises(ValueError):
        PAWService("paw.example.com")
    with pytest.raises(ValueError):
        PAWService("paw.example.com", access_token="t", api_key="k")


@responses.activate
def test_session_login_sends_csrf_on_requests():
    responses.post(
        "https://paw.example.com/login",
        headers={"Set-Cookie": "paSession=abc; Path=/", "x-csrf-token": "csrf1"},
        json={},
    )
    responses.post("https://paw.example.com/api/v1/content/assets(path='shared')/assets", json={"id": "1"})
    paw = PAWService("paw.example.com", user="me", password="pw")
    paw.content.create_folder("X")
    login, create = responses.calls
    assert json.loads(login.request.body) == {"username": "me", "password": "pw"}
    assert create.request.headers["x-csrf-token"] == "csrf1"
    assert "paSession=abc" in create.request.headers["Cookie"]


@responses.activate
def test_session_login_failure_raises():
    responses.post("https://paw.example.com/login", status=401)
    with pytest.raises(PAWAuthenticationException):
        PAWService("paw.example.com", user="me", password="bad")


def test_token_cache_is_private_from_the_start(tmp_path):
    import os
    import stat

    from pypaw.auth import _write_private

    path = tmp_path / "cache" / "token.json"
    _write_private(path, '{"access_token": "x"}')
    assert path.read_text(encoding="utf-8") == '{"access_token": "x"}'
    assert [p.name for p in path.parent.iterdir()] == ["token.json"]
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


@responses.activate
def test_session_login_logs_in_again_when_the_session_expires():
    responses.post(
        "https://paw.example.com/login",
        headers={"Set-Cookie": "paSession=abc; Path=/", "x-csrf-token": "csrf1"},
        json={},
    )
    url = "https://paw.example.com/api/v1/useradmin/users/me"
    responses.get(url, status=401, json={"authenticate": {"location": "/login"}})
    responses.get(url, json={"id": "U1", "loginId": "me"})
    paw = PAWService("paw.example.com", user="me", password="pw")
    assert paw.users.get_current().id == "U1"
    assert [c.request.url for c in responses.calls].count("https://paw.example.com/login") == 2


@responses.activate
def test_oauth_without_a_token_fails_instead_of_opening_a_browser(tmp_path):
    auth = make(tmp_path, interactive=False)
    with pytest.raises(PAWAuthenticationException, match="interactive"):
        auth.get_token()


def test_rest_refuses_absolute_urls_on_another_server():
    paw = PAWService("paw.example.com", access_token="t")
    assert paw.rest.url("https://PAW.example.com/neo/x") == "https://PAW.example.com/neo/x"
    with pytest.raises(ValueError, match="not on this PAW"):
        paw.rest.url("https://evil.example.net/steal")
