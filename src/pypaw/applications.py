"""Workspace applications (Applications and Plans): read, export and plan an import. No writes yet.

PAW keeps applications in a separate service, ``/plan-service/api/v1``, which the
Applications and Plans page uses [Observed, PAW 2.1.25, session login; not documented by IBM]:

- ``GET AppsAndPlans?$filter=plans eq true and apps eq true`` lists them;
- ``GET Applications('<id>')?$expand=Announcements,Workflows`` returns one in full;
- the application is also a content asset (type ``application``, under ``/shared``), whose
  permissions are read like any asset's.

What an application points at, as seen so far:

- tasks (``Workflows[*].phases[*].workUnits[*].tasks[*]``) name a book, websheet or view by
  ``assetId`` (a content asset id), sometimes also by ``path``;
- ``planContent.participants`` lists users by content permission id (with ``wa-user-id`` and
  ``name``) and groups;
- ``workUnits[*].assignees`` lists users and groups by user admin id, with ``displayName``;
- ``planContent.logo`` holds the logo itself (base64).

So moving one to another PAW means: find each asset by its path on the target and use its
id, find each user and group by name, and keep everything else. :func:`plan_import` does
that and reports what is missing, without writing. Creating the application on the target
starts with :meth:`ApplicationService.create` (``POST Applications`` without workflows, then the
permissions, as the page does [Observed]); adding sections and tasks, and updating an
existing application, are not implemented: those requests have not been seen yet.

Example::

    apps = ApplicationService(paw)
    for entry in apps.get_all():
        print(entry["type"], entry["name"])
    exported = apps.export(app_id, "packages/apps/Planning")
    plan = ApplicationService(target).plan_import("packages/apps/Planning", rename_path=lambda p: p)
    print(plan.missing_assets, plan.missing_principals)
"""

from __future__ import annotations

import copy
import difflib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from pypaw.exceptions import PAWRestException
from pypaw.permissions import Principals, to_ids, to_names

TASKS = ("Workflows", "phases", "workUnits", "tasks")


def _tasks(definition: Dict[str, Any]):
    """Yield ``(location, task)`` for every task of every workflow."""
    for w, workflow in enumerate(definition.get("Workflows") or []):
        for p, phase in enumerate(workflow.get("phases") or []):
            for u, unit in enumerate(phase.get("workUnits") or []):
                for t, task in enumerate(unit.get("tasks") or []):
                    yield f"$.Workflows[{w}].phases[{p}].workUnits[{u}].tasks[{t}]", task


def _assignees(definition: Dict[str, Any]):
    """Yield ``(location, kind, entry)`` for every user and group a work unit is assigned to."""
    for w, workflow in enumerate(definition.get("Workflows") or []):
        for p, phase in enumerate(workflow.get("phases") or []):
            for u, unit in enumerate(phase.get("workUnits") or []):
                assignees = unit.get("assignees") or {}
                for kind in ("users", "groups"):
                    for i, entry in enumerate(assignees.get(kind) or []):
                        yield f"$.Workflows[{w}].phases[{p}].workUnits[{u}].assignees.{kind}[{i}]", kind, entry


def _participants(definition: Dict[str, Any]):
    participants = (definition.get("planContent") or {}).get("participants") or {}
    for kind in ("users", "groups"):
        for i, entry in enumerate(participants.get(kind) or []):
            yield f"$.planContent.participants.{kind}[{i}]", kind, entry


def _entry_name(entry: Dict[str, Any]) -> Optional[str]:
    return entry.get("displayName") or entry.get("name") or entry.get("loginId")


LOGIN_IN_NAME = re.compile(r"\(([^()]+)\)\s*$")  # "Full Name (LOGIN)", as participants show users


def _people(definition: Dict[str, Any]):
    """Every user and group the application names: participants, then assignees."""
    yield from _participants(definition)
    yield from _assignees(definition)


@dataclass
class Reference:
    """A task's asset, as exported: where it sits in the definition and the asset's path."""

    location: str
    asset_id: str
    path: Optional[str]
    type: Optional[str]
    name: Optional[str] = None


@dataclass
class ApplicationPlan:
    """What importing an exported application would do on this PAW. Nothing is written."""

    name: str
    path: str
    definition: Dict[str, Any]  # with this PAW's ids in place of the source's
    references: List[Dict[str, Any]] = field(default_factory=list)  # path, source id, target id
    missing_assets: List[str] = field(default_factory=list)
    missing_principals: List[str] = field(default_factory=list)  # groups not on this PAW: they block
    skipped_users: List[str] = field(default_factory=list)  # users not on this PAW: left out, reported
    unnamed_on_source: List[str] = field(default_factory=list)  # ids the source could not name (deleted?)
    dropped_tabs: List[str] = field(default_factory=list)  # selectedTabId not found in the target book
    instances: List[Any] = field(default_factory=list)  # (source, target) TM1 instances in data scopes
    skipped_groups: List[str] = field(default_factory=list)  # left out (skip_missing_groups)
    affected_tasks: List[str] = field(default_factory=list)  # "<task group>: loses group <name>"
    unassigned_tasks: List[str] = field(default_factory=list)  # task groups left with nobody assigned
    group_suggestions: Dict[str, List[str]] = field(default_factory=dict)  # missing group -> close names here
    permissions: Optional[Dict[str, Any]] = None  # body for the application asset, this PAW's ids
    exists: Optional[str] = None  # id of an application already at that path on this PAW

    @property
    def ok(self) -> bool:
        """Missing assets and groups block an import; missing users are left out and reported."""
        return not self.missing_assets and not self.missing_principals


