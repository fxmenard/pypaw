"""Authentication providers for the PAW REST API.

PAW (2.1.21+/3.1.8+) secures its REST API with OAuth 2.0. IBM only supports the
*interactive* authorization-code flow (scope ``v0userContext``); client-credentials
grants are refused. Planning Analytics as a Service additionally accepts a
Planning Analytics API key (HTTP Basic, user ``apikey``) with the tenant id in the path.

Every provider is a ``requests.auth.AuthBase``, so it can be attached to any
``requests.Session``. Providers that hold a bearer token also expose
``get_token()``, a zero-argument callable that TM1py accepts as ``access_token``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlencode, urlparse

import requests
from requests.auth import AuthBase, HTTPBasicAuth

from pypaw.exceptions import PAWAuthenticationException

OAUTH_SCOPE = "v0userContext"


class AuthProvider(AuthBase):
    """Base class: adds credentials to each outgoing request."""

    def attach(self, session: requests.Session, root_url: str, verify: "bool | str" = True) -> None:
        """Called once by RestService with its session; session-based providers log in here."""

    def get_token(self) -> Optional[str]:
        """Return a bearer token, or None for providers that do not use one."""
        return None

    def relogin(self) -> bool:
        """Log in again after the server ended the session; True if a retry makes sense."""
        return False

    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        token = self.get_token()
        if token:
            request.headers["Authorization"] = f"Bearer {token}"
        return request


class BearerTokenAuth(AuthProvider):
    """A token obtained elsewhere: a string, or a callable returning one."""

    def __init__(self, token: "str | Callable[[], str]"):
        self._token = token

    def get_token(self) -> str:
        token = self._token() if callable(self._token) else self._token
        if not token:
            raise PAWAuthenticationException("No bearer token available")
        return token


class ApiKeyAuth(AuthProvider):
    """Planning Analytics as a Service API key (HTTP Basic with user ``apikey``).

    The tenant id must then be part of the URL: pass ``tenant=`` to PAWService.
    """

    def __init__(self, api_key: str):
        self.api_key = api_key
        self._basic = HTTPBasicAuth("apikey", api_key)

    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        return self._basic(request)


class SessionLogin(AuthProvider):
    """Log in like the PAW web UI does (``POST /login``) and reuse its session cookies.

    For PAW deployments without OAuth (or before an OAuth client is configured):
    ``PAAuthMode=tm1`` (TM1 / LDAP / AD accounts) or ``cam`` (pass ``namespace``).
    PAW answers with session cookies and a CSRF token, which is sent back as the
    ``x-csrf-token`` header on requests that change data.

    Experimental: the ``/login`` contract is not part of IBM's documented REST API.
    """

    CSRF_COOKIE = "ba-sso-csrf"

    def __init__(self, user: str, password: str, namespace: Optional[str] = None, login_path: str = "/login"):
        self.user = user
        self._password = password
        self.namespace = namespace
        self.login_path = login_path
        self.csrf_token: Optional[str] = None
        self._session: Optional[requests.Session] = None
        self._root_url = ""
        self._verify: "bool | str" = True

    def attach(self, session: requests.Session, root_url: str, verify: "bool | str" = True) -> None:
        self._session, self._root_url, self._verify = session, root_url, verify
        self._login()

    def relogin(self) -> bool:
        """PAW ended the session (expired or logged out): log in again with the same account."""
        if self._session is None:
            return False
        self._session.cookies.clear()
        self.csrf_token = None
        self._login()
        return True

    def _login(self) -> None:
        session, root_url, verify = self._session, self._root_url, self._verify
        body = {"username": self.user, "password": self._password}
        if self.namespace:
            body["namespace"] = self.namespace
        response = session.post(
            f"{root_url}{self.login_path}", json=body, auth=_NoAuth(), verify=verify, timeout=(10, 60)
        )
        if not response.ok:
            raise PAWAuthenticationException(f"Login failed ({response.status_code}): {response.text[:300]}")
        self.csrf_token = response.headers.get("x-csrf-token") or session.cookies.get(self.CSRF_COOKIE)
        if not session.cookies:
            raise PAWAuthenticationException("Login answered but set no session cookie")

    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        token = self.csrf_token or (self._session.cookies.get(self.CSRF_COOKIE) if self._session else None)
        if token:
            request.headers["x-csrf-token"] = token
            # the web UI sends the same value as ba-sso-authenticity (IBM content services docs)
            request.headers["ba-sso-authenticity"] = token
        return request


class _NoAuth(AuthBase):
    """Stops the session's own auth from running on the login request itself."""

    def __call__(self, request):
        return request


