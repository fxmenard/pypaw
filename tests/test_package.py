import json

import pytest

from pypaw.exceptions import PAWRestException
from pypaw.objects import Asset
from pypaw.objects.user import Group, User
from pypaw.package import apply_import, export_package, load_manifest, plan_import
from pypaw.permissions import Principals
from pypaw.remap import InstanceNaming


class FakeContent:
    """In-memory Workspace content addressed by path, enough for packages."""

    def __init__(self, items):
        # path -> {"type", "content", "custom_properties"}
        self.items = {p.strip("/"): v for p, v in items.items()}
        self.calls = []

    def _asset(self, path):
        item = self.items[path]
        raw = {"id": "id:" + path, "name": path.rsplit("/", 1)[-1], "type": item["type"], "path": "/" + path}
        if item.get("custom_properties"):
            raw["custom_properties"] = item["custom_properties"]
        return Asset.from_dict(raw)

    def get_children(self, folder):
        folder = folder.strip("/")
        return [self._asset(p) for p in self.items if p.rpartition("/")[0] == folder]

    def get_children_by_id(self, folder_id):
        return self.get_children(folder_id.removeprefix("id:"))

    def get_by_path(self, path, include_content=False):
        path = path.strip("/")
        if path not in self.items:
            raise PAWRestException("not found", 404)
        return self._asset(path)

    def get_content(self, asset_id):
        path = asset_id.removeprefix("id:")
        if self.items[path].get("locked"):
            raise PAWRestException("forbidden", 403)
        return {"@odata.context": "x", **self.items[path]["content"]}

    def create_folder(self, name, parent, parent_id=None):
        self.calls.append(("create-folder", f"{parent}/{name}"))
        self.items[f"{parent}/{name}"] = {"type": "folder"}
        return self._asset(f"{parent}/{name}")

    def create(self, name, asset_type, parent, content=None, parent_id=None, **extra):
        assert parent_id in (None, "id:" + parent)
        self.calls.append(("create", f"{parent}/{name}", content, extra))
        self.items[f"{parent}/{name}"] = {"type": asset_type, "content": content, **extra}
        return self._asset(f"{parent}/{name}")

    def get_permissions(self, asset_id, effective=False):
        item = self.items[asset_id.removeprefix("id:")]
        return item.get("effective" if effective else "permissions", {"permissions": [], "inherit": True})

    def set_permissions(self, asset_id, permissions):
        self.calls.append(("permissions", asset_id.removeprefix("id:"), permissions))

    def get(self, asset_id):
        return self._asset(asset_id.removeprefix("id:"))

    def delete(self, asset_id):
        self.calls.append(("delete", asset_id.removeprefix("id:")))
        del self.items[asset_id.removeprefix("id:")]

    def update(self, asset_id, asset_type, content=None, **extra):
        self.calls.append(("update", asset_id, content, extra))


class FakePAW:
    def __init__(self, items, users=(), groups=()):
        self.content = FakeContent(items)
        # user admin ids differ from the ids permissions use; wa-user-id links them
        self.users = FakeList(User(id="wa-" + i, login_id=n) for i, n in users)
        self.groups = FakeList(Group(id="wa-" + i, name=n) for i, n in groups)
        self.content.get_principals = lambda: {
            "users": [{"id": i, "name": f"Display {n}", "wa-user-id": "wa-" + i} for i, n in users],
            "groups": [{"id": i, "name": n} for i, n in groups],
        }


class FakeList:
    def __init__(self, items):
        self.items = list(items)

    def get_all(self):
        return self.items


SOURCE = {
    "shared/Sales": {"type": "folder"},
    "shared/Sales/Plan": {"type": "dashboard", "content": {"w": {"server": "SALESDEV", "cube": "SALESDEV"}}},
    "shared/Sales/Views": {"type": "folder"},
    "shared/Sales/Views/By region": {
        "type": "tm1view",
        "content": {"v": 1},
        "custom_properties": {"tm1viewServer": "SALESDEV", "path": "/shared/Sales/Views"},
    },
    "shared/Sales/Secret": {"type": "dashboard", "content": {}, "locked": True},
}
NAMING = InstanceNaming({"DEV": "DEV", "QAL": "QAL", "PROD": ""})


