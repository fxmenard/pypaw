"""High-level asset delivery: ``paw.packages``.

Export a folder to a package, plan its import elsewhere, look at the plan, then apply it::

    with PAWService("paw-qal.example.com", user="svc_paw", password=secret) as paw:
        plan = paw.packages.plan("packages/Sales", "shared/Sales", rename=naming.renamer("QAL"),
                                 permissions=True, grant_access=True)
        for change in plan.permission_changes:
            print(change.path, change.note)
        result = paw.packages.apply(plan, backup_dir="dumps/backup_qal")
        if not result.ok:
            print(result.failed, result.not_held, result.access_file)

Nothing here prints or asks: confirmations belong to the caller. The safeguards stay in
the library: temporary access and deletions happen only when asked, every change to an
existing asset is backed up first, deletions run last and only if everything else
worked, and every permission written is read back at the very end.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from pypaw.access import TemporaryAccess, _quiet, ensure_access_for_plan, restore_access
from pypaw.exceptions import PAWException
from pypaw.package import (
    Action,
    ExportResult,
    apply_import,
    export_package,
    load_manifest,
    plan_import,
    resolve_folder_id,
    restore_deleted,
    restore_permissions,
    verify_permissions,
)
from pypaw.permissions import SECURE, Principals, full_control_holders, principals_of_current_user, rights_of

WRITE_KINDS = ("create-folder", "create", "update", "permissions", "delete")


@dataclass
class ImportPlan:
    """What an import would do. Built by :meth:`PackageService.plan`; reads only."""

    directory: Path
    target: str
    actions: List[Action]
    rename: Optional[Callable[[str], str]] = None
    permissions: bool = False
    grant_access: bool = False
    access_needed: List[str] = field(default_factory=list)  # where Full control would be taken
    principals: Optional[Principals] = None

    def of_kind(self, *kinds: str) -> List[Action]:
        return [a for a in self.actions if a.kind in kinds]

    @property
    def changes(self) -> List[Action]:
        """The actions :meth:`PackageService.apply` would carry out."""
        return self.of_kind(*WRITE_KINDS)

    @property
    def deletes(self) -> List[Action]:
        return self.of_kind("delete")

    @property
    def kept(self) -> List[Action]:
        """Assets of the target that are not in the package and stay (information only)."""
        return self.of_kind("keep")

    @property
    def permission_changes(self) -> List[Action]:
        """Permission changes on folders and assets that already exist (their notes name who is added or removed)."""
        return [a for a in self.of_kind("permissions") if a.target_id]

    @property
    def errors(self) -> List[Action]:
        return self.of_kind("error")

    @property
    def missing_principals(self) -> Dict[str, int]:
        """Users and groups of the package unknown on the target, with how many assets they appear on."""
        counts: Dict[str, int] = {}
        for action in self.actions:
            for who in action.missing:
                counts[who] = counts.get(who, 0) + 1
        return counts

    def counts(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for action in self.actions:
            out[action.kind] = out.get(action.kind, 0) + 1
        return out


@dataclass
class RestoreResult:
    """What :meth:`PackageService.restore_deleted` did, one entry per saved folder or asset."""

    entries: List[Dict[str, Any]]
    access_file: Optional[Path] = None  # temporary access not all put back

    @property
    def failed(self) -> List[Dict[str, Any]]:
        return [e for e in self.entries if e["status"] == "failed"]

    @property
    def ok(self) -> bool:
        return not self.failed and self.access_file is None


@dataclass
class ImportResult:
    written: int
    failed: List[Action]
    not_held: List[Action]  # permission changes PAW did not keep (read back at the end)
    backup_dir: Path
    access_file: Optional[Path] = None  # set when temporary access could not all be put back

    @property
    def ok(self) -> bool:
        return not self.failed and not self.not_held and self.access_file is None


class PackageService:
    """Export, plan, apply and undo asset packages (``paw.packages``)."""

    def __init__(self, paw):
        self._paw = paw

    # ---------------------------------------------------------------------------------- helpers
    def _session_only(self, what: str) -> None:
        if type(self._paw.rest.auth).__name__ != "SessionLogin":
            raise PAWException(f"{what} needs a session login (user and password): PAW refuses OAuth tokens there")

    @staticmethod
    def _stamp() -> str:
        return datetime.now().strftime("%Y%m%d_%H%M%S")

    def full_control_holders(self, folder: str, principals: Optional[Principals] = None) -> Optional[List[str]]:
        """Who holds Full control on ``folder`` (or the nearest existing folder above it) when
        the logged-in user does not; ``None`` when the user does, or when it cannot be told."""
        paw = self._paw
        principals = principals or Principals.load(paw)
        mine = principals_of_current_user(paw, principals)
        folder = folder.strip("/")
        while folder and mine is not None:
            folder_id = resolve_folder_id(paw, folder)
            if folder_id:
                effective = paw.content.get_permissions(folder_id, effective=True)
                if SECURE in rights_of(effective, mine):
                    return None
                return full_control_holders(effective, principals)
            folder = folder.rpartition("/")[0]
        return None

    # ----------------------------------------------------------------------------------- export
    def export(
        self,
        folder: str,
        directory: "str | Path",
        *,
        permissions: bool = False,
        grant_access: bool = False,
        access_file: "str | Path | None" = None,
        progress: Optional[Callable[[int, str], None]] = None,
        log: Callable[[str], None] = lambda message: None,
    ) -> ExportResult:
        """Write every folder and asset under ``folder`` to ``directory``.

        ``grant_access``: for a PAW administrator, take Full control where an asset cannot be
        read, then put the exact permissions back (saved first to ``access_file``). If some
        could not be put back, ``result.access_file`` names the file for :meth:`restore_access`.
        Assets still unreadable are listed in ``result.errors``.
        """
        if not grant_access:
            return export_package(self._paw, folder, directory, progress, permissions=permissions)
        self._session_only("grant_access")
        access_file = Path(access_file or Path("dumps") / f"access_backup_{self._stamp()}.json")
        with TemporaryAccess(self._paw, Principals.load(self._paw), access_file, log=log) as access:
            result = export_package(self._paw, folder, directory, progress, permissions=permissions, access=access)
        result.access_file = access_file if access_file.exists() else None
        return result

    # ------------------------------------------------------------------------------------- plan
    def plan(
        self,
        directory: "str | Path",
        target_folder: Optional[str] = None,
        *,
        rename: Optional[Callable[[str], str]] = None,
        known: Any = (),
        overwrite: bool = True,
        permissions: bool = False,
        permission_mode: str = "align",
        users: bool = True,
        delete_missing: bool = False,
        grant_access: bool = False,
    ) -> ImportPlan:
        """Plan an import (reads only). ``target_folder`` defaults to the package's source folder.

        Defaults suit delivery from one environment to another: assets of the package replace
        those of the target, the others are kept, permissions of existing folders and assets
        are aligned on the package (see :func:`pypaw.package.plan_import`). With
        ``grant_access``, ``plan.access_needed`` lists where Full control would be taken.
        """
        directory = Path(directory)
        manifest = load_manifest(directory)
        target = (target_folder or manifest["source_folder"]).strip("/")
        principals = None
        if permissions:
            if "permissions" not in manifest:
                raise PAWException("this package has no permissions: export it again with permissions=True")
            principals = Principals.load(self._paw)
        actions = plan_import(
            self._paw,
            directory,
            target,
            rename,
            known,
            overwrite=overwrite,
            principals=principals,
            permission_mode=permission_mode,
            users=users,
            delete_missing=delete_missing,
        )
        plan = ImportPlan(directory, target, actions, rename, permissions, grant_access, principals=principals)
        if grant_access:
            principals = principals or Principals.load(self._paw)
            plan.principals = principals
            preview = TemporaryAccess(self._paw, principals, Path("unused.json"), dry_run=True, log=lambda m: None)
            ensure_access_for_plan(preview, self._paw, target, actions)
            plan.access_needed = [g.path or g.asset_id for g in preview.grants]
        return plan

    # ------------------------------------------------------------------------------------ apply
    def apply(
        self,
        plan: ImportPlan,
        backup_dir: "str | Path",
        *,
        max_deletes: int = 20,
        access_file: "str | Path | None" = None,
        progress: Optional[Callable[[int, Action], None]] = None,
        log: Callable[[str], None] = lambda message: None,
    ) -> ImportResult:
        """Carry out ``plan``. Previous contents, permissions and deleted assets are saved under
        ``backup_dir``. Deletions (``delete_missing``) beyond ``max_deletes`` are refused before
        anything is written. Every permission written is read back at the end, after any
        temporary access was put back: those PAW did not keep are in ``result.not_held``."""
        todo = plan.changes
        if len(plan.deletes) > max_deletes:
            raise PAWException(f"{len(plan.deletes)} deletions exceed max_deletes={max_deletes}; nothing was written")
        if plan.grant_access:
            self._session_only("grant_access")
        if any(a.kind == "permissions" for a in todo):
            self._session_only("writing permissions")
        backup_dir = Path(backup_dir)
        result_access = None
        if plan.grant_access:
            access_file = Path(access_file or Path("dumps") / f"access_backup_{self._stamp()}.json")
            principals = plan.principals or Principals.load(self._paw)
            with TemporaryAccess(self._paw, principals, access_file, log=log) as access:
                problem = ensure_access_for_plan(access, self._paw, plan.target, todo)
                if problem:
                    for action in todo:
                        action.note = f"not done: {problem}"
                    failed = list(todo)
                else:
                    failed = apply_import(
                        self._paw, plan.directory, todo, plan.rename, backup_dir, progress, access=access
                    )
            result_access = access_file if access_file.exists() else None
        else:
            failed = apply_import(self._paw, plan.directory, todo, plan.rename, backup_dir, progress)
        not_held = [a for a in verify_permissions(self._paw, todo) if a not in failed]
        return ImportResult(len(todo) - len(failed), failed, not_held, backup_dir, result_access)

    # ------------------------------------------------------------------------------------- undo
    def restore_permissions(self, backup_dir: "str | Path") -> List[str]:
        """Put back the permissions an import changed on existing assets. Returns the paths that failed."""
        return restore_permissions(self._paw, backup_dir)

    def restore_deleted(
        self,
        backup_dir: "str | Path",
        *,
        dry_run: bool = False,
        grant_access: bool = False,
        access_file: "str | Path | None" = None,
        log: Callable[[str], None] = _quiet,
    ) -> "RestoreResult":
        """Recreate what an import deleted, with its own permissions (new ids: links and
        favourites do not follow). ``dry_run`` only reports. ``grant_access``: a PAW
        administrator takes Full control of the parent folders for the time of the restore."""
        if dry_run or not grant_access:
            return RestoreResult(restore_deleted(self._paw, backup_dir, dry_run=dry_run))
        self._session_only("grant_access")
        access_file = Path(access_file or Path("dumps") / f"access_backup_{self._stamp()}.json")
        with TemporaryAccess(self._paw, Principals.load(self._paw), access_file, log=log) as access:
            report = restore_deleted(self._paw, backup_dir, access=access)
        return RestoreResult(report, access_file if access_file.exists() else None)

    def restore_access(self, access_file: "str | Path", log: Callable[[str], None] = _quiet) -> List[str]:
        """Put back permissions saved by an interrupted temporary access. Returns the paths that failed."""
        return restore_access(self._paw, access_file, log=log)
