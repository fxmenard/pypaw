"""Temporary Full control for an administrator, put back exactly afterwards.

PAW gives administrators no rights on folders below the root of ``/shared``: a folder that
cuts inheritance without naming them stays closed, while TM1 lets its ADMIN do anything.
An administrator can still change such a folder's permissions **[Observed, PAW 2.1.25]**.
:class:`TemporaryAccess` uses that for automation accounts (a migration service account
can then be a PAW administrator with no group at all):

1. before any change, the asset's own permissions and its inheritance setting are saved
   to a local JSON file;
2. the logged-in user is given Full control on the asset (an asset that inherits gets the
   rights it inherited as its own, since adding an entry cuts inheritance);
3. on exit, even after an error, the saved permissions are written back and read back
   to check they are identical. :func:`restore_access` does the same from the file if the
   run was cut short.

Writing permissions needs a session login. Nothing is granted unless the caller asks:
pypaw never raises an account's rights on its own.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from pypaw.exceptions import PAWRestException
from pypaw.permissions import SECURE, Principals, principals_of_current_user, rights_of

FULL_CONTROL = ["list", "open", "write", "manage", "secure"]


def _body(document: Any) -> Dict[str, Any]:
    """A permissions document reduced to what set_permissions takes back."""
    document = document if isinstance(document, dict) else {}
    entries = [
        {k: e[k], "permissions": list(e.get("permissions") or [])}
        for e in document.get("permissions", [])
        for k in ("user", "group")
        if k in e and e.get("permissions")
    ]
    return {"inherit": bool(document.get("inherit", True)), "permissions": entries}


def _same(current: Any, wanted: Dict[str, Any]) -> bool:
    """Same inheritance and same non-empty entries (PAW lists other principals with no rights)."""

    def norm(document):
        body = _body(document)
        entries = sorted(
            (k, e[k], tuple(sorted(e["permissions"]))) for e in body["permissions"] for k in ("user", "group") if k in e
        )
        return body["inherit"], entries

    return norm(current) == norm(wanted)


def _quiet(message: str) -> None:
    """Default logger: the library prints nothing; pass ``log=print`` to follow each step."""


@dataclass
class Grant:
    asset_id: str
    path: str
    original: Dict[str, Any]  # what to write back
    granted_at: str = ""
    before: Dict[str, Any] = field(default_factory=dict)  # as found, never changed by set_final


@dataclass
class TemporaryAccess:
    """Give the logged-in user Full control where it lacks it, and put everything back.

    Use it as a context manager::

        with TemporaryAccess(paw, principals, "dumps/access_backup.json") as access:
            access.ensure_path("shared/Finance/Closed folder")  # each level that needs it
            ...  # work in the folder

    ``dry_run=True`` only records which assets would be changed (see :attr:`grants`).
    """

    paw: Any
    principals: Principals
    backup_file: Path
    dry_run: bool = False
    log: Callable[[str], None] = _quiet
    grants: List[Grant] = field(default_factory=list)

    def __post_init__(self):
        self.backup_file = Path(self.backup_file)
        mine = principals_of_current_user(self.paw, self.principals)
        me = self.paw.users.get_current()
        self.my_id = self.principals.user_id_for(me.id)
        if mine is None or not self.my_id:
            raise PAWRestException("cannot tell who is logged in, so cannot grant access", 0)
        self.mine = mine

    # ----------------------------------------------------------------------------------------
    def has_full_control(self, asset_id: str) -> bool:
        return SECURE in rights_of(self.paw.content.get_permissions(asset_id, effective=True), self.mine)

    def is_granted(self, asset_id: str) -> bool:
        return any(g.asset_id == asset_id for g in self.grants)

    def ensure_path(self, path: str) -> List[str]:
        """Full control on the folder or asset at ``path`` and on every folder above it that
        cuts inheritance, top down. Returns the paths granted."""
        from pypaw.package import resolve_folder_id  # local: package imports permissions too

        parts = path.strip("/").split("/")
        chain = []
        for i in range(1, len(parts) + 1):
            sub = "/".join(parts[:i])
            if i == 1 and sub in ("shared", "personal"):
                continue  # the roots carry no permissions of their own
            asset_id = resolve_folder_id(self.paw, sub)
            if not asset_id and i == len(parts):  # the last part may be an asset, not a folder
                asset_id = getattr(self.paw.content.get_by_path(sub), "id", None)
            if not asset_id:
                raise PAWRestException(f"{sub!r} not found", 404)
            chain.append((asset_id, sub))
        return ensure_chain(self, chain)

    def ensure(self, asset_id: str, path: str = "") -> bool:
        """Full control on ``asset_id`` for the logged-in user. Returns True if it had to be granted."""
        if self.is_granted(asset_id) or self.has_full_control(asset_id):
            return False
        current = self.paw.content.get_permissions(asset_id)
        grant = Grant(asset_id, path, _body(current), datetime.now(timezone.utc).isoformat(timespec="seconds"))
        grant.before = copy.deepcopy(grant.original)
        if self.dry_run:
            self.grants.append(grant)
            self.log(f"  would grant you Full control on {path or asset_id}")
            return True
        self.grants.append(grant)
        self._save()  # saved before anything changes
        if grant.original["inherit"]:
            inherited = self.paw.content.get_permissions(asset_id, effective=True)
            entries = _body({"permissions": (inherited or {}).get("permissions", [])})["permissions"]
        else:
            entries = list(grant.original["permissions"])
        entries = [e for e in entries if e.get("user") != self.my_id]
        entries.append({"user": self.my_id, "permissions": FULL_CONTROL})
        self.paw.content.set_permissions(asset_id, {"inherit": False, "permissions": entries})
        self.log(f"  granted you Full control on {path or asset_id} (saved in {self.backup_file})")
        return True

    def permissions_before(self, asset_id: str) -> Dict[str, Any]:
        """The permissions of ``asset_id`` as they were before this access granted anything: what a
        backup must keep, so that undoing never brings the temporary grant back."""
        for grant in self.grants:
            if grant.asset_id == asset_id:
                return copy.deepcopy(grant.before or grant.original)
        return self.paw.content.get_permissions(asset_id)

    def set_final(self, asset_id: str, permissions: Dict[str, Any]) -> None:
        """Make ``permissions`` the state written back on exit instead of the saved one (an
        import that sets this asset's permissions). Written at the end, so access lasts."""
        for grant in self.grants:
            if grant.asset_id == asset_id:
                grant.original = _body(permissions)
                self._save()

    def restore(self) -> List[str]:
        """Write back every saved state, newest first. Returns the paths that failed."""
        if self.dry_run:
            return []
        failed = _restore(self.paw, self.grants, self.log)
        self.grants = [g for g in self.grants if (g.path or g.asset_id) in failed]
        self._save()
        return failed

    def _save(self) -> None:
        if not self.grants:
            if self.backup_file.exists():
                self.backup_file.unlink()
            return
        self.backup_file.parent.mkdir(parents=True, exist_ok=True)
        data = [g.__dict__ for g in self.grants]
        tmp = self.backup_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.backup_file)

    def __enter__(self) -> "TemporaryAccess":
        return self

    def __exit__(self, *exc) -> None:
        failed = self.restore()
        if failed:
            self.log(
                f"WARNING: could not put back the permissions of {len(failed)} assets: {failed}. "
                f"They are saved in {self.backup_file}; run the restore again."
            )