def test_export_writes_manifest_and_one_file_per_asset(tmp_path):
    result = export_package(FakePAW(SOURCE), "shared/Sales", tmp_path)
    manifest = load_manifest(tmp_path)
    assert manifest["folders"] == ["Views"]
    assert sorted(a["path"] for a in manifest["assets"]) == ["Plan", "Views/By region"]
    assert manifest["errors"] == [{"path": "Secret", "type": "dashboard", "http_status": 403}]
    record = json.loads((tmp_path / result.assets[0]["file"]).read_text(encoding="utf-8"))
    assert "@odata.context" not in record["content"]


def test_plan_then_apply_remaps_and_creates(tmp_path):
    export_package(FakePAW(SOURCE), "shared/Sales", tmp_path)
    target = FakePAW({"shared": {"type": "folder"}})
    rename = lambda n: NAMING.rename(n, "QAL")  # noqa: E731
    actions = plan_import(target, tmp_path, "shared/Sales QAL", rename)
    assert [(a.kind, a.path) for a in actions] == [
        ("create-folder", "shared/Sales QAL"),
        ("create-folder", "shared/Sales QAL/Views"),
        ("create", "shared/Sales QAL/Plan"),
        ("create", "shared/Sales QAL/Views/By region"),
    ]
    assert [(c.old, c.new) for c in actions[2].changes] == [("SALESDEV", "SALESQAL")]
    assert target.content.calls == []  # planning writes nothing

    assert apply_import(target, tmp_path, actions, rename) == []
    created = {c[1]: c for c in target.content.calls if c[0] == "create"}
    plan = created["shared/Sales QAL/Plan"][2]
    assert plan["w"] == {"server": "SALESQAL", "cube": "SALESDEV"}  # cube untouched
    view_props = created["shared/Sales QAL/Views/By region"][3]["custom_properties"]
    assert view_props == {"tm1viewServer": "SALESQAL"}  # remapped, source path dropped


def test_existing_assets_are_replaced_by_default_and_updates_need_a_backup(tmp_path):
    export_package(FakePAW(SOURCE), "shared/Sales", tmp_path)
    target = FakePAW(SOURCE)
    actions = plan_import(target, tmp_path, "shared/Sales", overwrite=False)
    assert {a.kind for a in actions} == {"skip"}
    actions = plan_import(target, tmp_path, "shared/Sales")
    assert {a.kind for a in actions} == {"update"}
    with pytest.raises(ValueError):
        apply_import(target, tmp_path, actions)
    apply_import(target, tmp_path, actions, backup_dir=tmp_path / "backup")
    assert (tmp_path / "backup" / actions[0].file).exists()


def test_resolve_folder_id_walks_down_by_name():
    from pypaw.package import resolve_folder_id

    paw = FakePAW(SOURCE)
    assert resolve_folder_id(paw, "shared") is None
    assert resolve_folder_id(paw, "shared/sales/views") == "id:shared/Sales/Views"
    with pytest.raises(PAWRestException):
        resolve_folder_id(paw, "shared/Nope")


def test_import_works_without_path_lookups_as_under_oauth(tmp_path):
    export_package(FakePAW(SOURCE), "shared/Sales", tmp_path)
    target = FakePAW({"shared": {"type": "folder"}, "shared/Test": {"type": "folder"}})

    def refused(path, include_content=False):
        raise PAWRestException("login required", 401)

    target.content.get_by_path = refused
    actions = plan_import(target, tmp_path, "shared/Test/Sales copy")
    assert [a.kind for a in actions] == ["create-folder", "create-folder", "create", "create"]
    assert apply_import(target, tmp_path, actions) == []
    assert "shared/Test/Sales copy/Views/By region" in target.content.items


def test_permissions_travel_by_name(tmp_path):
    source_items = {
        **SOURCE,
        "shared/Sales": {
            "type": "folder",
            "effective": {
                "permissions": [{"group": "g1", "permissions": ["list", "open"]}, {"user": "u9", "permissions": []}]
            },
        },
        "shared/Sales/Plan": {
            **SOURCE["shared/Sales/Plan"],
            "permissions": {"permissions": [{"user": "u1", "permissions": ["list", "open", "write"]}], "inherit": True},
        },
    }
    source = FakePAW(source_items, users=[("u1", "jdoe")], groups=[("g1", "Finance"), ("g2", "Audit")])
    export_package(source, "shared/Sales", tmp_path, permissions=True)
    saved = load_manifest(tmp_path)["permissions"]
    assert saved[""] == {
        "inherit": False,
        "entries": [{"group": "Finance", "by": "name", "permissions": ["list", "open"]}],
        "unknown": [],
    }
    assert saved["Plan"]["entries"] == [{"user": "jdoe", "by": "name", "permissions": ["list", "open", "write"]}]
    assert "Views" not in saved  # nothing explicit there

    target = FakePAW({"shared": {"type": "folder"}}, users=[("U-1", "JDOE")], groups=[])
    principals = Principals.load(target)
    actions = plan_import(target, tmp_path, "shared/Sales DEV", principals=principals)
    perms = [a for a in actions if a.kind == "permissions"]
    assert [a.path for a in perms] == ["shared/Sales DEV", "shared/Sales DEV/Plan"]
    assert perms[0].missing == ["group:Finance"] and perms[0].permissions == {"permissions": [], "inherit": True}
    assert "inheritance kept" in perms[0].note  # nobody found: not cut, or only admins would see it
    assert apply_import(target, tmp_path, actions) == []
    sent = [c for c in target.content.calls if c[0] == "permissions"]
    assert sent[1] == (
        "permissions",
        "shared/Sales DEV/Plan",
        {"permissions": [{"user": "U-1", "permissions": ["list", "open", "write"]}], "inherit": True},
    )