def _write_private(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` readable by its owner only, from the first byte.

    The file is created with mode 0600 (its folder 0700) under a temporary name, then
    moved over ``path``, so the token is never readable with default permissions, not
    even briefly. On Windows these modes do not keep other users out: the folder's
    access rights do (a user profile folder is private by default).
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.unlink(missing_ok=True)  # a leftover could carry wider permissions
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class OAuthAuthorizationCode(AuthProvider):
    """OAuth 2.0 authorization-code flow against PAW's own authorization server.

    The first call opens the user's browser on ``/oauth2/authorize`` and listens on
    the loopback ``redirect_uri`` (which must be registered in PAW > Administration >
    Integrations). Tokens are refreshed with the refresh token when PAW issues one,
    and can be cached in a JSON file so scripts only prompt once. Unattended scripts
    should pass ``interactive=False``: when no token can be refreshed they then fail
    with a clear message instead of waiting for a browser sign-in.
    """

    def __init__(
        self,
        paw_url: str,
        client_id: str,
        client_secret: Optional[str] = None,
        redirect_uri: str = "http://localhost:8765/callback",
        scope: str = OAUTH_SCOPE,
        token_cache: "str | os.PathLike | None" = None,
        open_browser: bool = True,
        use_pkce: bool = True,
        timeout: float = 120,
        verify: "bool | str" = True,
        interactive: bool = True,
    ):
        self.paw_url = paw_url.rstrip("/")
        self.interactive = interactive
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.scope = scope
        self.token_cache = Path(token_cache).expanduser() if token_cache else None
        self.open_browser = open_browser
        self.use_pkce = use_pkce
        self.timeout = timeout
        self.verify = verify
        self._lock = threading.Lock()
        self._token: dict = self._load_cache()

    # endpoints -------------------------------------------------------------
    @property
    def authorize_url(self) -> str:
        return f"{self.paw_url}/oauth2/authorize"

    @property
    def token_url(self) -> str:
        return f"{self.paw_url}/oauth2/token"

    # public ------------------------------------------------------------------
    def get_token(self) -> str:
        with self._lock:
            if self._token and not self._expired():
                return self._token["access_token"]
            if self._token.get("refresh_token"):
                try:
                    self._refresh()
                    return self._token["access_token"]
                except PAWAuthenticationException:
                    self._token = {}
            if not self.interactive:
                raise PAWAuthenticationException(
                    "No valid OAuth token and interactive=False: sign in once interactively to fill "
                    f"the token cache{f' ({self.token_cache})' if self.token_cache else ''}, then run again"
                )
            self._interactive_login()
            return self._token["access_token"]

    def logout(self) -> None:
        """Forget the tokens (memory and cache file)."""
        with self._lock:
            self._token = {}
            if self.token_cache and self.token_cache.exists():
                self.token_cache.unlink()

    # flow ----------------------------------------------------------------------
    def build_authorization_url(self, state: str, code_challenge: Optional[str] = None) -> str:
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": self.scope,
            "state": state,
        }
        if code_challenge:
            params.update(code_challenge=code_challenge, code_challenge_method="S256")
        return f"{self.authorize_url}?{urlencode(params)}"

    def exchange_code(self, code: str, code_verifier: Optional[str] = None) -> dict:
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri}
        if code_verifier:
            data["code_verifier"] = code_verifier
        self._store(self._post_token(data))
        return self._token

    def _interactive_login(self) -> None:
        state = secrets.token_urlsafe(16)
        verifier = challenge = None
        if self.use_pkce:
            verifier = secrets.token_urlsafe(64)
            digest = hashlib.sha256(verifier.encode("ascii")).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        url = self.build_authorization_url(state, challenge)
        code = _wait_for_code(url, self.redirect_uri, state, self.open_browser, self.timeout)
        self.exchange_code(code, verifier)

    def _refresh(self) -> None:
        data = {"grant_type": "refresh_token", "refresh_token": self._token["refresh_token"]}
        self._store(self._post_token(data), keep_refresh=True)

    def _post_token(self, data: dict) -> dict:
        auth = None
        if self.client_secret:
            auth = HTTPBasicAuth(self.client_id, self.client_secret)
        else:
            data = {**data, "client_id": self.client_id}
        response = requests.post(self.token_url, data=data, auth=auth, verify=self.verify, timeout=60)
        if not response.ok:
            raise PAWAuthenticationException(f"Token request failed ({response.status_code}): {response.text[:500]}")
        return response.json()

    # token storage ---------------------------------------------------------------
    def _expired(self, margin: int = 60) -> bool:
        return time.time() >= self._token.get("expires_at", 0) - margin

    def _store(self, token: dict, keep_refresh: bool = False) -> None:
        if keep_refresh and "refresh_token" not in token and self._token.get("refresh_token"):
            token["refresh_token"] = self._token["refresh_token"]
        token["expires_at"] = time.time() + int(token.get("expires_in", 3600))
        self._token = token
        if self.token_cache:
            _write_private(self.token_cache, json.dumps(token))

    def _load_cache(self) -> dict:
        if self.token_cache and self.token_cache.exists():
            try:
                return json.loads(self.token_cache.read_text())
            except (OSError, ValueError):
                return {}
        return {}


def _wait_for_code(auth_url: str, redirect_uri: str, state: str, open_browser: bool, timeout: float) -> str:
    """Serve the loopback redirect URI once and return the authorization code."""
    parsed = urlparse(redirect_uri)
    if parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise PAWAuthenticationException("redirect_uri must be a loopback address (localhost) for scripts")
    result: dict = {}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (http.server API)
            query = parse_qs(urlparse(self.path).query)
            if urlparse(self.path).path != (parsed.path or "/"):
                self.send_response(404)
                self.end_headers()
                return
            result.update({k: v[0] for k, v in query.items()})
            ok = "code" in result and result.get("state") == state
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            message = "Authentication complete. You can close this window." if ok else "Authentication failed."
            self.wfile.write(f"<html><body><p>{message}</p></body></html>".encode())

        def log_message(self, *args):
            pass

    server = HTTPServer((parsed.hostname, parsed.port or 80), _Handler)
    # wait in short slices so Ctrl+C works (on Windows a long blocking wait ignores it)
    server.timeout = 1
    if open_browser:
        webbrowser.open(auth_url)
    print(f"Open this URL to sign in to Planning Analytics Workspace:\n{auth_url}")
    print(f"Waiting up to {timeout:.0f}s for the browser to come back (Ctrl+C to cancel)...")
    deadline = time.monotonic() + timeout
    try:
        while not result and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()

    if not result:
        raise PAWAuthenticationException(
            f"No answer from the browser within {timeout:.0f}s: check the client id and the login page"
        )
    if "error" in result:
        raise PAWAuthenticationException(f"Authorization refused: {result.get('error_description', result['error'])}")
    if result.get("state") != state:
        raise PAWAuthenticationException("OAuth state mismatch: possible CSRF, login aborted")
    if "code" not in result:
        raise PAWAuthenticationException("No authorization code received (timeout?)")
    return result["code"]