def _restore(paw, grants: List[Grant], log: Callable[[str], None]) -> List[str]:
    failed = []
    for grant in reversed(grants):
        label = grant.path or grant.asset_id
        try:
            paw.content.set_permissions(grant.asset_id, grant.original)
            if not _same(paw.content.get_permissions(grant.asset_id), grant.original):
                raise PAWRestException("read back differs from the saved permissions", 409)
            log(f"  put back the permissions of {label}")
        except PAWRestException as e:
            log(f"  FAILED to put back the permissions of {label}: {e.message[:200]}")
            failed.append(label)
    return failed


def restore_access(paw, backup_file: "str | Path", log: Callable[[str], None] = _quiet) -> List[str]:
    """Write back the permissions saved by an interrupted :class:`TemporaryAccess`.

    The file is removed when everything was put back. Returns the paths that failed.
    """
    backup_file = Path(backup_file)
    grants = [Grant(**g) for g in json.loads(backup_file.read_text(encoding="utf-8"))]
    failed = _restore(paw, grants, log)
    if failed:
        left = [g.__dict__ for g in grants if (g.path or g.asset_id) in failed]
        backup_file.write_text(json.dumps(left, indent=1, ensure_ascii=False), encoding="utf-8")
    else:
        backup_file.unlink()
    return failed


def ensure_chain(access: TemporaryAccess, chain: List[tuple]) -> List[str]:
    """Full control along ``chain``, a list of ``(asset_id, path)`` from the top folder down to
    an asset. A level that inherits from one already granted needs nothing; a level that
    cuts inheritance is granted too. Returns the paths granted."""
    granted = []
    for asset_id, path in chain:
        if access.ensure(asset_id, path):
            granted.append(path or asset_id)
    return granted


def ensure_access_for_plan(access: TemporaryAccess, paw, target: str, actions: List[Any]) -> Optional[str]:
    """Grant access where an import plan needs it: the nearest existing target folder, then
    every existing folder that receives new assets and every existing asset the plan changes,
    top down. Returns an error message or None."""
    from pypaw.package import resolve_folder_id  # local: package imports permissions too

    folder = target.strip("/")
    while folder:
        try:
            folder_id = resolve_folder_id(paw, folder)
        except PAWRestException:
            folder_id = None
        if folder_id:
            access.ensure(folder_id, folder)
            break
        folder = folder.rpartition("/")[0]
    kinds = ("update", "permissions", "delete")
    existing = {(a.path, a.target_id) for a in actions if a.target_id and a.kind in kinds}
    # folders that already exist and receive new assets: they may cut inheritance too
    parents = {a.path.rpartition("/")[0] for a in actions if a.kind in ("create", "create-folder")}
    for parent in parents:
        if parent and parent.strip("/") != folder:
            try:
                parent_id = resolve_folder_id(paw, parent)
            except PAWRestException:
                parent_id = None
            if parent_id:
                existing.add((parent, parent_id))
    existing = sorted(existing, key=lambda pair: pair[0].count("/"))
    for path, asset_id in existing:
        try:
            access.ensure(asset_id, path)
        except PAWRestException as e:
            return f"could not grant access on {path}: HTTP {e.status_code} {e.message[:200]}"
    return None