def _package_with_rights(tmp_path):
    items = {
        **SOURCE,
        "shared/Sales/Plan": {
            **SOURCE["shared/Sales/Plan"],
            "permissions": {
                "permissions": [
                    {"group": "g1", "permissions": ["list", "open", "write"]},
                    {"user": "u1", "permissions": ["list", "open"]},
                ],
                "inherit": True,
            },
        },
    }
    source = FakePAW(items, users=[("u1", "jdoe")], groups=[("g1", "Finance")])
    export_package(source, "shared/Sales", tmp_path, permissions=True)


def _target(**extra):
    items = {
        "shared": {"type": "folder"},
        "shared/Sales": {"type": "folder"},
        "shared/Sales/Plan": {
            "type": "dashboard",
            "content": {},
            "permissions": {"permissions": [{"group": "T-2", "permissions": ["list"]}], "inherit": True},
            "effective": {"permissions": [{"group": "EVERYONE", "permissions": ["list", "open"]}], "inherit": True},
        },
    }
    items.update(extra.pop("items", {}))
    users = extra.pop("users", [("T-U1", "jdoe")])
    return FakePAW(items, users=users, groups=[("T-1", "Finance"), ("T-2", "Audit")])


def _plan_rights(target, tmp_path, **options):
    actions = plan_import(target, tmp_path, "shared/Sales", principals=Principals.load(target), **options)
    return [a for a in actions if a.type == "permissions" and a.path.endswith("Plan")]


def test_existing_assets_keep_their_rights_in_mode_new(tmp_path):
    _package_with_rights(tmp_path)
    [action] = _plan_rights(_target(), tmp_path, permission_mode="new")
    assert action.kind == "skip" and "kept" in action.note


def test_align_by_default_copies_the_source_and_names_the_changes(tmp_path):
    _package_with_rights(tmp_path)
    [action] = _plan_rights(_target(), tmp_path)
    assert action.kind == "permissions"
    assert action.permissions == {
        "permissions": [
            {"group": "T-1", "permissions": ["list", "open", "write"]},
            {"user": "T-U1", "permissions": ["list", "open"]},
        ],
        "inherit": True,
    }
    assert "adds group:Finance, user:jdoe" in action.note and "removes group:Audit" in action.note


def test_align_removes_nothing_where_a_principal_is_missing(tmp_path):
    _package_with_rights(tmp_path)
    [action] = _plan_rights(_target(users=[]), tmp_path)
    kept = {e.get("group") for e in action.permissions["permissions"]}
    assert "T-2" in kept and "T-1" in kept  # Audit kept, Finance added
    assert action.missing == ["user:jdoe"] and "merge on an existing asset" in action.note


def test_assets_left_in_a_changed_folder_are_reported_as_kept(tmp_path):
    items = {
        **SOURCE,
        "shared/Sales": {
            "type": "folder",
            "effective": {"permissions": [{"group": "g1", "permissions": ["list", "open"]}], "inherit": True},
        },
    }
    export_package(FakePAW(items, groups=[("g1", "Finance")]), "shared/Sales", tmp_path, permissions=True)
    old = {"type": "dashboard", "content": {}, "permissions": {"permissions": [], "inherit": True}}
    target = _target(items={"shared/Sales/Old": old})
    actions = plan_import(target, tmp_path, "shared/Sales", principals=Principals.load(target))
    [folder] = [a for a in actions if a.path == "shared/Sales" and a.type == "permissions"]
    assert folder.kind == "permissions" and "adds group:Finance" in folder.note
    [kept] = [a for a in actions if a.kind == "keep"]
    assert kept.path == "shared/Sales/Old" and "inherits from this folder" in kept.note


