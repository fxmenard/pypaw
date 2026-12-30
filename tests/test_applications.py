import copy
import json
import types

from pypaw.applications import ApplicationService
from pypaw.exceptions import PAWRestException
from pypaw.objects.asset import Asset
from pypaw.objects.user import Group, User

APP = "aaaaaaaa-0000-4000-8000-000000000001"
BOOK_SRC = "bbbbbbbb-0000-4000-8000-000000000001"
VIEW_SRC = "bbbbbbbb-0000-4000-8000-000000000002"


def definition():
    return {
        "name": "Planning",
        "id": APP,
        "path": "/shared/Planning",
        "planContent": {
            "logo": "iVBOR...",
            "participants": {
                "users": [
                    {"id": "u" * 24, "name": "Ann Smyth (ANN1)", "wa-user-id": "SRCANN", "loginId": "Ann Smyth (ANN1)"},
                    {"id": "w" * 24, "name": "Gone (GONE1)", "wa-user-id": "SRCGONE", "loginId": "Gone (GONE1)"},
                ]
            },
        },
        "Workflows": [
            {
                "phases": [
                    {
                        "workUnits": [
                            {
                                "assignees": {
                                    "users": [],
                                    "groups": [{"id": "SRCGROUP0001", "displayName": "Planners"}],
                                },
                                "tasks": [
                                    {"id": "t1", "name": "Home", "type": "BOOK", "assetId": BOOK_SRC},
                                    {"id": "t2", "name": "Gone", "type": "VIEW", "assetId": VIEW_SRC, "path": "/x"},
                                ],
                            }
                        ]
                    }
                ]
            }
        ],
    }


class Rest:
    root_url = "https://paw.example.com"

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def GET(self, url, params=None):
        self.calls.append(url)
        for key, value in self.answers.items():
            if key in url:
                return types.SimpleNamespace(json=lambda value=value: value)
        raise PAWRestException("not found", 404)


class Content:
    def __init__(self, assets, children):
        self.assets, self.childmap = assets, children

    def get(self, asset_id):
        if asset_id not in self.assets:
            raise PAWRestException("not found", 404)
        return self.assets[asset_id]

    def get_children(self, path, asset_type=None, recursive=False):
        return self.childmap.get(path.strip("/"), [])

    def get_children_by_id(self, folder_id):
        return self.childmap.get(folder_id, [])

    def get_principals(self):
        return {"users": [{"id": "v" * 24, "name": "Ann", "wa-user-id": "TGTANN"}], "groups": []}


def paw(assets, children, answers, users, groups):
    return types.SimpleNamespace(
        rest=Rest(answers),
        content=Content(assets, children),
        users=types.SimpleNamespace(get_all=lambda: users),
        groups=types.SimpleNamespace(get_all=lambda: groups),
    )


def test_export_then_plan_maps_ids_by_path_and_reports_what_is_missing(tmp_path):
    source = paw(
        {BOOK_SRC: Asset(id=BOOK_SRC, name="Home", type="dashboard", path="/shared/Sales/Home")},
        {},
        {"Applications(": definition(), "/permissions/application/": {"inherit": True, "permissions": []}},
        [User(id="SRCANN", login_id="ANN1")],
        [Group(id="SRCGROUP0001", name="Planners")],
    )
    saved = ApplicationService(source).export(APP, tmp_path)
    assert [r["path"] for r in saved["references"]] == ["/shared/Sales/Home", "/x/Gone"]  # task path = folder
    assert json.loads((tmp_path / "application.json").read_text("utf-8"))["name"] == "Planning"

    target_book = Asset(id="cccccccc-0000-4000-8000-000000000001", name="Home", type="dashboard")
    sales = Asset(id="f" * 24, name="Sales", type="folder")
    target = paw(
        {},
        {"shared": [sales], "f" * 24: [target_book]},
        {},
        [User(id="TGTANN", login_id="ANN1", name="Ann Smith")],
        [],  # "Planners" does not exist on the target
    )
    target.rest.answers = {}
    plan = ApplicationService(target).plan_import(tmp_path)
    task = plan.definition["Workflows"][0]["phases"][0]["workUnits"][0]["tasks"][0]
    assert task["assetId"] == target_book.id
    assert plan.missing_assets == ["/x/Gone"]
    assert plan.missing_principals == ["group:Planners"]
    participants = plan.definition["planContent"]["participants"]["users"]
    assert [p["id"] for p in participants] == ["v" * 24]  # found by login; the missing user is left out
    assert plan.skipped_users == ["Gone (GONE1)"]
    assert participants[0]["name"] == participants[0]["loginId"] == "Ann Smith (ANN1)"  # the target's name
    assert not plan.ok
    assert "Applications(" not in "".join(target.rest.calls)  # planning reads nothing from the plan service


