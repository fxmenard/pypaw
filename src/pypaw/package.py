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
    overwrite: bool = False,
    principals: Optional[Principals] = None,
    permission_mode: str = "new",
    users: bool = True,
) -> List[Action]:
    """What importing the package into ``target_folder`` would do. Reads only.

    ``rename`` maps an instance name to its name in the target environment (see
    ``pypaw.remap.InstanceNaming``); ``None`` keeps the content unchanged. Existing
    assets are updated when ``overwrite`` is true, else skipped. With ``principals``
    (the target's users and groups), the permissions saved in the package are planned
    too, as ``permissions`` actions after all the others; users and groups the target
    lacks are listed in ``missing`` and left out. ``permission_mode`` says what happens
    to assets that already exist on the target: ``new`` leaves their permissions alone
    (only assets this import creates get the package's), ``merge`` adds the package's
    entries without removing any, ``replace`` makes them an exact copy. ``users=False``
    keeps only the rights given to groups.
    """
    if permission_mode not in ("new", "merge", "replace"):
        raise ValueError(f"permission_mode must be new, merge or replace, not {permission_mode!r}")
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
            if existing is not None and permission_mode == "new":
                actions.append(Action("skip", path, "permissions", note="exists: permissions kept", missing=missing))
                continue
            target_id = existing.id if existing is not None else ""
            if existing is not None:
                current = paw.content.get_permissions(existing.id)
                if permission_mode == "merge":
                    inherited = None
                    if not isinstance(current, dict) or current.get("inherit", True):
                        inherited = paw.content.get_permissions(existing.id, effective=True)
                    body = merge(current, body, inherited)
                if same(current, body):
                    actions.append(Action("skip", path, "permissions", target_id, note="permissions already match"))
                    continue
            note = f"{len(body['permissions'])} entries, inherit {'on' if body['inherit'] else 'off'}"
            if existing is not None:
                note += f" ({permission_mode} on an existing asset)"
            if missing and locked_out:
                note += " (inheritance kept: none of its users or groups exist on the target)"
            elif missing:
                note += f" ({len(missing)} missing on the target, skipped)"
            actions.append(
                Action("permissions", path, "permissions", "", target_id, note=note, permissions=body, missing=missing)
            )
    return actions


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
    for i, action in enumerate(actions, start=1):
        if progress:
            progress(i, action)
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
                    current = paw.content.get_permissions(target.id)
                    saved.write_text(
                        json.dumps({"id": target.id, "path": action.path, "permissions": current}), "utf-8"
                    )
                if access is not None and access.is_granted(target.id):
                    access.set_final(target.id, action.permissions)
                    continue
                paw.content.set_permissions(target.id, action.permissions)
        except PAWRestException as e:
            action.note = f"HTTP {e.status_code}: {e.message[:200]}"
            failed.append(action)
    return failed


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