def test_assets_only_in_the_target_are_kept_and_reported(tmp_path):
    _package_with_rights(tmp_path)
    old = {"type": "dashboard", "content": {}, "permissions": {"permissions": [], "inherit": True}}
    target = _target(items={"shared/Sales/Old": old})
    actions = plan_import(target, tmp_path, "shared/Sales", principals=Principals.load(target))
    kept = [a for a in actions if a.kind == "keep"]
    assert all(a.path != "shared/Sales/Plan" for a in kept)
    # the package grants nobody on the folder itself: never closed
    [folder] = [a for a in actions if a.path == "shared/Sales" and a.type == "permissions"]
    assert folder.kind == "skip" and "grants nobody" in folder.note
    assert not any(a.kind in ("update", "create") and a.path.endswith("Old") for a in actions)


def test_merge_adds_without_removing_and_backs_up_then_restores(tmp_path):
    from pypaw.package import restore_permissions

    _package_with_rights(tmp_path)
    target = _target()
    [action] = _plan_rights(target, tmp_path, permission_mode="merge", users=False)
    assert action.kind == "permissions"
    # the target inherits: inherited rights are copied, then inheritance is cut
    assert action.permissions == {
        "permissions": [
            {"group": "EVERYONE", "permissions": ["list", "open"]},
            {"group": "T-2", "permissions": ["list"]},
            {"group": "T-1", "permissions": ["list", "open", "write"]},
        ],
        "inherit": False,
    }
    assert apply_import(target, tmp_path, [action], backup_dir=tmp_path / "bk") == []
    assert restore_permissions(target, tmp_path / "bk") == []
    restored = target.content.calls[-1]
    assert restored == (
        "permissions",
        "shared/Sales/Plan",
        {"permissions": [{"group": "T-2", "permissions": ["list"]}], "inherit": True},
    )


def test_replace_copies_exactly(tmp_path):
    _package_with_rights(tmp_path)
    [action] = _plan_rights(_target(), tmp_path, permission_mode="replace")
    assert action.permissions["permissions"] == [
        {"group": "T-1", "permissions": ["list", "open", "write"]},
        {"user": "T-U1", "permissions": ["list", "open"]},
    ]


def test_partly_missing_principals_keep_the_source_inheritance_cut(tmp_path):
    items = {
        **SOURCE,
        "shared/Sales": {
            "type": "folder",
            "effective": {
                "permissions": [
                    {"group": "g1", "permissions": ["list", "open"]},
                    {"group": "g2", "permissions": ["list"]},
                ]
            },
        },
    }
    source = FakePAW(items, groups=[("g1", "Finance"), ("g2", "Audit")])
    export_package(source, "shared/Sales", tmp_path, permissions=True)
    target = FakePAW({"shared": {"type": "folder"}}, groups=[("T-1", "Finance")])
    actions = plan_import(target, tmp_path, "shared/Sales DEV", principals=Principals.load(target))
    root = next(a for a in actions if a.kind == "permissions" and a.path == "shared/Sales DEV")
    assert root.permissions == {"permissions": [{"group": "T-1", "permissions": ["list", "open"]}], "inherit": False}
    assert root.missing == ["group:Audit"] and "1 missing" in root.note


READABLE = {k: v for k, v in SOURCE.items() if not v.get("locked")}