def test_similar_names_repairs_accents_and_encoding_but_only_suggests():
    from pypaw.applications import similar_names

    names = ["Finance - Societe", "Finance - Admin", "FINANCE - SOCIÃ©TÃ©"]
    assert similar_names("Finance - Société", names)[:2] == ["Finance - Societe", "FINANCE - SOCIÃ©TÃ©"]
    assert similar_names("Sales", names) == []


def test_missing_group_blocks_unless_skipped_and_unassigned_tasks_are_named(tmp_path):
    source = paw(
        {BOOK_SRC: Asset(id=BOOK_SRC, name="Home", type="dashboard", path="/shared/Sales/Home")},
        {},
        {"Applications(": definition(), "/permissions/application/": {"inherit": True, "permissions": []}},
        [],
        [Group(id="SRCGROUP0001", name="Planners")],
    )
    ApplicationService(source).export(APP, tmp_path)
    target = paw({}, {}, {}, [], [])
    blocked = ApplicationService(target).plan_import(tmp_path)
    assert blocked.missing_principals == ["group:Planners"] and blocked.unassigned_tasks
    assert blocked.affected_tasks == ["work unit 1: loses group Planners"]
    skipped = ApplicationService(target).plan_import(tmp_path, skip_missing_groups=True)
    assert skipped.skipped_groups == ["group:Planners"] and "group:Planners" not in skipped.missing_principals
    unit = skipped.definition["Workflows"][0]["phases"][0]["workUnits"][0]
    assert unit["assignees"]["groups"] == [] and skipped.unassigned_tasks == ["work unit 1"]


def test_create_is_a_dry_run_by_default_and_sends_the_page_shapes(tmp_path, monkeypatch):
    import pypaw.auth
    from pypaw.applications import ApplicationPlan

    plan = ApplicationPlan(
        "Planning",
        "/shared/Planning",
        definition(),
        permissions={"inherit": False, "permissions": [{"user": "v" * 24, "permissions": ["list", "open"]}]},
    )
    target = paw({}, {"shared": []}, {}, [], [])
    sent = []
    target.rest.POST = lambda url, json=None: (
        sent.append(("POST", url, json)) or types.SimpleNamespace(json=lambda: {"id": "new-id"})
    )
    target.rest.PATCH = lambda url, json=None: sent.append(("PATCH", url, json))
    apps = ApplicationService(target)
    preview = apps.create(plan, name="Planning copy")
    assert sent == [] and "Workflows" not in preview["post"] and preview["post"]["name"] == "Planning copy"
    assert preview["post"]["customProperties"] == {"state": "CLOSED", "planType": "application"}
    assert preview["permissions"] == {
        "inherit": False,
        "add_permissions": [{"users": ["v" * 24], "teams": [], "permissions": ["list", "open"]}],
    }
    with __import__("pytest").raises(PAWRestException, match="session login"):
        apps.create(plan, name="Planning copy", dry_run=False, me={"id": "m" * 24})
    target.rest.auth = pypaw.auth.SessionLogin.__new__(pypaw.auth.SessionLogin)
    me = {"name": "Me (ME1)", "wa-user-id": "ME1", "id": "m" * 24}
    result = apps.create(plan, name="Planning copy", dry_run=False, me=me)
    assert result["id"] == "new-id" and result["added_me"]
    assert me in sent[0][2]["planContent"]["participants"]["users"]  # PAW demands the logged-in user
    apps.set_permissions("new-id", result["permissions"])
    assert [s[0] for s in sent] == ["POST", "PATCH"] and sent[1][1].endswith("/permissions/application/new-id")


