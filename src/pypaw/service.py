"""PAWService: the single entry point, like TM1py's TM1Service."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Optional

from pypaw.auth import ApiKeyAuth, AuthProvider, BearerTokenAuth, OAuthAuthorizationCode, SessionLogin
from pypaw.rest import RestService
from pypaw.services import ContentService, DatabaseService, GroupService, UserService
from pypaw.services.tm1 import connect_tm1

if TYPE_CHECKING:  # pragma: no cover
    from TM1py import TM1Service


class PAWService:
    """Connect to Planning Analytics Workspace.

    Pick one way to authenticate:

    * ``client_id`` (+ ``client_secret``): OAuth authorization-code flow, opens a browser once
      (``interactive=False`` for unattended scripts: fail instead of opening a browser);
    * ``access_token``: a bearer token (string or callable) you already have;
    * ``api_key`` + ``tenant``: Planning Analytics as a Service API key;
    * ``user`` + ``password`` (+ ``namespace`` for CAM): log in like the web UI (experimental);
    * ``auth``: any :class:`~pypaw.auth.AuthProvider`.

    >>> with PAWService("paw.example.com", client_id="...", client_secret="...",
    ...                 token_cache="~/.pypaw/token.json") as paw:
    ...     for book in paw.content.get_books("shared/Finance"):
    ...         print(book.name)
    """

    def __init__(
        self,
        address: str,
        *,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        redirect_uri: str = "http://localhost:8765/callback",
        token_cache: Optional[str] = None,
        access_token: "str | Callable[[], str] | None" = None,
        api_key: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
        namespace: Optional[str] = None,
        tenant: Optional[str] = None,
        auth: Optional[AuthProvider] = None,
        ssl: bool = True,
        verify: "bool | str" = True,
        timeout: Optional[float] = 120,
        interactive: bool = True,
        **rest_kwargs,
    ):
        if auth is None and user is not None:
            if client_id or access_token or api_key:
                raise ValueError("Give exactly one of client_id (OAuth), access_token, api_key, user or auth")
            auth = SessionLogin(user, password or "", namespace)
        if auth is None:
            auth = self._build_auth(
                address, ssl, verify, client_id, client_secret, redirect_uri, token_cache, access_token, api_key
            )
            if isinstance(auth, OAuthAuthorizationCode):
                auth.interactive = interactive
        self._rest = RestService(address, auth, tenant=tenant, ssl=ssl, verify=verify, timeout=timeout, **rest_kwargs)
        self.content = ContentService(self._rest)
        self.databases = DatabaseService(self._rest)
        self.users = UserService(self._rest)
        self.groups = GroupService(self._rest)
        from pypaw.packages import PackageService  # local: packages builds on the services above

        self.packages = PackageService(self)
        from pypaw.applications import ApplicationService

        self.applications = ApplicationService(self)

    @staticmethod
    def _build_auth(address, ssl, verify, client_id, client_secret, redirect_uri, token_cache, access_token, api_key):
        chosen = [x is not None for x in (client_id, access_token, api_key)]
        if sum(chosen) != 1:
            raise ValueError("Give exactly one of client_id (OAuth), access_token, api_key, user or auth")
        if access_token is not None:
            return BearerTokenAuth(access_token)
        if api_key is not None:
            return ApiKeyAuth(api_key)
        url = address if address.startswith(("http://", "https://")) else f"{'https' if ssl else 'http'}://{address}"
        return OAuthAuthorizationCode(
            url, client_id, client_secret, redirect_uri=redirect_uri, token_cache=token_cache, verify=verify
        )

    @property
    def rest(self) -> RestService:
        """The low-level HTTP layer, for endpoints pypaw does not wrap yet."""
        return self._rest

    def tm1(self, database: str, **tm1py_kwargs) -> "TM1Service":
        """A TM1py ``TM1Service`` connected to ``database`` through PAW (needs ``pypaw[tm1py]``)."""
        return connect_tm1(self._rest, database, **tm1py_kwargs)

    def logout(self) -> None:
        self._rest.close()

    def __enter__(self) -> "PAWService":
        return self

    def __exit__(self, *exc) -> None:
        self.logout()