def test_delete_missing_backs_up_deletes_last_and_restores(tmp_path):
    from pypaw.package import restore_deleted

    export_package(FakePAW(READABLE), "shared/Sales", tmp_path / "pkg")
    items = {
        **READABLE,
        "shared/Sales/Old": {"type": "dashboard", "content": {"x": 1}},
        "shared/Sales/Gone": {"type": "folder"},
        "shared/Sales/Gone/Inside": {"type": "dashboard", "content": {"y": 2}},
    }
    target = FakePAW(items)
    kept = plan_import(target, tmp_path / "pkg", "shared/Sales")
    assert not any(a.kind == "delete" for a in kept)  # off by default
    actions = plan_import(target, tmp_path / "pkg", "shared/Sales", delete_missing=True)
    deletes = [a.path for a in actions if a.kind == "delete"]
    assert deletes.index("shared/Sales/Gone/Inside") < deletes.index("shared/Sales/Gone")
    assert set(deletes) == {"shared/Sales/Old", "shared/Sales/Gone", "shared/Sales/Gone/Inside"}
    with pytest.raises(ValueError):
        apply_import(target, tmp_path / "pkg", actions)  # no backup, no deletion
    assert apply_import(target, tmp_path / "pkg", actions, backup_dir=tmp_path / "bk") == []
    assert [c[0] for c in target.content.calls][-3:] == ["delete"] * 3
    assert "shared/Sales/Old" not in target.content.items
    preview = restore_deleted(target, tmp_path / "bk", dry_run=True)
    assert {e["status"] for e in preview} == {"would recreate"} and "shared/Sales/Old" not in target.content.items
    report = restore_deleted(target, tmp_path / "bk")
    assert [e["path"] for e in report][0] == "shared/Sales/Gone"  # parents first
    assert {e["status"] for e in report} == {"recreated"}
    assert {e["status"] for e in restore_deleted(target, tmp_path / "bk")} == {"exists"}  # twice is harmless
    assert target.content.items["shared/Sales/Gone/Inside"]["content"] == {"y": 2}


def test_delete_missing_is_refused_when_the_export_had_unreadable_assets(tmp_path):
    items = {**READABLE, "shared/Sales/Plan": {**SOURCE["shared/Sales/Plan"], "locked": True}}
    export_package(FakePAW(items), "shared/Sales", tmp_path)
    with pytest.raises(ValueError, match="could not read"):
        plan_import(FakePAW(READABLE), tmp_path, "shared/Sales", delete_missing=True)


def test_nothing_is_deleted_when_another_change_failed(tmp_path):
    export_package(FakePAW(READABLE), "shared/Sales", tmp_path / "pkg")
    target = FakePAW({**READABLE, "shared/Sales/Old": {"type": "dashboard", "content": {}}})
    actions = plan_import(target, tmp_path / "pkg", "shared/Sales", delete_missing=True)

    def broken(*args, **kwargs):
        raise PAWRestException("boom", 500)

    target.content.update = broken
    failed = apply_import(target, tmp_path / "pkg", actions, backup_dir=tmp_path / "bk")
    assert any(a.kind == "delete" and "other changes failed" in a.note for a in failed)
    assert "shared/Sales/Old" in target.content.items


def test_verify_permissions_reports_writes_that_did_not_hold(tmp_path):
    from pypaw.package import verify_permissions

    _package_with_rights(tmp_path)
    target = _target()
    actions = [a for a in plan_import(target, tmp_path, "shared/Sales", principals=Principals.load(target))]
    assert apply_import(target, tmp_path, actions, backup_dir=tmp_path / "bk") == []
    # the fake records writes without storing them, like a PAW that ignored them
    wrong = verify_permissions(target, actions)
    assert [a.path for a in wrong] == ["shared/Sales/Plan"] and "not held" in wrong[0].note


class SessionLogin:  # stands for pypaw's session login in the checks that need one
    pass


def _with_session(paw):
    import types

    paw.rest = types.SimpleNamespace(auth=SessionLogin())
    return paw


def test_package_service_plans_applies_and_verifies(tmp_path):
    from pypaw.packages import PackageService

    _package_with_rights(tmp_path)
    target = _with_session(_target(items={"shared/Sales/Old": {"type": "dashboard", "content": {}}}))
    packages = PackageService(target)
    plan = packages.plan(tmp_path, "shared/Sales", permissions=True)
    assert plan.counts()["update"] == 1 and plan.permission_changes
    assert target.content.calls == []  # planning writes nothing
    result = packages.apply(plan, tmp_path / "bk")
    assert result.written == len(plan.changes) and not result.failed
    # the fake does not store permissions: the final read-back must say so
    assert [a.path for a in result.not_held] == ["shared/Sales/Plan"] and not result.ok


def test_package_service_refuses_too_many_deletions_before_writing(tmp_path):
    from pypaw.exceptions import PAWException
    from pypaw.packages import PackageService

    export_package(FakePAW(READABLE), "shared/Sales", tmp_path / "pkg")
    extra = {f"shared/Sales/Old{i}": {"type": "dashboard", "content": {}} for i in range(3)}
    target = _with_session(FakePAW({**READABLE, **extra}))
    plan = PackageService(target).plan(tmp_path / "pkg", delete_missing=True)
    assert len(plan.deletes) == 3
    with pytest.raises(PAWException, match="max_deletes"):
        PackageService(target).apply(plan, tmp_path / "bk", max_deletes=2)
    assert target.content.calls == []