def test_phases_patch_drops_ids_and_tasks_and_plan_renames_data_scope_instances(tmp_path):
    from pypaw.applications import phases_patch

    d = definition()
    unit = d["Workflows"][0]["phases"][0]["workUnits"][0]
    unit.update({"id": "u1", "events": [1], "name": "Section", "dataScope": [{"tm1Server": "SALESDEV"}]})
    patch = phases_patch(d)
    value = patch[0]["value"][0]["workUnits"][0]
    assert patch[0]["op"] == "add" and patch[0]["path"] == "/phases"
    assert value["id"] == "" and value["tasks"] == [] and "events" not in value and value["name"] == "Section"
    assert phases_patch(d, include_tasks=True)[0]["value"][0]["workUnits"][0]["tasks"][0] == {
        "name": "Home",
        "type": "BOOK",
        "assetId": BOOK_SRC,
    }

    source = paw({}, {}, {"Applications(": d, "/permissions/application/": {}}, [], [])
    ApplicationService(source).export(APP, tmp_path)
    plan = ApplicationService(paw({}, {}, {}, [], [])).plan_import(
        tmp_path, rename_instance=lambda name: name.replace("DEV", "QAL")
    )
    assert plan.instances == [("SALESDEV", "SALESQAL")]
    assert plan.definition["Workflows"][0]["phases"][0]["workUnits"][0]["dataScope"][0]["tm1Server"] == "SALESQAL"


def test_full_import_dry_run_and_task_paths_and_tabs(tmp_path):
    d = definition()
    unit = d["Workflows"][0]["phases"][0]["workUnits"][0]
    unit["name"] = "Section"
    unit["tasks"][0].update({"path": "/shared/Sales", "selectedTabId": "tab9"})
    source = paw(
        {BOOK_SRC: Asset(id=BOOK_SRC, name="Home", type="dashboard", path="/shared/Sales/Home")},
        {},
        {"Applications(": d, "/permissions/application/": {}},
        [],
        [Group(id="SRCGROUP0001", name="Planners")],
    )
    ApplicationService(source).export(APP, tmp_path)
    book = Asset(id="cccccccc-0000-4000-8000-000000000001", name="Home", type="dashboard")
    target = paw({}, {"shared": [Asset(id="f" * 24, name="Sales", type="folder")], "f" * 24: [book]}, {}, [], [])
    target.content.get_content = lambda asset_id: {"tabs": [{"id": "tab1"}]}  # tab9 is not there
    plan = ApplicationService(target).plan_import(tmp_path, skip_missing_groups=True)
    task = plan.definition["Workflows"][0]["phases"][0]["workUnits"][0]["tasks"][0]
    assert task["path"] == "/shared/Sales" and "selectedTabId" not in task  # folder; unknown tab dropped
    assert plan.dropped_tabs == ["/shared/Sales/Home: tab tab9 not in the target book"]
    steps = ApplicationService(target).import_application(plan, name="Copy")
    assert steps["create"]["id"] is None and steps["sections"]["patch"][0]["op"] == "add"
    replace = steps["tasks"]["patch"][0]
    assert replace["op"] == "replace" and replace["path"] == "/phases/<phase 1>/workUnits/<section 1>/tasks"
    assert all("id" not in t for t in replace["value"])


def test_plan_update_aligns_by_section_name_keeps_extras_and_warns(tmp_path):
    from pypaw.applications import ApplicationPlan

    source = definition()
    source["Workflows"][0]["phases"][0]["workUnits"][0].update({"name": "Section", "description": "new"})
    current = definition()
    current["name"] = "Old name"
    current["Workflows"][0]["id"] = "wf"
    current["Workflows"][0]["phases"][0]["id"] = "ph"
    units = current["Workflows"][0]["phases"][0]["workUnits"]
    units[0].update({"id": "u1", "name": "Section", "description": "old", "open": True, "tasks": []})
    units.append({"id": "u2", "name": "Target only", "tasks": []})
    target = paw({}, {}, {"Applications(": current}, [], [])
    plan = ApplicationPlan("Planning", "/shared/Planning", source, exists="app1")
    apps = ApplicationService(target)
    upd = apps.plan_update(plan)
    assert {"op": "add", "path": "/name", "value": "Planning"} in upd["application_ops"]
    paths = [op["path"] for op in upd["workflow_ops"]]
    assert "/phases/ph/workUnits/u1/tasks" in paths and "/phases/ph/workUnits/u1/description" in paths
    assert upd["sections"]["kept"] == ["Target only"] and upd["sections"]["in_progress"] == ["Section"]
    assert not any(op["op"] == "remove" for op in upd["workflow_ops"])
    removing = apps.plan_update(plan, delete_extra_sections=True)
    assert {"op": "remove", "path": "/phases/ph/workUnits/u2"} in removing["workflow_ops"]
    assert any("remove section" in u for u in removing["untested"])


