import json

import responses
from conftest import API, HOST

ROOT = f"https://{HOST}"


@responses.activate
def test_get_children_parses_assets(paw):
    responses.get(
        f"{API}/content/assets(path='shared')/assets",
        json={"value": [{"id": "1", "name": "Finance", "type": "folder"}, {"id": "2", "name": "P&L", "type": "book"}]},
    )
    assets = paw.content.get_children("shared")
    assert [a.name for a in assets] == ["Finance", "P&L"]
    assert assets[0].is_folder and assets[1].is_book
    assert assets[1].raw["id"] == "2"


@responses.activate
def test_get_books_recursive_walks_folders(paw):
    responses.get(
        f"{API}/content/assets(path='shared')/assets",
        json={"value": [{"id": "1", "name": "Finance", "type": "folder"}, {"id": "2", "name": "A", "type": "book"}]},
    )
    responses.get(
        f"{API}/content/assets(path='shared/Finance')/assets",
        json={"value": [{"id": "3", "name": "B", "type": "book"}, {"id": "4", "name": "V", "type": "view"}]},
    )
    assert [b.name for b in paw.content.get_books("shared", recursive=True)] == [
        "B",
        "A",
    ]  # depth-first, in listing order


@responses.activate
def test_create_folder_posts_body(paw):
    responses.post(
        f"{API}/content/assets(path='shared/Finance')/assets", json={"id": "9", "name": "New", "type": "folder"}
    )
    asset = paw.content.create_folder("New", "shared/Finance")
    assert asset.id == "9"
    assert json.loads(responses.calls[0].request.body) == {"name": "New", "type": "folder"}


@responses.activate
def test_exists_false_on_404(paw):
    responses.get(f"{API}/content/assets(path='shared/Missing')", status=404)
    legacy = API.replace("/api/v1", "/pacontent/v1") + "/Assets(path='%252Fshared%252FMissing')"
    responses.get(legacy, status=404)
    assert paw.content.exists("shared/Missing") is False


@responses.activate
def test_databases_grouped_by_agent(paw):
    responses.get(
        f"{API}/databases",
        json={
            "agentA": {
                "agent_version": "2.1.25",
                "servers": [
                    {
                        "server_name": "sales",
                        "display_name": "SALES",
                        "server_status": "Running",
                        "http_port_number": 1,
                    },
                    {"server_name": "hr", "display_name": "HR", "server_status": "Stopped", "http_port_number": 2},
                ],
            }
        },
    )
    dbs = paw.databases.get_all()
    assert [(d.name, d.is_running, d.agent_id) for d in dbs] == [("sales", True, "agentA"), ("hr", False, "agentA")]


@responses.activate
def test_database_actions(paw):
    responses.get(f"{API}/databases", json={"value": [{"name": "Planning Sample", "state": "Running"}]})
    responses.post(f"{API}/databases/servers('Planning%20Sample')/restart", status=204)
    assert paw.databases.get_all_names() == ["Planning Sample"]
    assert paw.databases.restart("Planning Sample") is None


@responses.activate
def test_users_paginate_with_limit_offset_and_total(paw):
    def page(offset):
        users = [{"id": f"id{i}", "loginId": f"u{i}", "status": "ACTIVE"} for i in range(offset, min(offset + 2, 5))]
        return {"limit": 2, "offset": offset, "totalCount": 5, "value": users}

    for offset in (0, 2, 4):
        responses.get(
            f"{API}/useradmin/users",
            json=page(offset),
            match=[responses.matchers.query_param_matcher({"limit": "2", "offset": str(offset)})],
        )
    users = paw.users.get_all(page_size=2)
    assert [u.login_id for u in users] == ["u0", "u1", "u2", "u3", "u4"]
    assert users[0].state == "ACTIVE"


@responses.activate
def test_users_server_page_size_wins(paw):
    # the server returns 3 items although 2 were asked, and reports the total
    responses.get(f"{API}/useradmin/users", json={"totalCount": 3, "value": [{"id": str(i)} for i in range(3)]})
    assert len(paw.users.get_all(page_size=2)) == 3
    assert len(responses.calls) == 1