def _fold(name: str) -> str:
    """A name compared loosely: garbled UTF-8 repaired, accents and case dropped, spaces squeezed."""
    try:
        name = name.encode("latin-1").decode("utf-8")  # "SociÃ©tÃ©" -> "Société"
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", plain).strip().lower()


def similar_names(name: str, candidates: List[str], cutoff: float = 0.85) -> List[str]:
    """Names of ``candidates`` close to ``name`` (accents, case, garbled encoding, small typos), best
    first. Only suggestions: never use one without a person choosing it."""
    folded = {}
    for c in candidates:
        folded.setdefault(_fold(c), []).append(c)
    exact = folded.get(_fold(name), [])
    close = difflib.get_close_matches(_fold(name), list(folded), n=3, cutoff=cutoff)
    result = list(exact)
    for key in close:
        result += [c for c in folded[key] if c not in result]
    return result[:5]


def _rename(entry: Dict[str, Any], user: Any) -> None:
    """Give ``entry`` the user's current name, in the form the entry used ("Name (LOGIN)" or "Name")."""
    if not user.name:
        return
    for key in ("name", "loginId", "displayName"):
        old = entry.get(key)
        if not old:
            continue
        with_login = LOGIN_IN_NAME.search(str(old)) and user.login_id
        entry[key] = f"{user.name} ({user.login_id})" if with_login else user.name


def _units(definition: Dict[str, Any]):
    """Every work unit (section) of every workflow."""
    for workflow in definition.get("Workflows") or []:
        for phase in workflow.get("phases") or []:
            yield from phase.get("workUnits") or []


UNIT_KEYS_DROPPED = (  # state of a running plan, or ids PAW gives: never copied to a new application
    "id",
    "activeUsers",
    "daActionLogs",
    "dimensionalTaskState",
    "events",
    "regularTaskHistory",
    "taskPosition",
)


def phases_patch(definition: Dict[str, Any], include_tasks: bool = False) -> List[Dict[str, Any]]:
    """The JSON Patch the page sends to add sections to a new application's workflow
    (``[{"op": "add", "path": "/phases", "value": [...]}]``) [Observed for a section without
    tasks]. Ids and run-time state are dropped (PAW gives new ones; the page sends ``"id": ""``);
    tasks are left out unless ``include_tasks`` [Untested: how the page adds them is not seen]."""
    phases = []
    workflows = definition.get("Workflows") or []
    for phase in (workflows[0].get("phases") or []) if workflows else []:
        units = []
        for unit in phase.get("workUnits") or []:
            unit = {k: copy.deepcopy(v) for k, v in unit.items() if k not in UNIT_KEYS_DROPPED}
            unit["id"] = ""
            if include_tasks:
                unit["tasks"] = [{k: v for k, v in t.items() if k != "id"} for t in unit.get("tasks") or []]
            else:
                unit["tasks"] = []
            units.append(unit)
        phases.append({"name": phase.get("name") or "phase1", "workUnits": units})
    return [{"op": "add", "path": "/phases", "value": phases}]


def _names_of(phases: List[Dict[str, Any]]) -> List[str]:
    return [str(u.get("name")) for phase in phases for u in phase.get("workUnits") or []]


def _task_keys(tasks: List[Dict[str, Any]]) -> List[tuple]:
    return [(t.get("assetId"), t.get("name"), t.get("selectedTabId")) for t in tasks]


def _people_keys(participants: Any) -> tuple:
    participants = participants or {}
    return tuple(sorted(str(e.get("id")) for kind in ("users", "groups") for e in participants.get(kind) or []))


def _unit_name(definition: Dict[str, Any], location: str) -> str:
    """The name of the work unit (task group) an assignee ``location`` belongs to."""
    w, p, u = (int(n) for n in re.findall(r"\[(\d+)\]", location)[:3])
    unit = definition["Workflows"][w]["phases"][p]["workUnits"][u]
    return str(unit.get("name") or f"work unit {u + 1}")


def _drop_skipped(definition: Dict[str, Any], users_only: bool = False) -> List[str]:
    """Remove the users (and, unless ``users_only``, the groups) marked ``_skip`` from participants
    and assignees. Returns the work units that would then have nobody assigned."""
    kinds = ("users",) if users_only else ("users", "groups")
    unassigned = []
    participants = (definition.get("planContent") or {}).get("participants") or {}
    for kind in kinds:
        if isinstance(participants.get(kind), list):
            participants[kind] = [e for e in participants[kind] if not e.get("_skip")]
    for workflow in definition.get("Workflows") or []:
        for phase in workflow.get("phases") or []:
            for u, unit in enumerate(phase.get("workUnits") or []):
                assignees = unit.get("assignees") or {}
                had = any(assignees.get(k) for k in ("users", "groups"))
                for kind in kinds:
                    if isinstance(assignees.get(kind), list):
                        assignees[kind] = [e for e in assignees[kind] if not e.get("_skip")]
                left = [e for k in ("users", "groups") for e in assignees.get(k) or [] if not e.get("_skip")]
                if had and not left:
                    unassigned.append(str(unit.get("name") or f"work unit {u + 1}"))
    for container in [participants] + [
        u.get("assignees") or {}
        for w in definition.get("Workflows") or []
        for p in w.get("phases") or []
        for u in p.get("workUnits") or []
    ]:
        for kind in ("users", "groups"):
            for e in container.get(kind) or []:
                e.pop("_skip", None)
    return unassigned


class ApplicationImportError(PAWRestException):
    """An import that stopped part way: ``steps`` says what was done (``steps["done"]``) and the
    new application's id (``steps["create"]["id"]``), so that it can be cleaned."""

    def __init__(self, message: str, steps: Dict[str, Any]):
        super().__init__(message, 0)
        self.steps = steps