def test_import_stops_with_the_steps_done_when_a_later_step_fails(tmp_path, monkeypatch):
    import pypaw.auth
    from pypaw.applications import ApplicationImportError, ApplicationPlan

    plan = ApplicationPlan("Planning", "/shared/Planning", definition())
    target = paw({}, {"shared": []}, {}, [], [])
    target.rest.auth = pypaw.auth.SessionLogin.__new__(pypaw.auth.SessionLogin)
    target.rest.POST = lambda url, json=None: types.SimpleNamespace(json=lambda: {"id": "new-id"})
    apps = ApplicationService(target)
    monkeypatch.setattr(apps, "_me", lambda: {"name": "Me", "wa-user-id": "ME1", "id": "m" * 24})
    with __import__("pytest").raises(ApplicationImportError) as failure:
        apps.import_application(plan, name="Copy", dry_run=False)  # reading the new app fails: 404
    assert failure.value.steps["done"] == ["application"] and failure.value.steps["create"]["id"] == "new-id"


def test_job_not_found_is_not_success_and_resume_skips_sections(monkeypatch):
    import pypaw.auth
    from pypaw.applications import ApplicationPlan

    clock = iter(range(0, 10**6, 50))  # each reading of the clock moves 50 s on: deadlines pass at once
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr("time.monotonic", lambda: next(clock))
    d = definition()
    d["Workflows"][0]["phases"][0]["workUnits"][0]["name"] = "Section"
    plan = ApplicationPlan("Planning", "/shared/Planning", d)
    app = {"Workflows": [{"id": "wf", "phases": []}]}
    target = paw({}, {"shared": []}, {"Applications(": app}, [], [])
    target.rest.auth = pypaw.auth.SessionLogin.__new__(pypaw.auth.SessionLogin)
    patches = []
    target.rest.PATCH = lambda url, json=None, params=None: (
        patches.append(json) or types.SimpleNamespace(json=lambda: {"id": "job1"}, headers={})
    )
    apps = ApplicationService(target)
    # the job is "not found" and the sections never show up: an error, not a success
    with __import__("pytest").raises(PAWRestException, match="not confirmed"):
        apps.add_sections("app1", d, dry_run=False, timeout=0)
    assert len(patches) == 1
    # they do show up: resuming skips them and only writes the tasks
    app["Workflows"][0]["phases"] = [{"id": "ph", "workUnits": [{"id": "u1", "name": "Section", "tasks": []}]}]
    patches.clear()
    monkeypatch.setattr(apps, "_me", lambda: {"name": "Me", "wa-user-id": "ME1", "id": "m" * 24})
    with __import__("pytest").raises(PAWRestException, match="tasks not confirmed"):
        apps.import_application(plan, dry_run=False, resume_id="app1")
    assert len(patches) == 1 and patches[0][0]["op"] == "replace"  # tasks only, sections not sent again


def test_folder_mapper_moves_only_paths_under_the_source_folder():
    from pypaw.applications import folder_mapper

    rename = folder_mapper({"shared/Sales": "shared/Test/Sales", "/shared/Sales/Old/": "shared/Archive"})
    assert rename("/shared/Sales/Home") == "/shared/Test/Sales/Home"
    assert rename("/shared/sales/Old/Report") == "/shared/Archive/Report"  # longest match, any case
    assert rename("/shared/Salesforce/X") == "/shared/Salesforce/X"  # a prefix of a name is not a folder


def test_update_keeps_the_target_name_and_restore_removes_added_sections(tmp_path):
    from pypaw.applications import ApplicationPlan

    current = definition()
    current.update({"name": "Test copy", "id": "copy1"})
    current["Workflows"][0].update({"id": "wf"})
    current["Workflows"][0]["phases"][0].update({"id": "ph"})
    current["Workflows"][0]["phases"][0]["workUnits"][0].update({"id": "u1", "name": "Section"})
    target = paw(
        {}, {}, {"AppsAndPlans": {"value": [{"id": "copy1", "name": "Test copy"}]}, "Applications(": current}, [], []
    )
    apps = ApplicationService(target)
    source = definition()
    source["Workflows"][0]["phases"][0]["workUnits"][0]["name"] = "Section"
    upd = apps.plan_update(ApplicationPlan("Planning", "/shared/Planning", source), name="Test copy")
    assert upd["app_id"] == "copy1" and not any(op["path"] == "/name" for op in upd["application_ops"])

    saved = copy.deepcopy(current)
    (tmp_path / "b.json").write_text(json.dumps({"application": saved, "permissions": {}}), "utf-8")
    current["Workflows"][0]["phases"][0]["workUnits"].append({"id": "u2", "name": "Added by update", "tasks": []})
    back = apps.plan_restore(tmp_path / "b.json")
    assert {"op": "remove", "path": "/phases/ph/workUnits/u2"} in back["workflow_ops"]
    assert back["permissions"]["add_permissions"] == []
