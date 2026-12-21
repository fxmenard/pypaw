"""Asset permissions across PAW environments.

PAW lists who may do what on an asset by user and group **id**, and those ids differ
from one PAW to the next. To carry permissions over, they are translated to names
(user login, group name) on the source and back to ids on the target.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

KINDS = ("user", "group")
#: ids PAW generates (24 hex digits, or a UUID): meaningless on another PAW
GENERATED_ID = re.compile(r"^(?:[0-9a-f]{24}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", re.I)


def _candidate_ids(item: Any) -> List[str]:
    """Every id under which PAW may refer to a user or group.

    The user admin API and the content permissions do not always use the same key, so
    every string field whose name ends in "id" is taken (the login excepted).
    """
    ids = [item.id] if getattr(item, "id", None) else []
    for key, value in (getattr(item, "raw", None) or {}).items():
        low = key.lower()
        if isinstance(value, str) and value and low.endswith("id") and low not in ("loginid", "login_id"):
            if value not in ids:
                ids.append(value)
    return ids


@dataclass
class Principals:
    """Users and groups of one PAW, by id and by name (names compared without case)."""

    names: Dict[Tuple[str, str], str] = field(default_factory=dict)  # (kind, id) -> name
    ids: Dict[Tuple[str, str], str] = field(default_factory=dict)  # (kind, name.lower()) -> id
    all_ids: set = field(default_factory=set)  # (kind, id), every id form seen

    @classmethod
    def build(cls, users: Iterable[Any], groups: Iterable[Any]) -> "Principals":
        principals = cls()
        for kind, items in (("user", users), ("group", groups)):
            for item in items:
                name = (getattr(item, "login_id", None) if kind == "user" else None) or item.name
                ids = _candidate_ids(item)
                if not ids or not name:
                    continue
                for principal_id in ids:
                    principals.names.setdefault((kind, principal_id), name)
                principals.ids[(kind, name.lower())] = ids[0]
                principals.all_ids.update((kind, i) for i in ids)
        return principals

    @classmethod
    def load(cls, paw) -> "Principals":
        """Users and groups under the ids asset permissions use.

        Users are named by their login (from the user admin API, matched on
        ``wa-user-id``), falling back on their display name; groups by their name.
        """
        listed = paw.content.get_principals()
        try:
            logins = {u.id: u.login_id for u in paw.users.get_all() if u.id and u.login_id}
        except Exception:  # noqa: BLE001 (logins only refine the names)
            logins = {}
        principals = cls()
        for kind, items in (("user", listed["users"]), ("group", listed["groups"])):
            for item in items:
                principal_id = item.get("id")
                name = (logins.get(item.get("wa-user-id")) if kind == "user" else None) or item.get("name")
                if not principal_id or not name:
                    continue
                principals.names[(kind, principal_id)] = name
                principals.ids.setdefault((kind, name.lower()), principal_id)
                principals.all_ids.add((kind, principal_id))
        return principals

    def name(self, kind: str, principal_id: str) -> Optional[str]:
        return self.names.get((kind, principal_id))

    def id(self, kind: str, name: str) -> Optional[str]:
        return self.ids.get((kind, name.lower()))


def _entries(document: Any) -> List[dict]:
    entries = document.get("permissions") if isinstance(document, dict) else None
    return [e for e in entries or [] if isinstance(e, dict)]


def _kind(entry: dict) -> Optional[str]:
    return next((k for k in KINDS if k in entry), None)


def to_names(document: Any, principals: Principals, inherit: Optional[bool] = None) -> Dict[str, Any]:
    """``{"inherit", "entries": [{"group": name, "permissions": [...]}], "unknown": [...]}``.

    Entries without any permission are left out. Ids with no known name (built-in
    principals such as EVERYONE) are kept as they are, and also listed in ``unknown``.
    """
    entries, unknown = [], []
    for entry in _entries(document):
        kind, rights = _kind(entry), entry.get("permissions") or []
        if kind is None or not rights:
            continue
        name = principals.name(kind, entry[kind])
        if name is None:
            unknown.append(f"{kind}:{entry[kind]}")
        entries.append({kind: name or entry[kind], "by": "name" if name else "id", "permissions": list(rights)})
    if inherit is None:
        inherit = bool(document.get("inherit", True)) if isinstance(document, dict) else True
    return {"inherit": inherit, "entries": entries, "unknown": unknown}


def to_ids(named: Dict[str, Any], principals: Principals) -> Tuple[Dict[str, Any], List[str]]:
    """The body for ``PUT assets('<id>')/permissions`` and the names not found on this PAW."""
    entries, missing = [], []
    for entry in named.get("entries", []):
        kind = _kind(entry)
        if kind is None:
            continue
        value = entry[kind]
        if entry.get("by", "name") == "name":
            target = principals.id(kind, value)
        elif GENERATED_ID.match(value) and (kind, value) not in principals.all_ids:
            target = None  # an id from the source PAW, which this PAW does not know
        else:
            target = value  # a built-in principal such as EVERYONE
        if target is None:
            missing.append(f"{kind}:{value}")
            continue
        entries.append({kind: target, "permissions": list(entry.get("permissions", []))})
    return {"permissions": entries, "inherit": bool(named.get("inherit", True))}, missing


def is_worth_keeping(named: Dict[str, Any]) -> bool:
    """Explicit permissions say something only when they list someone or stop inheritance."""
    return bool(named.get("entries")) or not named.get("inherit", True)


def groups_only(named: Dict[str, Any]) -> Dict[str, Any]:
    """The same permissions without the entries given to individual users."""
    return {**named, "entries": [e for e in named.get("entries", []) if "user" not in e]}


def merge(current: Any, wanted: Dict[str, Any]) -> Dict[str, Any]:
    """``wanted`` added to the ``current`` explicit permissions; nothing is removed.

    A principal in both keeps the union of its rights; inheritance stays as it is on
    the target.
    """
    merged: List[dict] = []
    index: Dict[Tuple[str, str], dict] = {}
    for entry in _entries(current) + list(wanted.get("permissions", [])):
        kind = _kind(entry)
        if kind is None:
            continue
        key = (kind, entry[kind])
        if key in index:
            rights = index[key]["permissions"]
            rights.extend(r for r in entry.get("permissions") or [] if r not in rights)
        else:
            index[key] = {kind: entry[kind], "permissions": list(entry.get("permissions") or [])}
            merged.append(index[key])
    inherit = bool(current.get("inherit", True)) if isinstance(current, dict) else True
    return {"permissions": merged, "inherit": inherit}


def same(current: Any, body: Dict[str, Any]) -> bool:
    """Whether ``body`` would change nothing on an asset whose permissions are ``current``."""

    def norm(entries):
        return sorted((_kind(e), e[_kind(e)], tuple(sorted(e.get("permissions") or []))) for e in entries if _kind(e))

    inherit = bool(current.get("inherit", True)) if isinstance(current, dict) else True
    return inherit == body.get("inherit", True) and norm(_entries(current)) == norm(body.get("permissions", []))
