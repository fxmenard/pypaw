"""Asset packages: export a Workspace folder to local files, import it elsewhere.

A package is a directory, easy to keep in git::

    my-package/
        manifest.json            format, source folder, folders and assets
        assets/<path>.json       one file per asset: its metadata and full content

There is no limit on the number of assets (the Workspace UI exports 100 at most).
Import plans first (what is created, updated or skipped, and which instance
references are remapped) and writes only when asked to.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from pypaw._version import __version__
from pypaw.exceptions import PAWRestException
from pypaw.objects import Asset
from pypaw.permissions import Principals, groups_only, is_worth_keeping, merge, same, to_ids, to_names
from pypaw.remap import Change, Reference, remap_instances
from pypaw.services.content import clean_content

FORMAT = "pypaw-package/1"
_UNSAFE = re.compile(r'[<>:"|?*\x00-\x1f]')  # characters Windows refuses in file names


def _rel(path: str, root: str) -> str:
    """``path`` relative to the folder ``root`` (both without leading slash)."""
    path, root = path.strip("/"), root.strip("/")
    if path.lower() == root.lower():
        return ""
    if not path.lower().startswith(root.lower() + "/"):
        raise ValueError(f"{path!r} is not under {root!r}")
    return path[len(root) + 1 :]


def _file_name(rel_path: str, asset_type: str, taken: set) -> str:
    parts = [_UNSAFE.sub("_", p).rstrip(" .") or "_" for p in rel_path.split("/")]
    base = "assets/" + "/".join(parts)
    name, n = f"{base}.{asset_type}.json", 1
    while name.lower() in taken:  # names that differ only by case or by an unsafe character
        n += 1
        name = f"{base}.{asset_type}.{n}.json"
    taken.add(name.lower())
    return name


def resolve_folder_id(paw, folder: str) -> Optional[str]:
    """The id of a nested folder, found by listing from the top level down, by name.

    Path lookups below the top level fail on some PAW versions, and the /pacontent
    fallback does not accept OAuth tokens; listing a top-level folder and then
    children by id works with every login mode. ``None`` for a top-level folder.
    """
    parts = [p for p in folder.strip("/").split("/") if p]
    if len(parts) < 2:
        return None
    current = paw.content.get_children(parts[0])
    folder_id = None
    for depth, name in enumerate(parts[1:], start=1):
        match = next((c for c in current if c.is_folder and (c.name or "").lower() == name.lower()), None)
        if match is None:
            raise PAWRestException(f"folder {'/'.join(parts[: depth + 1])!r} not found", 404)
        folder_id = match.id
        if depth < len(parts) - 1:
            current = paw.content.get_children_by_id(folder_id)
    return folder_id


def walk(paw, folder: str, max_depth: int = 50) -> Iterator[Tuple[str, Asset]]:
    """Yield ``(path, asset)`` for everything under ``folder``, depth first."""

    def children(path: str, folder_id: Optional[str]) -> List[Asset]:
        if folder_id:
            try:
                return paw.content.get_children_by_id(folder_id)
            except PAWRestException:
                pass
        return paw.content.get_children(path)

    def visit(current: str, folder_id: Optional[str], depth: int):
        for child in children(current, folder_id):
            path = (child.raw.get("path") or f"{current.rstrip('/')}/{child.name}").strip("/")
            yield path, child
            if child.is_folder and depth < max_depth:
                yield from visit(path, child.id, depth + 1)

    try:
        start_id = resolve_folder_id(paw, folder)
    except PAWRestException:
        start_id = None  # let the path lookup report the error
    yield from visit(folder.strip("/"), start_id, 0)


def read_content(paw, asset: Asset, path: str) -> Any:
    """An asset's full specification, by id first and by path as a fallback."""
    try:
        content = paw.content.get_content(asset.id)
    except PAWRestException as first:
        content = paw.content.get_by_path(path, include_content=True).raw.get("content")
        if content is None:
            raise first
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            pass
    return clean_content(content)