class ApplicationService:
    """Read Workspace applications and prepare moving them between PAWs (see the module doc)."""

    def __init__(self, paw: Any):
        self._paw = paw

    @property
    def _url(self) -> str:
        return f"{self._paw.rest.root_url}/plan-service/api/v1"

    # read ------------------------------------------------------------------------------------
    def get_all(self, plans: bool = True, apps: bool = True) -> List[Dict[str, Any]]:
        """Applications and plans, newest first, as the Applications and Plans page lists them."""
        params = {"$filter": f"plans eq {str(plans).lower()} and apps eq {str(apps).lower()}"}
        params["$orderby"] = "lastModified desc"
        answer = self._paw.rest.GET(f"{self._url}/AppsAndPlans", params=params).json()
        if isinstance(answer, dict) and isinstance(answer.get("value"), list):
            return answer["value"]
        if isinstance(answer, list):
            return answer
        raise PAWRestException(f"unexpected answer from AppsAndPlans: {type(answer).__name__}", 0)

    def get(self, app_id: str) -> Dict[str, Any]:
        """One application in full: plan content, workflows (with tasks) and announcements."""
        url = f"{self._url}/Applications('{app_id}')"
        return self._paw.rest.GET(url, params={"$expand": "Announcements,Workflows"}).json()

    def get_permissions(self, app_id: str, effective: bool = False) -> Dict[str, Any]:
        """The application's permissions, as for any asset (``effective``: the logged-in user's)."""
        kind = "effectivepermissions" if effective else "permissions"
        url = f"{self._paw.rest.root_url}/neo/idvisualizations/c/v2/{kind}/application/{app_id}"
        return self._paw.rest.GET(url).json()

    def references(self, definition: Dict[str, Any]) -> List[Reference]:
        """The assets the application's tasks open, with their path on this PAW."""
        refs = []
        for location, task in _tasks(definition):
            asset_id = task.get("assetId")
            if not asset_id:
                continue
            folder, kind = task.get("path"), task.get("type")
            path = f"{folder.rstrip('/')}/{task.get('name')}" if folder and task.get("name") else None
            try:
                asset = self._paw.content.get(asset_id)
                path, kind = asset.path or path, asset.type or kind
            except PAWRestException:
                pass  # unknown here: keep what the task says
            refs.append(Reference(location, asset_id, path, kind, task.get("name")))
        return refs

    # export ----------------------------------------------------------------------------------
    def export(self, app_id: str, directory: "str | Path") -> Dict[str, Any]:
        """Save the application to ``directory/application.json``: its definition, its permissions by
        name, and the path of every asset its tasks open (so that an import can find them by path).
        Returns the saved document."""
        definition = self.get(app_id)
        principals = Principals.load(self._paw)
        try:
            permissions = to_names(self.get_permissions(app_id), principals)
        except PAWRestException as e:
            permissions = {"error": f"HTTP {e.status_code}"}
        refs = self.references(definition)
        admin_logins = {u.id: u.login_id for u in self._paw.users.get_all() if u.id and u.login_id}
        people = []
        for location, kind, entry in _people(definition):
            login = None
            if kind == "users":
                login = admin_logins.get(entry.get("wa-user-id") or entry.get("id")) or principals.name(
                    "user", entry.get("id") or ""
                )
            people.append({"location": location, "kind": kind[:-1], "name": _entry_name(entry), "login": login})
        document = {
            "format": "pypaw-application/1",
            "name": definition.get("name"),
            "path": definition.get("path"),
            "definition": definition,
            "permissions": permissions,
            "references": [r.__dict__ for r in refs],
            "people": people,  # login of each user, found on the source PAW (None: unknown there)
            "unresolved": [r.asset_id for r in refs if not r.path],
        }
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "application.json").write_text(json.dumps(document, indent=1, ensure_ascii=False), "utf-8")
        return document

    # write -----------------------------------------------------------------------------------
    def _me(self) -> Dict[str, Any]:
        """The logged-in user as a participant entry (PAW refuses an application without them)."""
        me = self._paw.users.get_current()
        principals = Principals.load(self._paw)
        content_id = principals.user_id_for(me.id)
        if not content_id:
            raise PAWRestException("cannot tell the logged-in user's permissions id", 0)
        name = f"{me.name} ({me.login_id})" if me.name and me.login_id else (me.name or me.login_id or "")
        return {"name": name, "wa-user-id": me.id, "id": content_id}

    def create(
        self, plan: ApplicationPlan, name: Optional[str] = None, dry_run: bool = True, me: Optional[dict] = None
    ) -> Dict[str, Any]:
        """Create the application of ``plan`` on this PAW (session login), closed, without sections,
        tasks or permissions (see :meth:`import_application` for the whole sequence).

        PAW refuses an application whose participants do not include the logged-in user (403):
        they are added when missing, and ``result["added_me"]`` says so. ``dry_run`` (the default)
        only returns what would be sent. Refused when the plan is not ready or the name is taken.
        Returns ``{"post": body, "permissions": body, "id": new id or None, "added_me": bool}``.
        """
        from pypaw.auth import SessionLogin

        target_name = name or plan.name
        body = creation_body(plan.definition, target_name)
        rights = permissions_body(plan.permissions or {"permissions": [], "inherit": True})
        result = {"post": body, "permissions": rights, "id": None, "added_me": False}
        participants = body["planContent"].setdefault("participants", {})
        users = participants.setdefault("users", [])
        if me is None:
            try:
                me = self._me()  # a read: also in a dry run, so that the preview says it
            except (PAWRestException, AttributeError):
                if not dry_run:
                    raise
        if me is not None and not any(u.get("id") == me["id"] for u in users):
            users.append(dict(me))
            result["added_me"] = True
        elif me is None:
            result["added_me"] = None  # not known in a dry run without a lookup
        if dry_run:
            return result
        if not plan.ok:
            raise PAWRestException("the plan is not ready (missing assets or groups): nothing was created", 0)
        from pypaw.package import _Locator  # local: package imports a lot

        folder = (plan.path or "/shared/x").rsplit("/", 1)[0]
        if _Locator(self._paw).find(f"{folder}/{target_name}") is not None:
            raise PAWRestException(f"{folder}/{target_name} already exists; use update", 0)
        if not isinstance(getattr(self._paw.rest, "auth", None), SessionLogin):
            raise PAWRestException("creating an application needs a session login (PAW_USER)", 0)
        created = self._paw.rest.POST(f"{self._url}/Applications", json=body).json()
        result["id"] = created.get("id") if isinstance(created, dict) else None
        return result

    def set_permissions(self, app_id: str, rights: Dict[str, Any]) -> None:
        """PATCH the application's permissions in the page's shape (:func:`permissions_body`). PAW
        only adds entries this way [Observed]; removing one is not known."""
        if rights.get("add_permissions"):
            url = f"{self._paw.rest.root_url}/neo/idvisualizations/c/v2/permissions/application/{app_id}"
            self._paw.rest.PATCH(url, json=rights)

    def set_participants(self, app_id: str, participants: Dict[str, Any], notify: bool = False) -> None:
        """Replace the participants (``add`` on ``/planContent/participants`` [Untested])."""
        url = f"{self._url}/Applications('{app_id}')"
        params = {"$locale": "en-US", "$notify": str(bool(notify)).lower()}
        self._paw.rest.PATCH(
            url, json=[{"op": "add", "path": "/planContent/participants", "value": participants}], params=params
        )

    def add_sections(
        self,
        app_id: str,
        definition: Dict[str, Any],
        include_tasks: bool = False,
        notify: bool = False,
        dry_run: bool = True,
        timeout: float = 120,
    ) -> Dict[str, Any]:
        """Add the sections of ``definition``, without tasks, to the (new) application ``app_id``: ``PATCH
        Applications('<id>')/Workflows('<id>')`` with :func:`phases_patch`, then wait on the
        ``Asynch('<id>')`` job PAW answers with. The workflow is the one PAW made with the
        application, read back here. ``notify=False`` (the page sends true) so that an import
        tells nobody [Untested]. ``dry_run`` (the default) only returns what would be sent."""

        patch = phases_patch(definition, include_tasks)
        result: Dict[str, Any] = {"patch": patch, "workflow_id": None, "job": None}
        if dry_run:
            return result
        workflows = self.get(app_id).get("Workflows") or []
        if len(workflows) != 1 or not workflows[0].get("id"):
            raise PAWRestException(f"expected one workflow on the new application, found {len(workflows)}", 0)
        if workflows[0].get("phases"):
            raise PAWRestException("the application already has sections; adding them again is refused", 0)
        result["workflow_id"] = workflows[0]["id"]
        url = f"{self._url}/Applications('{app_id}')/Workflows('{result['workflow_id']}')"
        params = {"$locale": "en-US", "$notify": str(bool(notify)).lower()}
        result.update(self._wait(self._paw.rest.PATCH(url, json=patch, params=params), timeout))
        wanted = self._section_names(definition)
        if not self._read_back(app_id, lambda phases: _names_of(phases) == wanted, timeout):
            raise PAWRestException(
                f"sections not confirmed: the application does not show them after the job ({result['status']})", 0
            )
        result["verified"] = True
        return result

    def _wait(self, answer: Any, timeout: float) -> Dict[str, Any]:
        """Follow the ``Asynch('<id>')`` job a plan-service PATCH answers with."""
        import time

        job = None
        try:
            body = answer.json()
            job = body.get("id") if isinstance(body, dict) else None
        except ValueError:
            pass
        location = answer.headers.get("Location", "") if hasattr(answer, "headers") else ""
        match = re.search(r"Asynch\('([^']+)'\)", location)
        job = job or (match.group(1) if match else None)
        result: Dict[str, Any] = {"job": job, "status": None}
        deadline = time.monotonic() + timeout
        missing = 0
        while job and time.monotonic() < deadline:
            try:
                state = self._paw.rest.GET(f"{self._url}/Asynch('{job}')").json()
            except PAWRestException as e:
                if e.status_code != 404:
                    raise
                # seen live: the job can be "not found" (gone once finished, or not there yet);
                # never a sign of success: the caller reads the result back
                missing += 1
                result["status"] = "job not found"
                if missing >= 3:
                    break
                time.sleep(1)
                continue
            status = str((state or {}).get("status") or (state or {}).get("state") or "").lower()
            result["status"] = status
            if status in ("done", "completed", "complete", "succeeded", "success", "finished"):
                break
            if status in ("failed", "error", "cancelled", "canceled"):
                raise PAWRestException(f"plan service job failed: {json.dumps(state)[:300]}", 0)
            time.sleep(1)
        return result

    def _read_back(self, app_id: str, check: Callable[[List[Dict[str, Any]]], bool], timeout: float) -> bool:
        """Read the application's workflow until ``check(phases)`` holds (the job may still run)."""
        import time

        deadline = time.monotonic() + timeout
        while True:
            workflows = self.get(app_id).get("Workflows") or []
            phases = (workflows[0].get("phases") or []) if workflows else []
            if check(phases):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(2)

    @staticmethod
    def _section_names(definition: Dict[str, Any]) -> List[str]:
        return [str(u.get("name")) for u in _units(definition)]

    def add_tasks(
        self, app_id: str, definition: Dict[str, Any], notify: bool = False, dry_run: bool = True, timeout: float = 120
    ) -> Dict[str, Any]:
        """Put the tasks of ``definition`` in the sections of application ``app_id``, matched by
        position (and checked by name): one ``replace`` of ``/phases/<id>/workUnits/<id>/tasks``
        per section, as the page does [Observed]. ``dry_run`` reads nothing and returns the patch
        with placeholders for the ids PAW gave the sections."""
        source = [
            (p_index, u_index, unit)
            for workflow in (definition.get("Workflows") or [])[:1]
            for p_index, phase in enumerate(workflow.get("phases") or [])
            for u_index, unit in enumerate(phase.get("workUnits") or [])
        ]
        if dry_run:
            ids = {(p, u): (f"<phase {p + 1}>", f"<section {u + 1}>") for p, u, _ in source}
            workflow_id = "<workflow>"
        else:
            target = self.get(app_id).get("Workflows") or []
            if len(target) != 1:
                raise PAWRestException(f"expected one workflow on the application, found {len(target)}", 0)
            workflow_id = target[0].get("id")
            ids = {}
            for p, phase in enumerate(target[0].get("phases") or []):
                for u, unit in enumerate(phase.get("workUnits") or []):
                    ids[(p, u)] = (phase.get("id"), unit.get("id"), unit.get("name"))
        patch = []
        for p, u, unit in source:
            if (p, u) not in ids:
                raise PAWRestException(f"section {unit.get('name')!r} is not on the application: add sections first", 0)
            phase_id, unit_id = ids[(p, u)][:2]
            if not dry_run and ids[(p, u)][2] != unit.get("name"):
                raise PAWRestException(f"sections do not match by name at position {u + 1}: nothing sent", 0)
            tasks = [{k: v for k, v in t.items() if k != "id"} for t in unit.get("tasks") or []]
            if tasks:
                patch.append({"op": "replace", "path": f"/phases/{phase_id}/workUnits/{unit_id}/tasks", "value": tasks})
        result: Dict[str, Any] = {"patch": patch, "workflow_id": workflow_id, "job": None}
        if dry_run or not patch:
            return result
        url = f"{self._url}/Applications('{app_id}')/Workflows('{workflow_id}')"
        params = {"$locale": "en-US", "$notify": str(bool(notify)).lower()}
        result.update(self._wait(self._paw.rest.PATCH(url, json=patch, params=params), timeout))
        wanted = [len(u.get("tasks") or []) for u in _units(definition)]

        def has_tasks(phases):
            return [len(u.get("tasks") or []) for phase in phases for u in phase.get("workUnits") or []] == wanted

        if not self._read_back(app_id, has_tasks, timeout):
            raise PAWRestException(
                f"tasks not confirmed: the sections do not show them after the job ({result['status']})", 0
            )
        result["verified"] = True
        return result

    def import_application(
        self,
        plan: ApplicationPlan,
        name: Optional[str] = None,
        dry_run: bool = True,
        keep_me: bool = False,
        resume_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create the application of ``plan``: the application (closed; the logged-in user added
        to its participants if needed, as PAW demands), its sections, their tasks, then its
        permissions, last, so that the steps before are not refused. Then, unless ``keep_me``,
        the logged-in user is taken out of the participants again when the source did not have
        them [Untested: PAW may refuse; then ``steps["me"]`` says they stayed]. The rights PAW
        gives the creator cannot be removed this way. Announcements and the plan's run state are
        not copied. With ``dry_run`` (the default) nothing is sent.

        On a failure, :class:`ApplicationImportError` carries the steps done so far
        (``error.steps``, with the new application's id) so that the caller can say what to clean.
        ``resume_id`` carries on with an application such an import created: the steps found
        done on it (its sections, by name) are skipped; tasks are written again (a replace).
        """
        steps: Dict[str, Any] = {"done": []}
        try:
            if resume_id:
                steps["create"] = self.create(plan, name=name, dry_run=True)
                steps["create"]["id"] = resume_id
                steps["done"].append("application (already there)")
            else:
                steps["create"] = self.create(plan, name=name, dry_run=dry_run)
            app_id = steps["create"]["id"] or "<new application>"
            if not dry_run and not steps["create"]["id"]:
                raise PAWRestException("PAW gave no id for the new application", 0)
            if not dry_run and not resume_id:
                steps["done"].append("application")
            existing: List[str] = []
            if resume_id:
                workflows = self.get(resume_id).get("Workflows") or []
                existing = _names_of((workflows[0].get("phases") or []) if workflows else [])
            wanted = self._section_names(plan.definition)
            if existing and existing != wanted:
                raise PAWRestException(f"the application has other sections than the package: {existing}", 0)
            if existing:
                steps["sections"] = {"patch": phases_patch(plan.definition), "skipped": True}
                steps["done"].append("sections (already there)")
            else:
                steps["sections"] = self.add_sections(app_id, plan.definition, dry_run=dry_run)
                if not dry_run:
                    steps["done"].append("sections")
            steps["tasks"] = self.add_tasks(app_id, plan.definition, dry_run=dry_run)
            if not dry_run:
                steps["done"].append("tasks")
                self.set_permissions(app_id, steps["create"]["permissions"])
                steps["done"].append("permissions")
            steps["me"] = "kept" if keep_me or steps["create"]["added_me"] is False else "would be removed"
            if not dry_run and steps["create"]["added_me"] and not keep_me:
                original = copy.deepcopy((plan.definition.get("planContent") or {}).get("participants") or {})
                try:
                    self.set_participants(app_id, original)
                    steps["me"] = "removed from the participants"
                except PAWRestException as e:
                    steps["me"] = f"kept in the participants: PAW refused to remove them (HTTP {e.status_code})"
        except PAWRestException as e:
            raise ApplicationImportError(str(e), steps) from e
        return steps

    def find_id(self, name: str) -> str:
        """The id of the one application named ``name`` (case ignored); an error if none or several."""
        found = [e for e in self.get_all() if str(e.get("name", "")).lower() == name.lower() and e.get("id")]
        if len(found) != 1:
            raise PAWRestException(f"{len(found)} applications named {name!r} on this PAW: name exactly one", 404)
        return found[0]["id"]

    def plan_update(
        self,
        plan: ApplicationPlan,
        app_id: Optional[str] = None,
        delete_extra_sections: bool = False,
        name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """What updating the existing application ``app_id`` (default: the one at the plan's path)
        from ``plan`` would send, without sending anything. Reads the target application.

        Same rules as for assets: what the source has is aligned; sections only the target has are
        kept and listed, and removed only with ``delete_extra_sections``. Sections are matched by
        name. Observed in the page's requests: ``add`` on ``/name`` and ``/description``,
        ``remove`` on ``/planContent/logo``, ``replace`` of a section's ``tasks`` and
        ``description``. Not observed, so [Untested]: changing other ``planContent`` fields,
        a section's assignees, adding a section to a phase that has some, removing a section,
        and removing permissions (the page's permission PATCH only adds).
        """
        app_id = app_id or (self.find_id(name) if name else plan.exists)
        if not app_id:
            raise PAWRestException("no application to update: none at the plan's path", 404)
        current = self.get(app_id)
        app_ops: List[Dict[str, Any]] = []
        wanted = {"name": name or plan.definition.get("name"), "description": plan.definition.get("description")}
        for key, value in wanted.items():
            if value != current.get(key):
                app_ops.append({"op": "add", "path": f"/{key}", "value": value})
        source_content = plan.definition.get("planContent") or {}
        target_content = current.get("planContent") or {}
        untested = []
        for key in ("logo", "logoName", "logoBgColor", "participants", "notificationSettings"):
            same = (
                _people_keys(source_content.get(key)) == _people_keys(target_content.get(key))
                if key == "participants"
                else source_content.get(key) == target_content.get(key)
            )
            if not same:
                app_ops.append({"op": "add", "path": f"/planContent/{key}", "value": source_content.get(key)})
                if key != "logo":
                    untested.append(f"change planContent/{key}")

        workflows = current.get("Workflows") or []
        if len(workflows) != 1:
            raise PAWRestException(f"expected one workflow on the target application, found {len(workflows)}", 0)
        phases = workflows[0].get("phases") or []
        phase_id = phases[0].get("id") if phases else None
        target_units = {str(u.get("name")): u for phase in phases for u in phase.get("workUnits") or []}
        source_units = [u for u in _units(plan.definition)]
        workflow_ops: List[Dict[str, Any]] = []
        report: Dict[str, List[str]] = {"aligned": [], "added": [], "kept": [], "removed": [], "in_progress": []}
        for unit in source_units:
            name = str(unit.get("name"))
            target = target_units.get(name)
            tasks = [{k: v for k, v in t.items() if k != "id"} for t in unit.get("tasks") or []]
            if target is None:
                fresh = phases_patch({"Workflows": [{"phases": [{"workUnits": [unit]}]}]}, include_tasks=True)
                value = fresh[0]["value"][0]["workUnits"][0]
                workflow_ops.append({"op": "add", "path": f"/phases/{phase_id}/workUnits/-", "value": value})
                report["added"].append(name)
                untested.append(f"add section {name!r} to an existing phase")
                continue
            base = f"/phases/{phase_id}/workUnits/{target.get('id')}"
            changed = False
            if (unit.get("description") or "") != (target.get("description") or ""):
                workflow_ops.append({"op": "replace", "path": f"{base}/description", "value": unit.get("description")})
                changed = True
            if _task_keys(tasks) != _task_keys(target.get("tasks") or []):
                workflow_ops.append({"op": "replace", "path": f"{base}/tasks", "value": tasks})
                changed = True
            if unit.get("assignees") != target.get("assignees"):
                workflow_ops.append({"op": "replace", "path": f"{base}/assignees", "value": unit.get("assignees")})
                untested.append(f"replace the assignees of section {name!r}")
                changed = True
            if changed:
                report["aligned"].append(name)
                if target.get("open") or target.get("regularTaskHistory") or target.get("dimensionalTaskState"):
                    report["in_progress"].append(name)
        source_names = {str(u.get("name")) for u in source_units}
        for name, target in target_units.items():
            if name in source_names:
                continue
            if delete_extra_sections:
                workflow_ops.append({"op": "remove", "path": f"/phases/{phase_id}/workUnits/{target.get('id')}"})
                report["removed"].append(name)
                untested.append(f"remove section {name!r}")
            else:
                report["kept"].append(name)
        return {
            "app_id": app_id,
            "workflow_id": workflows[0].get("id"),
            "application_ops": app_ops,
            "workflow_ops": workflow_ops,
            "permissions": permissions_body(plan.permissions or {"permissions": [], "inherit": True}),
            "sections": report,
            "untested": sorted(set(untested)),
            "current": current,
        }

    def plan_restore(self, backup_file: "str | Path") -> Dict[str, Any]:
        """Undo an :meth:`update`: the update that brings the application back to the state saved
        in ``backup_file`` (sections the update added are removed). Nothing is sent; give the
        result to :meth:`update`, which saves the current state first, so a restore can be undone
        too. Permissions added by the update are not taken away (the page's PATCH only adds)."""
        saved = json.loads(Path(backup_file).read_text(encoding="utf-8"))
        definition = saved["application"]
        app_id = definition.get("id")
        plan = ApplicationPlan(definition.get("name") or "", definition.get("path") or "", definition, exists=app_id)
        restore = self.plan_update(plan, app_id=app_id, delete_extra_sections=True)
        restore["permissions"] = {"inherit": False, "add_permissions": []}
        return restore

    def update(self, update: Dict[str, Any], backup_dir: "str | Path", notify: bool = False) -> Dict[str, Any]:
        """Send what :meth:`plan_update` prepared, after saving the whole target application and its
        permissions to ``backup_dir`` (written first: nothing is sent if that fails). Session login."""
        from pypaw.auth import SessionLogin

        if not isinstance(getattr(self._paw.rest, "auth", None), SessionLogin):
            raise PAWRestException("updating an application needs a session login (PAW_USER)", 0)
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
        saved = {"application": update["current"], "permissions": self.get_permissions(update["app_id"])}
        (backup_dir / f"application_{safe_name(update['app_id'])}.json").write_text(
            json.dumps(saved, indent=1, ensure_ascii=False), encoding="utf-8"
        )
        params = {"$locale": "en-US", "$notify": str(bool(notify)).lower()}
        result: Dict[str, Any] = {"backup": str(backup_dir)}
        if update["application_ops"]:
            url = f"{self._url}/Applications('{update['app_id']}')"
            self._paw.rest.PATCH(url, json=update["application_ops"], params=params)
        if update["workflow_ops"]:
            url = f"{self._url}/Applications('{update['app_id']}')/Workflows('{update['workflow_id']}')"
            result.update(self._wait(self._paw.rest.PATCH(url, json=update["workflow_ops"], params=params), 120))
        if update["permissions"]["add_permissions"]:
            url = f"{self._paw.rest.root_url}/neo/idvisualizations/c/v2/permissions/application/{update['app_id']}"
            self._paw.rest.PATCH(url, json=update["permissions"])
        return result

    # import plan -----------------------------------------------------------------------------
    def plan_import(
        self,
        directory: "str | Path",
        rename_path: Optional[Callable[[str], str]] = None,
        skip_missing_groups: bool = False,
        rename_instance: Optional[Callable[[str], str]] = None,
    ) -> ApplicationPlan:
        """What importing ``directory`` (from :meth:`export`) would need on this PAW, without writing.

        ``rename_path`` maps a source asset path to its target path (default: the same path).
        Asset ids are replaced by the ids of the assets found at those paths; users and groups
        are found by name. Whatever is not found is listed, never guessed.

        A missing group blocks the import, unless ``skip_missing_groups``: it is then left out of
        the tasks' assignees, the participants and the permissions, and listed in ``skipped_groups``.
        Either way ``affected_tasks`` names the tasks that would lose a group, and
        ``unassigned_tasks`` those that would be left with nobody assigned.

        ``rename_instance`` renames the TM1 instances a section's data scope names
        (``dataScope[*].tm1Server``; the page's placeholder ``tm1Server`` is left alone); the
        instances found are in ``plan.instances`` as ``(source, target)``.
        """
        from pypaw.package import _Locator  # local: package imports a lot

        saved = json.loads((Path(directory) / "application.json").read_text(encoding="utf-8"))
        definition = copy.deepcopy(saved["definition"])
        rename_path = rename_path or (lambda p: p)
        locate = _Locator(self._paw)
        plan = ApplicationPlan(saved.get("name") or "", saved.get("path") or "", definition)

        for unit in _units(definition):
            for scope in unit.get("dataScope") or []:
                server = scope.get("tm1Server") if isinstance(scope, dict) else None
                if server and server != "tm1Server":
                    new = rename_instance(server) if rename_instance else server
                    plan.instances.append((server, new))
                    scope["tm1Server"] = new
        plan.instances = sorted(set(plan.instances))

        by_location = {r["location"]: r for r in saved.get("references", [])}
        contents: Dict[str, str] = {}
        for location, task in _tasks(definition):
            ref = by_location.get(location)
            if not ref or not task.get("assetId"):
                continue
            if not ref.get("path"):
                plan.missing_assets.append(f"{task.get('name')} (id {ref['asset_id']}, path unknown)")
                continue
            target_path = rename_path(ref["path"])
            asset = locate.find(target_path)
            plan.references.append({"path": target_path, "source_id": ref["asset_id"], "target_id": asset and asset.id})
            if asset is None or not asset.id:
                plan.missing_assets.append(target_path)
                continue
            task["assetId"] = asset.id
            if "path" in task:  # the task's path is the asset's FOLDER [Observed]
                task["path"] = "/" + target_path.strip("/").rpartition("/")[0]
            tab = task.get("selectedTabId")
            if tab:
                if asset.id not in contents:
                    try:
                        contents[asset.id] = json.dumps(self._paw.content.get_content(asset.id))
                    except PAWRestException:
                        contents[asset.id] = ""
                if f'"{tab}"' not in contents[asset.id]:
                    del task["selectedTabId"]  # the book opens on its first tab instead
                    plan.dropped_tabs.append(f"{target_path}: tab {tab} not in the target book")

        groups = {(g.name or "").lower(): g for g in self._paw.groups.get_all()}
        by_login, by_name = {}, {}
        for u in self._paw.users.get_all():
            if u.login_id:
                by_login[u.login_id.lower()] = u
            if u.name:
                by_name.setdefault(u.name.lower(), u)
        principals = Principals.load(self._paw)
        logins = {p["location"]: p.get("login") for p in saved.get("people", [])}

        def find_user(location, entry):
            name = _entry_name(entry) or ""
            match = LOGIN_IN_NAME.search(name)
            for key in (logins.get(location), match and match.group(1), entry.get("loginId"), name):
                if key and str(key).lower() in by_login:
                    return by_login[str(key).lower()]
            return by_name.get(name.lower())

        for location, kind, entry in list(_people(definition)):
            name = _entry_name(entry)
            if kind == "groups":
                found = groups.get((name or "").lower())
                content_id = principals.id("group", name or "") if ".participants." in location else None
                if found is None or (".participants." in location and not content_id):
                    plan.missing_principals.append(f"group:{name}")
                    entry["_skip"] = True
                    if ".assignees." in location:
                        plan.affected_tasks.append(f"{_unit_name(definition, location)}: loses group {name}")
                    continue
                entry["id"] = content_id or found.id
                continue
            user = find_user(location, entry)
            content_id = user and principals.user_id_for(user.id)
            if user is None or (".participants." in location and not content_id):
                plan.skipped_users.append(logins.get(location) or name or "?")
                entry["_skip"] = True
                continue
            if ".participants." in location:
                entry.update({"id": content_id, "wa-user-id": user.id})
            else:
                entry["id"] = user.id
            _rename(entry, user)  # the account's name now, on this PAW (it may have been renamed)
        plan.unassigned_tasks = _drop_skipped(copy.deepcopy(definition))  # as if every missing group were left out
        _drop_skipped(definition, users_only=not skip_missing_groups)

        named = saved.get("permissions") or {}
        if "error" not in named:
            body, missing = to_ids(named, principals)
            plan.permissions = body
            unnamed = set(named.get("unknown", []))  # ids the source itself could not name
            for who in missing:
                if who in unnamed:
                    plan.unnamed_on_source.append(who)
                elif who.startswith("user:"):
                    plan.skipped_users.append(who.split(":", 1)[1])
                else:
                    plan.missing_principals.append(who)
        existing = locate.find(plan.path) if plan.path else None
        plan.exists = existing.id if existing is not None else None
        plan.missing_principals = sorted(set(plan.missing_principals))
        if skip_missing_groups:
            plan.skipped_groups = [m for m in plan.missing_principals if m.startswith("group:")]
            plan.missing_principals = [m for m in plan.missing_principals if not m.startswith("group:")]
        names = [g.name for g in groups.values() if g.name]
        for who in plan.missing_principals + plan.skipped_groups:
            if who.startswith("group:"):
                close = similar_names(who.split(":", 1)[1], names)
                if close:
                    plan.group_suggestions[who.split(":", 1)[1]] = close
        plan.skipped_users = sorted(set(plan.skipped_users))
        plan.unnamed_on_source = sorted(set(plan.unnamed_on_source))
        return plan


CREATE_KEYS = ("name", "description", "planContent", "customProperties", "type")
PLAN_CONTENT_KEYS = (  # what the page sends when it creates an application [Observed]
    "stencilId",
    "logo",
    "logoName",
    "participants",
    "logoBgColor",
    "attachments",
    "selectedTM1Databases",
    "notificationSettings",
)


def creation_body(definition: Dict[str, Any], name: Optional[str] = None) -> Dict[str, Any]:
    """The body of ``POST Applications`` for ``definition``, in the shape the page sends: no ids, no
    workflows (tasks are added afterwards), the application closed."""
    content = definition.get("planContent") or {}
    plan_content = {k: copy.deepcopy(content[k]) for k in PLAN_CONTENT_KEYS if k in content}
    plan_content.setdefault("attachments", [])
    plan_content.setdefault("selectedTM1Databases", [])
    properties = {
        "state": "CLOSED",
        "planType": (definition.get("customProperties") or {}).get("planType", "application"),
    }
    return {
        "name": name or definition.get("name"),
        "description": definition.get("description") or "",
        "planContent": plan_content,
        "customProperties": properties,
        "type": definition.get("type") or "application",
    }


def permissions_body(body: Dict[str, Any]) -> Dict[str, Any]:
    """``{"permissions": [{"user"|"group": id, ...}], "inherit"}`` in the shape the page PATCHes on
    an application: ``{"inherit", "add_permissions": [{"users", "teams", "permissions"}]}``."""
    entries = []
    for entry in body.get("permissions", []):
        users = [entry["user"]] if "user" in entry else []
        teams = [entry["group"]] if "group" in entry else []
        if (users or teams) and entry.get("permissions"):
            entries.append({"users": users, "teams": teams, "permissions": list(entry["permissions"])})
    return {"inherit": bool(body.get("inherit", False)), "add_permissions": entries}


def folder_mapper(mappings: Dict[str, str]) -> Callable[[str], str]:
    """``rename_path`` for :meth:`ApplicationService.plan_import` from ``{source folder: target
    folder}``: an asset under a source folder is looked for under the target one (the longest
    source folder that matches wins; case is ignored; other paths stay as they are)."""
    pairs = sorted(((k.strip("/"), v.strip("/")) for k, v in mappings.items()), key=lambda kv: -len(kv[0]))

    def rename(path: str) -> str:
        bare = path.strip("/")
        for source, target in pairs:
            if bare.lower() == source.lower() or bare.lower().startswith(source.lower() + "/"):
                return "/" + target + bare[len(source) :]
        return path

    return rename


def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name or "application")