@responses.activate
def test_paginate_stops_when_server_ignores_skip(paw):
    page = [{"id": str(i)} for i in range(3)]
    responses.get(f"{API}/useradmin/users", json={"value": page})  # same page for every $skip
    assert len(paw.users.get_all(page_size=3)) == 3


@responses.activate
def test_get_by_path_falls_back_to_pacontent_with_double_encoded_slashes(paw):
    responses.get(f"{API}/content/assets(path='shared/Sales/Q1%20Plan')", status=404)
    legacy = API.replace("/api/v1", "/pacontent/v1") + "/Assets(path='%252Fshared%252FSales%252FQ1%20Plan')"
    responses.get(legacy, json={"id": "7", "name": "Q1 Plan", "type": "dashboard"})
    asset = paw.content.get_by_path("shared/Sales/Q1 Plan")
    assert asset.id == "7"
    assert "%252Fshared%252FSales%252FQ1%20Plan" in responses.calls[1].request.url


@responses.activate
def test_top_level_path_404_does_not_fall_back(paw):
    responses.get(f"{API}/content/assets(path='nowhere')", status=404)
    assert not paw.content.exists("nowhere")
    assert len(responses.calls) == 1


@responses.activate
def test_get_children_falls_back_to_pacontent_for_nested_folder(paw):
    responses.get(f"{API}/content/assets(path='shared/Sales')/assets", status=404)
    legacy = API.replace("/api/v1", "/pacontent/v1") + "/Assets(path='%252Fshared%252FSales')/Assets"
    responses.get(legacy, json={"value": [{"id": "8", "name": "Q1 Plan", "type": "dashboard"}]})
    children = paw.content.get_children("shared/Sales")
    assert [c.name for c in children] == ["Q1 Plan"]


@responses.activate
def test_update_content_only_uses_the_content_endpoint(paw):
    responses.put(f"{API}/content/assets('7')/content", status=201, json={"id": "7"})
    paw.content.update("7", "dashboard", {"a": 1, "@odata.context": "x"})
    assert len(responses.calls) == 1
    assert json.loads(responses.calls[0].request.body) == {"a": 1}


@responses.activate
def test_update_with_unchanged_properties_still_uses_the_content_endpoint(paw):
    responses.get(f"{API}/content/assets('7')", json={"id": "7", "custom_properties": {"s": "X", "path": "/p"}})
    responses.put(f"{API}/content/assets('7')/content", status=201, json={"id": "7"})
    paw.content.update("7", "dashboard", {"a": 1}, custom_properties={"s": "X"})
    assert [c.request.method for c in responses.calls] == ["GET", "PUT"]


@responses.activate
def test_update_with_changed_properties_explains_a_401(paw):
    responses.get(f"{API}/content/assets('7')", json={"id": "7", "custom_properties": {"s": "X"}})
    responses.put(f"{API}/content/assets(id='7',type='view')", status=401, json={"authenticate": {}})
    try:
        paw.content.update("7", "view", {"a": 1}, custom_properties={"s": "Y"})
    except Exception as e:  # noqa: BLE001
        assert "session login" in str(e) and "custom_properties" in str(e)
    else:
        raise AssertionError("expected a refusal")
    assert all("/content')" not in c.request.url for c in responses.calls)


@responses.activate
def test_update_falls_back_to_pacontent_when_the_content_endpoint_is_refused(paw):
    responses.put(f"{API}/content/assets('7')/content", status=403, json={"error": "no"})
    responses.put(f"{API}/content/assets(id='7',type='dashboard')", status=404)
    legacy = API.replace("/api/v1", "/pacontent/v1") + "/Assets(id='7',type='dashboard')"
    responses.put(legacy, json={"id": "7"})
    paw.content.update("7", "dashboard", {"a": 1})
    assert json.loads(responses.calls[-1].request.body) == {"content": {"a": 1}}


@responses.activate
def test_create_under_a_parent_id_falls_back_to_the_path_form(paw):
    responses.post(f"{API}/content/assets('42')/assets", status=404)
    responses.post(f"{API}/content/assets(path='shared/A')/assets", json={"id": "9", "name": "B", "type": "folder"})
    assert paw.content.create_folder("B", "shared/A", parent_id="42").id == "9"
    assert len(responses.calls) == 2