# export -------------------------------------------------------------------------------
@dataclass
class ExportResult:
    directory: Path
    folders: List[str] = field(default_factory=list)
    assets: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    unknown_principals: List[str] = field(default_factory=list)  # permission ids with no name
    access_file: Optional[Path] = None  # temporary access not all put back (see PackageService.export)


def export_package(
    paw,
    folder: str,
    directory: "str | Path",
    progress: Optional[Callable[[int, str], None]] = None,
    permissions: bool = False,
    access: Any = None,
) -> ExportResult:
    """Write every folder and asset under ``folder`` to ``directory`` (created if needed).

    Assets whose content cannot be read are listed in the manifest's ``errors``. With
    ``permissions``, explicit permissions are saved too, by user login and group name
    (ids differ between PAWs); the start folder keeps its effective permissions, since
    they usually come from above it.

    ``access``: a :class:`pypaw.access.TemporaryAccess`. When an asset cannot be read (403),
    Full control is taken along its folders, from the start folder down, and the read is
    tried again; everything is put back when ``access`` exits.
    """
    directory = Path(directory)
    folder_ids: Dict[str, str] = {}
    (directory / "assets").mkdir(parents=True, exist_ok=True)
    result = ExportResult(directory)
    taken: set = set()
    saved_permissions: Dict[str, Any] = {}
    principals = Principals.load(paw) if permissions else None

    def keep_permissions(rel: str, asset_id: str, effective: bool = False) -> None:
        try:
            document = paw.content.get_permissions(asset_id, effective=effective)
        except PAWRestException as e:
            result.errors.append({"path": rel, "type": "permissions", "http_status": e.status_code})
            return
        named = to_names(document, principals, inherit=False if effective else None)
        result.unknown_principals.extend(u for u in named["unknown"] if u not in result.unknown_principals)
        if is_worth_keeping(named):
            saved_permissions[rel] = named

    if permissions:
        root_id = resolve_folder_id(paw, folder)
        if root_id:
            keep_permissions("", root_id, effective=True)
    for i, (path, asset) in enumerate(walk(paw, folder), start=1):
        rel = _rel(path, folder)
        if progress:
            progress(i, rel)
        if permissions:
            keep_permissions(rel, asset.id)
        if asset.is_folder:
            result.folders.append(rel)
            folder_ids[rel] = asset.id
            continue
        try:
            try:
                content = read_content(paw, asset, path)
            except PAWRestException as e:
                if access is None or e.status_code != 403:
                    raise
                from pypaw.access import ensure_chain  # local: access imports package

                parts = rel.split("/")
                if "" not in folder_ids:
                    folder_ids[""] = resolve_folder_id(paw, folder) or ""
                chain = [(folder_ids[""], folder.strip("/"))] if folder_ids[""] else []
                chain += [
                    (folder_ids[p], p) for p in ("/".join(parts[:i]) for i in range(1, len(parts))) if p in folder_ids
                ]
                ensure_chain(access, chain + [(asset.id, rel)])
                content = read_content(paw, asset, path)
        except PAWRestException as e:
            result.errors.append({"path": rel, "type": asset.type, "http_status": e.status_code})
            continue
        meta = {k: v for k, v in asset.raw.items() if k in ("name", "type", "id", "custom_properties", "version")}
        record = {"asset": {**meta, "path": rel}, "content": content}
        text = json.dumps(record, indent=1, ensure_ascii=False, sort_keys=True)
        file = _file_name(rel, asset.type or "asset", taken)
        (directory / file).parent.mkdir(parents=True, exist_ok=True)
        (directory / file).write_text(text, encoding="utf-8")
        result.assets.append(
            {
                "path": rel,
                "name": asset.name,
                "type": asset.type,
                "id": asset.id,
                "file": file,
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            }
        )
    manifest = {
        "format": FORMAT,
        "pypaw": __version__,
        "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_folder": folder.strip("/"),
        "folders": result.folders,
        "assets": result.assets,
        "errors": result.errors,
    }
    if permissions:
        manifest["permissions"] = saved_permissions
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    return result


