"""Low-level HTTP layer, the equivalent of TM1py's RestService."""

from __future__ import annotations

import json
from typing import Any, Optional
from urllib.parse import quote, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from pypaw.auth import AuthProvider
from pypaw.exceptions import PAWRestException


def odata_quote(value: str) -> str:
    """Escape a value for use inside an OData key literal: ``'it''s'``.

    Slashes stay as they are: PAW sits behind a web server that answers 404 to an
    encoded slash (``%2F``) in the URL path, so folder paths must keep a plain ``/``.
    """
    return quote(str(value).replace("'", "''"), safe="/")


class RestService:
    """Session handling and HTTP verbs against one PAW deployment.

    :param address: PAW host, with optional port (``paw.example.com:443``), or a full
        ``https://`` URL.
    :param auth: an :class:`~pypaw.auth.AuthProvider`.
    :param tenant: tenant id, required in multi-tenant deployments with API-key auth;
        requests then go to ``/api/<tenant>/v1/...``.
    """

    def __init__(
        self,
        address: str,
        auth: AuthProvider,
        tenant: Optional[str] = None,
        ssl: bool = True,
        verify: "bool | str" = True,
        timeout: Optional[float] = 120,
        connect_timeout: float = 10,
        retries: int = 3,
        proxies: Optional[dict] = None,
    ):
        if address.startswith(("http://", "https://")):
            self.root_url = address.rstrip("/")
        else:
            self.root_url = f"{'https' if ssl else 'http'}://{address.rstrip('/')}"
        self.tenant = tenant
        self.auth = auth
        self.timeout = timeout
        self.connect_timeout = connect_timeout
        self._s = requests.Session()
        self._s.auth = auth
        self._s.verify = verify
        self._s.headers.update({"Accept": "application/json"})
        if proxies:
            self._s.proxies.update(proxies)
        retry = Retry(
            total=retries,
            backoff_factor=0.5,
            status_forcelist=(502, 503, 504),
            allowed_methods=("GET", "PUT", "DELETE", "HEAD", "OPTIONS"),
        )
        self._s.mount("https://", HTTPAdapter(max_retries=retry))
        self._s.mount("http://", HTTPAdapter(max_retries=retry))
        auth.attach(self._s, self.root_url, verify)

    # url building ---------------------------------------------------------------
    @property
    def api_root(self) -> str:
        """``https://host/api/v1`` or ``https://host/api/<tenant>/v1``."""
        return f"{self.root_url}/api/{self.tenant}/v1" if self.tenant else f"{self.root_url}/api/v1"

    def url(self, path: str) -> str:
        """Turn ``/content/assets`` into an absolute URL under :attr:`api_root`."""
        if path.startswith(("http://", "https://")):
            # credentials go with every request: never send them to another server
            if urlsplit(path.lower())[:2] != urlsplit(self.root_url.lower())[:2]:
                raise ValueError(f"{path!r} is not on this PAW ({self.root_url}): refusing to send credentials there")
            return path
        return f"{self.api_root}/{path.lstrip('/')}"

    # verbs --------------------------------------------------------------------------
    def request(self, method: str, path: str, **kwargs) -> requests.Response:
        # fail fast on a wrong host or port, but give slow answers time to come
        kwargs.setdefault("timeout", (self.connect_timeout, self.timeout))
        url = self.url(path)
        response = self._s.request(method, url, **kwargs)
        if response.status_code == 401 and self.auth.relogin():
            # the session expired during a long run: log in again and retry once
            response = self._s.request(method, url, **kwargs)
        if "json" in response.headers.get("Content-Type", "").lower():
            # JSON is always UTF-8 (RFC 8259); PAW may announce or imply ISO-8859-1, which garbles accents
            response.encoding = "utf-8"
        self.verify_response(response)
        return response

    def GET(self, path: str, **kwargs) -> requests.Response:  # noqa: N802 (TM1py naming)
        return self.request("GET", path, **kwargs)

    def POST(self, path: str, json: Any = None, **kwargs) -> requests.Response:  # noqa: N802
        return self.request("POST", path, json=json, **kwargs)

    def PUT(self, path: str, json: Any = None, **kwargs) -> requests.Response:  # noqa: N802
        return self.request("PUT", path, json=json, **kwargs)

    def PATCH(self, path: str, json: Any = None, **kwargs) -> requests.Response:  # noqa: N802
        return self.request("PATCH", path, json=json, **kwargs)

    def DELETE(self, path: str, **kwargs) -> requests.Response:  # noqa: N802
        return self.request("DELETE", path, **kwargs)

    @staticmethod
    def verify_response(response: requests.Response) -> None:
        if response.ok:
            return
        try:
            body = response.json()
        except ValueError:
            body = None
        message = None
        if isinstance(body, dict):
            error = body.get("error")
            message = error.get("message") if isinstance(error, dict) else error
            message = message or body.get("message") or body.get("errorMessage")
        if not message:
            message = response.text
        if not isinstance(message, str):  # some PAW services nest objects in their error bodies
            message = json.dumps(message, ensure_ascii=False)
        raise PAWRestException(
            message=message[:2000],
            status_code=response.status_code,
            reason=response.reason,
            url=response.url,
            headers=response.headers,
        )

    def close(self) -> None:
        self._s.close()