@responses.activate
def test_principals_come_from_the_content_api(paw):
    responses.get(f"{API}/content/users", json={"value": [{"id": "a" * 24, "name": "J Doe", "wa-user-id": "W1"}]})
    responses.get(f"{API}/content/groups", json={"value": [{"id": "b" * 24, "name": "Finance"}]})
    responses.get(f"{API}/useradmin/users", json={"users": [{"id": "W1", "loginId": "jdoe"}], "totalCount": 1})
    from pypaw.permissions import Principals

    principals = Principals.load(paw)
    assert principals.name("user", "a" * 24) == "jdoe"
    assert principals.id("group", "finance") == "b" * 24


@responses.activate
def test_set_permissions_sends_the_ui_bulk_request(paw):
    url = f"{API}/content/assets('7')/permissions"
    before = {"permissions": [{"user": "u1", "permissions": ["list", "open"]}], "inherit": True}
    after = {"permissions": [{"group": "g", "permissions": ["open"]}], "inherit": False}
    responses.get(url, json=before)
    responses.get(url, json=after)
    bulk = responses.patch(f"{ROOT}/neo/idvisualizations/c/v2/bulkpermissions", json={})
    paw.content.set_permissions("7", after)
    body = json.loads(bulk.calls[0].request.body)
    assert bulk.calls[0].request.url.endswith("recursive=false")
    assert body == {
        "inherit": False,
        "permissions": [
            {"teams": ["g"], "users": [], "permissions": ["open"]},
            {"teams": [], "users": ["u1"], "permissions": []},
        ],
        "assets": ["7"],
    }


@responses.activate
def test_set_permissions_fails_when_paw_drops_the_entries(paw):
    url = f"{API}/content/assets('7')/permissions"
    responses.get(url, json={"permissions": [], "inherit": True})
    responses.patch(f"{ROOT}/neo/idvisualizations/c/v2/bulkpermissions", status=404)
    responses.patch(f"{ROOT}/idvisualizations/c/v2/bulkpermissions", json={})
    try:
        paw.content.set_permissions("7", {"permissions": [{"group": "g", "permissions": ["open"]}], "inherit": False})
    except Exception as e:  # noqa: BLE001
        assert "kept 0 of 1" in str(e)
    else:
        raise AssertionError("expected a failure")


@responses.activate
def test_group_members_are_read_page_after_page(paw):
    url = f"{API}/useradmin/groups/G1/users"
    page1 = [{"id": f"U{i}", "loginId": f"u{i}"} for i in range(200)]
    page2 = [{"id": "U200", "loginId": "u200"}]
    responses.get(
        url,
        json={"totalCount": 201, "value": page1},
        match=[responses.matchers.query_param_matcher({"limit": "200", "offset": "0"})],
    )
    responses.get(
        url,
        json={"totalCount": 201, "value": page2},
        match=[responses.matchers.query_param_matcher({"limit": "200", "offset": "200"})],
    )
    assert len(paw.groups.get_users("G1")) == 201


def test_groups_from_the_user_admin_api_have_names():
    from pypaw.objects import Group

    group = Group.from_dict({"groupId": "G1", "displayName": "Finance", "description": "d"})
    assert (group.id, group.name) == ("G1", "Finance")


@responses.activate
def test_unreadable_listing_is_an_error_not_an_empty_folder(paw):
    import pytest

    from pypaw import PAWRestException

    responses.get(f"{API}/content/assets('f1')/assets", json={"error": {"message": "no access"}})
    with pytest.raises(PAWRestException):
        paw.content.get_children_by_id("f1")
    responses.get(f"{API}/content/assets('f2')/assets", json={"value": []})
    assert paw.content.get_children_by_id("f2") == []


@responses.activate
def test_set_permissions_fails_when_paw_lists_the_group_without_its_rights(paw):
    url = f"{API}/content/assets('7')/permissions"
    responses.get(url, json={"permissions": [{"group": "g", "permissions": []}], "inherit": False})
    responses.patch(f"{ROOT}/neo/idvisualizations/c/v2/bulkpermissions", json={})
    try:
        paw.content.set_permissions("7", {"permissions": [{"group": "g", "permissions": ["open"]}], "inherit": False})
    except Exception as e:  # noqa: BLE001
        assert "kept 0 of 1" in str(e)
    else:
        raise AssertionError("expected a failure")
