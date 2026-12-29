"""Parent class of every service, like TM1py's ObjectService."""

from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional

from pypaw.exceptions import PAWRestException
from pypaw.rest import RestService


def value_list(payload: Any) -> List[Dict[str, Any]]:
    """Extract the list of items from the shapes PAW uses: OData ``value``, ``items``, ``data`` or a bare list."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("value", "items", "data", "results", "users", "groups", "assets", "databases"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


def strict_value_list(payload: Any) -> List[Dict[str, Any]]:
    """Like :func:`value_list`, but an answer in no known shape raises instead of reading as
    empty: an unreadable folder must never pass for an empty one."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("value", "items", "data", "results", "assets", "Assets"):
            if isinstance(payload.get(key), list):
                return payload[key]
    shape = sorted(payload)[:10] if isinstance(payload, dict) else type(payload).__name__
    raise PAWRestException(f"unexpected answer listing assets (no list found; keys: {shape})", 0)


class ObjectService:
    #: path of this service's resources under ``/api/v1`` (overridable per instance)
    base_path: str = ""

    def __init__(self, rest: RestService, base_path: Optional[str] = None):
        self._rest = rest
        if base_path is not None:
            self.base_path = base_path

    def _path(self, *parts: str) -> str:
        return "/".join(p.strip("/") for p in (self.base_path, *parts) if p)

    def _exists(self, path: str, **kwargs) -> bool:
        try:
            self._rest.GET(path, **kwargs)
            return True
        except PAWRestException as e:
            if e.status_code == 404:
                return False
            raise

    def _paginate(
        self, path: str, params: Optional[dict] = None, page_size: int = 200, max_pages: int = 1000
    ) -> Iterator[dict]:
        """Iterate over every item of a paged collection.

        PAW's user admin API pages with ``limit``/``offset`` and reports ``totalCount``;
        OData resources use ``$top``/``$skip`` and ``@odata.count``. Both are sent, the
        server's own page size is honoured, and the loop stops on the total, on an empty
        page, or when the server sends the same page again.
        """
        offset = 0
        previous_first = None
        for _ in range(max_pages):
            query = {**(params or {}), "limit": page_size, "offset": offset}
            payload = self._rest.GET(path, params=query).json()
            items = value_list(payload)
            if not items or items[0] == previous_first:
                return
            yield from items
            offset += len(items)
            total = payload.get("totalCount", payload.get("@odata.count")) if isinstance(payload, dict) else None
            if total is None:
                if len(items) < page_size:
                    return
            elif offset >= int(total):
                return
            previous_first = items[0]
