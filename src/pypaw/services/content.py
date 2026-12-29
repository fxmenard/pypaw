"""Workspace content: books, views, folders (PAW 2.1.21+ / 3.1.8+)."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote

from pypaw.exceptions import PAWRestException
from pypaw.objects import Asset
from pypaw.rest import odata_quote
from pypaw.services.base import ObjectService, strict_value_list, value_list


def clean_content(content: Any) -> Any:
    """An asset specification ready to send back: OData annotations (``@odata.context``) removed."""
    if isinstance(content, dict):
        return {k: v for k, v in content.items() if not str(k).startswith("@odata.")}
    return content


class ContentService(ObjectService):
    """``/api/v1/content``: list, read, create, update and delete Workspace assets.

    Paths take the form PAW shows in its UI: ``shared``, ``shared/Finance``,
    ``.personal/...``. A leading ``/`` is optional.

    Some PAW versions (seen on 2.1.25) answer 404 on ``/api/v1/content`` for any path
    below the top level, while the older ``/pacontent/v1`` service finds it when the
    slashes are double-encoded (``%252F``). Path lookups fall back to it on a 404.
    """

    base_path = "content"

    # path lookups -------------------------------------------------------------------
    def _legacy_path_url(self, path: str, suffix: str = "") -> str:
        literal = "/" + path.strip("/")
        encoded = quote(literal.replace("'", "''"), safe="").replace("%2F", "%252F")
        return f"{self._rest.root_url}/pacontent/v1/Assets(path='{encoded}'){suffix}"

    def _get_by_path(self, path: str, suffix: str = "", params: Optional[dict] = None) -> Any:
        url = self._path(f"assets(path='{odata_quote(path.strip('/'))}'){suffix}")
        try:
            return self._rest.GET(url, params=params).json()
        except PAWRestException as e:
            if e.status_code != 404 or "/" not in path.strip("/"):
                raise
        legacy_suffix = suffix.replace("/assets", "/Assets")
        return self._rest.GET(self._legacy_path_url(path, legacy_suffix), params=params).json()

    # read ---------------------------------------------------------------------------
    def get(self, asset_id: str, include_content: bool = False) -> Asset:
        path = self._path(f"assets('{odata_quote(asset_id)}')")
        params = {"$expand": "content"} if include_content else None
        return Asset.from_dict(self._rest.GET(path, params=params).json())

    def get_by_path(self, path: str, include_content: bool = False) -> Asset:
        params = {"$expand": "content"} if include_content else None
        return Asset.from_dict(self._get_by_path(path, params=params))

    def get_content(self, asset_id: str) -> Any:
        """The full specification of a book or view (JSON)."""
        return self._rest.GET(self._path(f"assets('{odata_quote(asset_id)}')/content")).json()

    def get_children(
        self, folder_path: str = "shared", asset_type: Optional[str] = None, recursive: bool = False
    ) -> List[Asset]:
        params = {"$filter": f"type eq '{asset_type}'"} if asset_type and not recursive else None
        children = [Asset.from_dict(a) for a in strict_value_list(self._get_by_path(folder_path, "/assets", params))]
        if not recursive:
            return children
        result = []
        for child in children:
            if not asset_type or (child.type or "").lower() == asset_type.lower():
                result.append(child)
            if child.is_folder:
                sub = f"{folder_path.rstrip('/')}/{child.name}"
                result.extend(self.get_children(sub, asset_type, recursive=True))
        return result

    def get_children_by_id(self, folder_id: str) -> List[Asset]:
        """Children of a folder given by id: avoids path lookups, which some PAW versions refuse below the top level."""
        url = self._path(f"assets('{odata_quote(folder_id)}')/assets")
        return [Asset.from_dict(a) for a in strict_value_list(self._rest.GET(url).json())]

    def get_books(self, folder_path: str = "shared", recursive: bool = False) -> List[Asset]:
        return self.get_children(folder_path, "book", recursive)

    def get_views(self, folder_path: str = "shared", recursive: bool = False) -> List[Asset]:
        return self.get_children(folder_path, "tm1view", recursive)

    def exists(self, path: str) -> bool:
        try:
            self._get_by_path(path)
            return True
        except PAWRestException as e:
            if e.status_code == 404:
                return False
            raise

    def get_asset_types(self) -> List[Dict[str, Any]]:
        return value_list(self._rest.GET(self._path("assettypes")).json())

    def get_permissions(self, asset_id: str, effective: bool = False) -> Any:
        suffix = "effectivepermissions" if effective else "permissions"
        return self._rest.GET(self._path(f"assets('{odata_quote(asset_id)}')/{suffix}")).json()

    def get_principals(self) -> Dict[str, List[Dict[str, Any]]]:
        """The users and groups as asset permissions name them.

        ``{"users": [{"id", "name", "wa-user-id"}], "groups": [{"id", "name"}]}``. These
        ids differ from the user admin API's; ``wa-user-id`` is the user admin id.
        """
        return {
            "users": value_list(self._rest.GET(self._path("users")).json()),
            "groups": value_list(self._rest.GET(self._path("groups")).json()),
        }

    # write ----------------------------------------------------------------------------
    def set_permissions(self, asset_id: str, permissions: Dict[str, Any]) -> None:
        """Replace an asset's explicit permissions, and check that PAW kept them.

        ``permissions`` has the shape PAW returns when read: ``{"permissions": [{"group":
        "<id>", "permissions": ["list", "open"]}, ...], "inherit": true}``.

        ``PUT assets('<id>')/permissions`` answers 200 on PAW 2.1.25 but keeps only
        ``inherit``. The web UI instead sends ``PATCH /idvisualizations/c/v2/bulkpermissions``
        (groups as "teams"), an undocumented internal endpoint; pypaw sends the same, for
        this asset only (``recursive=false``), then reads the permissions back.

        The UI lists every principal and gives an empty list to those without rights. pypaw
        sends the wanted entries, plus an empty list for each principal that holds explicit
        rights now and is not wanted, so the result is a replacement either way.
        """
        entries = []
        for entry in permissions.get("permissions", []):
            if "group" in entry:
                entries.append({"teams": [entry["group"]], "users": [], "permissions": list(entry["permissions"])})
            elif "user" in entry:
                entries.append({"teams": [], "users": [entry["user"]], "permissions": list(entry["permissions"])})
        wanted = {(k, e[k]) for e in permissions.get("permissions", []) for k in ("user", "group") if k in e}
        current = self.get_permissions(asset_id) or {}
        for entry in current.get("permissions", []):
            for kind, field in (("group", "teams"), ("user", "users")):
                if kind in entry and (kind, entry[kind]) not in wanted:
                    entries.append({"teams": [], "users": [], field: [entry[kind]], "permissions": []})
        body = {"inherit": bool(permissions.get("inherit", True)), "permissions": entries, "assets": [asset_id]}
        params = {"recursive": "false"}
        try:
            try:
                self._rest.PATCH(
                    f"{self._rest.root_url}/neo/idvisualizations/c/v2/bulkpermissions", json=body, params=params
                )
            except PAWRestException as e:
                if e.status_code not in (404, 405):
                    raise
                self._rest.PATCH(
                    f"{self._rest.root_url}/idvisualizations/c/v2/bulkpermissions", json=body, params=params
                )
        except PAWRestException as e:
            if e.status_code == 401 and type(self._rest.auth).__name__ != "SessionLogin":
                raise PAWRestException(
                    "PAW refused this login for writing permissions (the endpoint its web UI uses); "
                    "log in with a session (user and password) instead",
                    401,
                ) from e
            raise
        kept = self.get_permissions(asset_id) or {}
        # PAW lists every principal; only entries with the rights sent count as kept
        sent = {
            (k, e[k]): frozenset(e.get("permissions") or [])
            for e in permissions.get("permissions", [])
            for k in ("user", "group")
            if k in e
        }
        stored = {
            (k, e[k]): frozenset(e.get("permissions") or [])
            for e in kept.get("permissions", [])
            for k in ("user", "group")
            if k in e
        }
        lost = [key for key, rights in sent.items() if rights and stored.get(key) != rights]
        if lost:
            raise PAWRestException(
                f"PAW accepted the permissions but kept {len(sent) - len(lost)} of {len(sent)} entries as sent",
                409,
            )
        if bool(kept.get("inherit", True)) != bool(permissions.get("inherit", True)):
            raise PAWRestException("PAW accepted the permissions but did not keep the inheritance setting", 409)

    def _write(self, method: str, api_path: str, legacy_path: str, body: dict, params: Optional[dict] = None):
        """Send a write to /api/v1/content, falling back to /pacontent/v1 on 404 or 405."""
        try:
            return self._rest.request(method, self._path(api_path), json=body, params=params)
        except PAWRestException as e:
            if e.status_code not in (404, 405):
                raise
        return self._rest.request(method, f"{self._rest.root_url}/pacontent/v1/{legacy_path}", json=body, params=params)

    def create(
        self,
        name: str,
        asset_type: str,
        parent_path: str = "shared",
        content: Any = None,
        parent_id: Optional[str] = None,
        **extra,
    ) -> Asset:
        """Create an asset (``folder``, ``dashboard``, ...) in ``parent_path``.

        Give ``parent_id`` when known: below the top level, path forms fail on some PAW
        versions and their /pacontent fallback refuses OAuth tokens.
        """
        body = {"name": name, "type": asset_type, **extra}
        if content is not None:
            body["content"] = clean_content(content)
        parent = parent_path.strip("/")
        attempts = []
        if parent_id:
            attempts.append(f"assets('{odata_quote(parent_id)}')/assets")
        attempts.append(f"assets(path='{odata_quote(parent)}')/assets")  # the documented form
        response = None
        for api_path in attempts:
            try:
                response = self._rest.POST(self._path(api_path), json=body)
                break
            except PAWRestException as e:
                if e.status_code not in (404, 405):
                    raise
        if response is None:
            response = self._write("POST", "assets", "Assets", {**body, "path": "/" + parent})
        if not response.content:
            return Asset(name=name, type=asset_type)
        try:
            return Asset.from_dict(response.json())
        except ValueError:
            return Asset(name=name, type=asset_type)

    def create_folder(self, name: str, parent_path: str = "shared", parent_id: Optional[str] = None) -> Asset:
        return self.create(name, "folder", parent_path, parent_id=parent_id)

    def _changed_properties(self, asset_id: str, properties: Dict[str, Any]) -> Dict[str, Any]:
        """The entries of ``properties`` that differ from what the asset holds now."""
        current = self.get(asset_id).raw
        changed = {}
        for key, value in properties.items():
            now = current.get(key)
            if isinstance(value, dict) and isinstance(now, dict):
                if any(now.get(k) != v for k, v in value.items()):
                    changed[key] = value
            elif now != value:
                changed[key] = value
        return changed

    def update(self, asset_id: str, asset_type: str, content: Any = None, **properties) -> None:
        """Replace an asset's content (and optional properties such as ``custom_properties``).

        The asset keeps its id, so its permissions and the links to it are kept. Content
        alone goes to ``PUT assets('<id>')/content``, which PAW accepts with OAuth; if PAW
        refuses or lacks it, the /pacontent form is used, which works with a session login.
        Properties that really change always need the /pacontent form, so a session login.
        """
        if properties:
            properties = self._changed_properties(asset_id, properties)
        if not properties and content is not None:
            try:
                self._rest.PUT(self._path(f"assets('{odata_quote(asset_id)}')/content"), json=clean_content(content))
                return
            except PAWRestException as e:
                # refused or unknown here: try the /pacontent form, which session logins accept
                if e.status_code not in (401, 403, 404, 405):
                    raise
        body = dict(properties)
        if content is not None:
            body["content"] = clean_content(content)
        key = f"(id='{odata_quote(asset_id)}',type='{odata_quote(asset_type)}')"
        try:
            self._write("PUT", f"assets{key}", f"Assets{key}", body, params={"$expand": "content"})
        except PAWRestException as e:
            if e.status_code == 401:
                raise PAWRestException(
                    "PAW refused the update (401). Changing properties such as custom_properties "
                    f"({', '.join(properties) or 'none'}) goes through /pacontent/v1, which needs a "
                    "session login (user=/password=), not an OAuth token. Nothing was written.",
                    e.status_code,
                    e.reason,
                    e.url,
                    e.headers,
                ) from e
            raise

    def delete(self, asset_id: str) -> None:
        self._rest.DELETE(self._path(f"assets('{odata_quote(asset_id)}')"))

    def delete_by_path(self, path: str) -> None:
        self._rest.DELETE(self._path(f"assets(path='{odata_quote(path)}')"))

    def bulk_delete(self, asset_ids: Iterable[str]) -> Any:
        response = self._rest.POST(self._path("bulkdelete"), json={"assets": list(asset_ids)})
        return response.json() if response.content else None