# import -------------------------------------------------------------------------------
def _prepare(record: Dict[str, Any], rename: Optional[Callable[[str], str]], known: Any = ()):
    """``(content, custom_properties, changes, warnings)`` ready to write to the target.

    Instance references are remapped in the content and in ``custom_properties`` (a
    view keeps its server there). ``custom_properties.path`` is left out: it describes
    where the asset sat in the source and the target sets its own.
    """
    props = {k: v for k, v in (record["asset"].get("custom_properties") or {}).items() if k != "path"}
    doc = {"content": record["content"], "custom_properties": props}
    changes: List[Change] = []
    warnings: List[Reference] = []
    if rename is not None:
        doc, changes, warnings = remap_instances(doc, rename, known)
    return doc["content"], doc["custom_properties"], changes, warnings


@dataclass
class Action:
    """One step of an import plan."""

    kind: str  # create-folder | create | update | skip | error | permissions
    path: str  # target path
    type: str = ""
    file: str = ""
    target_id: str = ""
    changes: List[Change] = field(default_factory=list)
    warnings: List[Reference] = field(default_factory=list)
    note: str = ""
    permissions: Optional[Dict[str, Any]] = None  # body for set_permissions, ids of the target
    missing: List[str] = field(default_factory=list)  # users/groups unknown on the target
    written_id: str = ""  # the asset the permissions were written to (set by apply_import)


def load_manifest(directory: "str | Path") -> Dict[str, Any]:
    manifest = json.loads((Path(directory) / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format") != FORMAT:
        raise ValueError(f"not a {FORMAT} package: {manifest.get('format')!r}")
    return manifest


class _Locator:
    """Finds assets by path through listings by id, which work with every login mode.

    Path lookups below the top level fail on some PAW versions, and their /pacontent
    fallback refuses OAuth tokens; listing children by id does not. Listings are cached
    and kept up to date with what an import creates.
    """

    _MISSING = object()

    def __init__(self, paw):
        self._paw = paw
        self._ids: Dict[str, Any] = {}
        self._children: Dict[str, List[Asset]] = {}

    @staticmethod
    def _key(path: str) -> str:
        return path.strip("/").lower()

    def folder_id(self, path: str) -> Any:
        """The folder's id; ``None`` for a top-level folder; ``_MISSING`` if absent."""
        path = path.strip("/")
        if "/" not in path:
            return None
        key = self._key(path)
        if key not in self._ids:
            match = self.find(path)
            self._ids[key] = match.id if match is not None and match.is_folder else self._MISSING
        return self._ids[key]

    def children(self, path: str) -> List[Asset]:
        path = path.strip("/")
        key = self._key(path)
        if key not in self._children:
            folder_id = self.folder_id(path)
            if folder_id is self._MISSING:
                self._children[key] = []
            elif folder_id is None:
                try:
                    self._children[key] = self._paw.content.get_children(path)
                except PAWRestException as e:
                    if e.status_code != 404:
                        raise
                    self._children[key] = []
            else:
                self._children[key] = self._paw.content.get_children_by_id(folder_id)
        return self._children[key]

    def find(self, path: str) -> Optional[Asset]:
        parent, _, name = path.strip("/").rpartition("/")
        if not parent:
            return None
        return next((c for c in self.children(parent) if (c.name or "").lower() == name.lower()), None)

    def parent_id(self, path: str) -> Optional[str]:
        """The id to create ``path`` under, when known."""
        folder_id = self.folder_id(path.strip("/").rpartition("/")[0])
        return None if folder_id is self._MISSING else folder_id

    def added(self, path: str, asset: Optional[Asset]) -> None:
        parent = path.strip("/").rpartition("/")[0]
        if asset is not None and asset.id:
            self.children(parent).append(asset)
            if asset.is_folder:
                self._ids[self._key(path)] = asset.id
                self._children[self._key(path)] = []
        else:  # no id in PAW's answer: forget what we knew, list again when needed
            self._children.pop(self._key(parent), None)
            self._ids.pop(self._key(path), None)


def plan_import(
    paw,
    directory: "str | Path",
    target_folder: str,
    rename: Optional[Callable[[str], str]] = None,
    known: Any = (),
    overwrite: bool = True,
    principals: Optional[Principals] = None,
    permission_mode: str = "align",
    users: bool = True,
    delete_missing: bool = False,
) -> List[Action]:
    """What importing the package into ``target_folder`` would do. Reads only.

    ``rename`` maps an instance name to its name in the target environment (see
    ``pypaw.remap.InstanceNaming``); ``None`` keeps the content unchanged. Existing
    assets are updated when ``overwrite`` is true (the default), else skipped. Assets of
    the target that are not in the package are always kept; those in a folder whose
    permissions change are listed as ``keep`` actions (information only).

    With ``principals`` (the target's users and groups), the permissions saved in the
    package are planned too, as ``permissions`` actions after all the others; users and
    groups the target lacks are listed in ``missing`` and left out. ``permission_mode``
    says what happens to folders and assets that already exist on the target:

    - ``align`` (default): they get the package's permissions exactly, except where a user
      or group of the package is missing on the target: then nothing is removed there,
      the entries found are added (as ``merge``), so a folder is never closed by mistake;
    - ``replace``: an exact copy, even when principals are missing;
    - ``merge``: the package's entries are added, none removed;
    - ``new``: their permissions are left alone (only what this import creates gets the
      package's).

    ``users=False`` keeps only the rights given to groups.

    ``delete_missing``: folders and assets under ``target_folder`` that the package does
    not have are planned as ``delete`` actions, deepest first, instead of being kept.
    Refused when the package lists assets it could not read: they would look missing.
    """
    if permission_mode not in ("align", "new", "merge", "replace"):
        raise ValueError(f"permission_mode must be align, new, merge or replace, not {permission_mode!r}")
    directory = Path(directory)
    manifest = load_manifest(directory)
    root = target_folder.strip("/")
    actions: List[Action] = []
    locate = _Locator(paw)

    if "/" in root and locate.find(root) is None:
        actions.append(Action("create-folder", root, "folder"))
    for rel in sorted(manifest["folders"], key=lambda p: p.count("/")):
        path = f"{root}/{rel}"
        if locate.find(path) is None:
            actions.append(Action("create-folder", path, "folder"))

    for entry in manifest["assets"]:
        path = f"{root}/{entry['path']}"
        record = json.loads((directory / entry["file"]).read_text(encoding="utf-8"))
        _, _, changes, warnings = _prepare(record, rename, known)
        current = locate.find(path)
        if current is None:
            kind, note = "create", ""
        elif (current.type or "").lower() != (entry["type"] or "").lower():
            kind, note = "error", f"a {current.type} already has this path"
        elif overwrite:
            kind, note = "update", ""
        else:
            kind, note = "skip", "exists (use overwrite to update it)"
        actions.append(
            Action(kind, path, entry["type"], entry["file"], current.id if current else "", changes, warnings, note)
        )
    changed_folders: List[Tuple[str, Asset]] = []
    if principals is not None:
        created = {a.path.lower() for a in actions if a.kind in ("create", "create-folder")}
        for rel, named in sorted((manifest.get("permissions") or {}).items(), key=lambda kv: kv[0].count("/")):
            path = f"{root}/{rel}" if rel else root
            if not users:
                named = groups_only(named)
            body, missing = to_ids(named, principals)
            locked_out = not body["inherit"] and not body["permissions"]
            if missing and locked_out:
                # nobody found and inheritance cut: only admins would see it, keep inheritance
                body["inherit"] = True
            existing = None if path.lower() in created else locate.find(path)
            if existing is not None and not body["inherit"] and not body["permissions"]:
                # it would leave the asset to administrators only: never on something that exists
                actions.append(Action("skip", path, "permissions", note="package grants nobody: permissions kept"))
                continue
            if existing is not None and permission_mode == "new":
                actions.append(Action("skip", path, "permissions", note="exists: permissions kept", missing=missing))
                continue
            target_id = existing.id if existing is not None else ""
            mode = permission_mode
            if mode == "align":
                mode = "merge" if missing else "replace"
            if existing is not None:
                current = paw.content.get_permissions(existing.id)
                if mode == "merge":
                    inherited = None
                    if not isinstance(current, dict) or current.get("inherit", True):
                        inherited = paw.content.get_permissions(existing.id, effective=True)
                    body = merge(current, body, inherited)
                if same(current, body):
                    actions.append(Action("skip", path, "permissions", target_id, note="permissions already match"))
                    continue
            note = f"{len(body['permissions'])} entries, inherit {'on' if body['inherit'] else 'off'}"
            if existing is not None:
                note += f" ({mode} on an existing asset{_diff_note(current, body, principals)})"
                changed_folders.append((path, existing))
            if missing and locked_out:
                note += " (inheritance kept: none of its users or groups exist on the target)"
            elif missing:
                note += f" ({len(missing)} missing on the target, skipped)"
            actions.append(
                Action("permissions", path, "permissions", "", target_id, note=note, permissions=body, missing=missing)
            )
    in_package = {f"{root}/{rel}".lower() for rel in manifest["folders"]}
    in_package |= {f"{root}/{e['path']}".lower() for e in manifest["assets"]}
    if delete_missing:
        if manifest.get("errors"):
            raise ValueError(
                f"the package lists {len(manifest['errors'])} assets it could not read: they would look missing "
                "and be deleted. Export again (with --grant-access if needed) before deleting."
            )
        if locate.find(root) is not None or "/" not in root:
            extra = [(path, asset) for path, asset in walk(paw, root) if path.lower() not in in_package]
            # a folder missing from the package goes with everything under it; deepest first
            for path, asset in sorted(extra, key=lambda pair: -pair[0].count("/")):
                note = "not in the package: deleted (content and permissions backed up first)"
                actions.append(Action("delete", path, asset.type or "", target_id=asset.id, note=note))
        return actions
    # assets of the target that the package does not have: kept, but say so where their folder changes
    for folder_path, folder in changed_folders:
        if not folder.is_folder:
            continue
        for child in locate.children(folder_path):
            child_path = f"{folder_path}/{child.name}"
            if child_path.lower() in in_package:
                continue
            try:
                inherits = bool((paw.content.get_permissions(child.id) or {}).get("inherit", True))
            except PAWRestException:
                inherits = None
            note = "not in the package: kept" + (
                "; inherits from this folder, whose permissions change" if inherits else ""
            )
            actions.append(Action("keep", child_path, child.type or "", target_id=child.id, note=note))
    return actions


def _diff_note(current: Any, body: Dict[str, Any], principals: Optional[Principals]) -> str:
    """``"; adds group:X; removes user:Y"`` between two permissions documents."""

    def names(document):
        out = set()
        for entry in (document or {}).get("permissions", []):
            for kind in ("user", "group"):
                if kind in entry and entry.get("permissions"):
                    label = principals.name(kind, entry[kind]) if principals else None
                    out.add(f"{kind}:{label or entry[kind]}")
        return out

    before, after = names(current if isinstance(current, dict) else {}), names(body)
    parts = []
    if after - before:
        parts.append("adds " + ", ".join(sorted(after - before)))
    if before - after:
        parts.append("removes " + ", ".join(sorted(before - after)))
    return ("; " + "; ".join(parts)) if parts else ""


def apply_import(
    paw,
    directory: "str | Path",
    actions: List[Action],
    rename: Optional[Callable[[str], str]] = None,
    backup_dir: "str | Path | None" = None,
    progress: Optional[Callable[[int, Action], None]] = None,
    access: Any = None,
) -> List[Action]:
    """Carry out a plan from :func:`plan_import`. Returns the actions that failed.

    ``access``: a :class:`pypaw.access.TemporaryAccess` that granted the logged-in user Full
    control. Permissions planned for an asset it granted are written when it puts things
    back, at the end, so the access lasts for the whole import.

    Before an update, the current content of the target asset is saved under
    ``backup_dir`` (required when the plan updates anything).
    """
    directory = Path(directory)
    if any(a.kind == "update" or (a.kind == "permissions" and a.target_id) for a in actions) and backup_dir is None:
        raise ValueError("backup_dir is required to update existing assets")
    failed: List[Action] = []
    locate = _Locator(paw)
    deletes = [a for a in actions if a.kind == "delete"]
    if deletes and backup_dir is None:
        raise ValueError("backup_dir is required to delete assets")
    actions = [a for a in actions if a.kind != "delete"] + deletes  # deletions always last
    for i, action in enumerate(actions, start=1):
        if progress:
            progress(i, action)
        if action.kind == "delete":
            if failed:
                action.note = "not deleted: other changes failed"
                failed.append(action)
                continue
            try:
                _backup_before_delete(paw, action, Path(backup_dir), access)
                paw.content.delete(action.target_id)
            except (PAWRestException, OSError) as e:
                action.note = f"not deleted: {getattr(e, 'message', str(e))[:200]}"
                failed.append(action)
            continue
        parent, _, name = action.path.rpartition("/")
        try:
            if action.kind == "create-folder":
                folder = paw.content.create_folder(name, parent, parent_id=locate.parent_id(action.path))
                locate.added(action.path, folder)
            elif action.kind in ("create", "update"):
                record = json.loads((directory / action.file).read_text(encoding="utf-8"))
                content, props, _, _ = _prepare(record, rename)
                extra = {"custom_properties": props} if props else {}
                if action.kind == "create":
                    parent_id = locate.parent_id(action.path)
                    created = paw.content.create(name, action.type, parent, content, parent_id=parent_id, **extra)
                    locate.added(action.path, created)
                else:
                    backup = Path(backup_dir) / action.file
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    current = paw.content.get_content(action.target_id)
                    backup.write_text(json.dumps(current, indent=1, ensure_ascii=False), encoding="utf-8")
                    paw.content.update(action.target_id, action.type, content, **extra)
            elif action.kind == "permissions":
                target = locate.find(action.path)
                if target is None:
                    action.note = "not found on the target"
                    failed.append(action)
                    continue
                if action.target_id:  # an existing asset: keep what it had, to restore it
                    if backup_dir is None:
                        raise ValueError("backup_dir is required to change permissions of existing assets")
                    saved = Path(backup_dir) / "permissions" / (re.sub(r"[^A-Za-z0-9_.-]", "_", target.id) + ".json")
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    current = _permissions_before(paw, target.id, access)
                    saved.write_text(
                        json.dumps({"id": target.id, "path": action.path, "permissions": current}), "utf-8"
                    )
                action.written_id = target.id  # for verify_permissions
                if access is not None and access.is_granted(target.id):
                    access.set_final(target.id, action.permissions)
                    continue
                paw.content.set_permissions(target.id, action.permissions)
        except PAWRestException as e:
            action.note = f"HTTP {e.status_code}: {e.message[:200]}"
            failed.append(action)
    return failed


def verify_permissions(paw, actions: List[Action]) -> List[Action]:
    """Read back, at the very end, the permissions an import wrote, and return the actions
    whose asset does not hold them (inheritance included). Run it after any temporary
    access was put back: a later change on a parent must not go unnoticed."""

    def norm(document):
        document = document if isinstance(document, dict) else {}
        entries = sorted(
            (k, e[k], tuple(sorted(e.get("permissions") or [])))
            for e in document.get("permissions", [])
            for k in ("user", "group")
            if k in e and e.get("permissions")
        )
        return bool(document.get("inherit", True)), entries

    wrong = []
    for action in actions:
        if action.kind != "permissions" or not action.written_id or action.permissions is None:
            continue
        try:
            held = paw.content.get_permissions(action.written_id)
        except PAWRestException as e:
            action.note = f"could not read back: HTTP {e.status_code}"
            wrong.append(action)
            continue
        if norm(held) != norm(action.permissions):
            inherit, entries = norm(held)
            action.note = f"not held: PAW has inherit {'on' if inherit else 'off'} and {len(entries)} entries"
            wrong.append(action)
    return wrong


def _permissions_before(paw, asset_id: str, access: Any) -> Dict[str, Any]:
    """Permissions as they were before any temporary access (see TemporaryAccess.permissions_before)."""
    return access.permissions_before(asset_id) if access is not None else paw.content.get_permissions(asset_id)


def _backup_before_delete(paw, action: Action, backup_dir: Path, access: Any = None) -> None:
    """Save what is needed to recreate an asset; raises (and nothing is deleted) if it cannot."""
    record: Dict[str, Any] = {"path": action.path, "type": action.type, "id": action.target_id}
    if action.type.lower() != "folder":
        asset = paw.content.get(action.target_id)
        record["custom_properties"] = asset.raw.get("custom_properties")
        record["content"] = clean_content(paw.content.get_content(action.target_id))
    record["permissions"] = _permissions_before(paw, action.target_id, access)
    folder = backup_dir / "deleted"
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", action.target_id) + ".json"
    (folder / name).write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8")


def deleted_records(backup_dir: "str | Path") -> List[Dict[str, Any]]:
    """What an import deleted and saved under ``backup_dir``, parents first."""
    files = (Path(backup_dir) / "deleted").glob("*.json")
    records = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    return sorted(records, key=lambda r: (r["path"].count("/"), r["path"]))


def restore_deleted(paw, backup_dir: "str | Path", access: Any = None, dry_run: bool = False) -> List[Dict[str, Any]]:
    """Recreate the folders and assets an import deleted, with their own permissions.

    PAW gives them new ids: favourites, links and anything that pointed at the old ids
    do not follow. Returns one entry per saved record: ``{"path", "type", "status", "note",
    "id"}`` with status ``recreated``, ``exists`` (left alone), ``would recreate`` (dry run)
    or ``failed``. ``access`` (a :class:`pypaw.access.TemporaryAccess`) opens the parent
    folders first when the logged-in user cannot write there.
    """
    report = []
    locate = _Locator(paw)
    for record in deleted_records(backup_dir):
        path = record["path"]
        parent, _, name = path.rpartition("/")
        entry = {"path": path, "type": record["type"], "status": "", "note": "", "id": None}
        report.append(entry)
        try:
            if access is not None and not dry_run:
                access.ensure_path(parent)
            if locate.find(path) is not None:
                entry["status"] = "exists"
                continue
            if dry_run:
                saved = record.get("permissions") or {}
                own = [e for e in saved.get("permissions", []) if e.get("permissions")]
                inherit = "inherits" if saved.get("inherit", True) else "inheritance cut"
                entry["status"], entry["note"] = "would recreate", f"{inherit}, {len(own)} own entries"
                continue
            if record["type"].lower() == "folder":
                created = paw.content.create_folder(name, parent, parent_id=locate.parent_id(path))
            else:
                extra = {"custom_properties": record["custom_properties"]} if record.get("custom_properties") else {}
                created = paw.content.create(
                    name, record["type"], parent, record["content"], parent_id=locate.parent_id(path), **extra
                )
            locate.added(path, created)
            entry["id"] = getattr(created, "id", None)
            permissions = record.get("permissions") or {}
            body = {
                "permissions": [e for e in permissions.get("permissions", []) if e.get("permissions")],
                "inherit": bool(permissions.get("inherit", True)),
            }
            if entry["id"] and (body["permissions"] or not body["inherit"]):
                paw.content.set_permissions(entry["id"], body)  # read back by set_permissions
                entry["note"] = f"own permissions put back ({len(body['permissions'])} entries)"
            else:
                entry["note"] = "inherits from its folder, as before"
            entry["status"] = "recreated"
        except PAWRestException as e:
            entry["status"], entry["note"] = "failed", f"HTTP {e.status_code}: {e.message[:200]}"
    return report


def restore_permissions(paw, backup_dir: "str | Path") -> List[str]:
    """Put back the permissions an import saved before changing existing assets.

    Returns the paths that failed.
    """
    failed = []
    for file in sorted((Path(backup_dir) / "permissions").glob("*.json")):
        saved = json.loads(file.read_text(encoding="utf-8"))
        current = saved["permissions"]
        body = {
            "permissions": [e for e in current.get("permissions", []) if "user" in e or "group" in e],
            "inherit": bool(current.get("inherit", True)),
        }
        try:
            paw.content.set_permissions(saved["id"], body)
        except PAWRestException:
            failed.append(saved["path"])
    return failed
