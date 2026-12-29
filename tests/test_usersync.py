from types import SimpleNamespace

from pypaw.objects import Group, User
from pypaw.usersync import SyncRules, compare, read_paw, read_tm1


def tm1_service(base_url, users):
    security = SimpleNamespace(get_all_users=lambda: users)
    return SimpleNamespace(security=security, _tm1_rest=SimpleNamespace(_base_url=base_url))


def tm1_user(name, groups, enabled=True):
    return SimpleNamespace(name=name, groups=groups, enabled=enabled)


RULES = SyncRules.from_dict(
    {
        "groups": {"Planners": "Planning - Edit"},
        "group_patterns": [{"tm1": "^(.*)_Read$", "paw": r"\1 - View"}],
        "ignore_users": ["svc_tm1"],
    }
)


def test_rules_map_groups_and_logins():
    assert RULES.login("CORP\\JDoe") == "jdoe" and RULES.login("jdoe@corp.com") == "jdoe"
    assert RULES.paw_groups_for("planners") == ["Planning - Edit"]
    assert RULES.paw_groups_for("Sales_Read") == ["Sales - View"]
    assert RULES.paw_groups_for("ADMIN") == [] and RULES.paw_groups_for("Other") == []


def test_compare_reports_both_sides_and_managed_groups_only():
    tm1 = read_tm1(
        [
            tm1_service("https://paw/api/v1/tm1/Sales/api/v1", [tm1_user("CORP\\jdoe", ["Sales_Read", "ADMIN"])]),
            tm1_service(
                "https://paw/api/v1/tm1/Plan/api/v1",
                [tm1_user("jdoe", ["Planners"]), tm1_user("new", []), tm1_user("gone", [], enabled=False)],
            ),
        ],
        RULES,
    )
    users = [
        User(id="1", login_id="JDOE"),
        User(id="2", login_id="left", state="active"),
        User(id="3", login_id="svc_tm1"),
    ]
    members = {"G1": [users[0]], "G2": [users[0]], "G3": [users[0]]}
    paw = SimpleNamespace(
        users=SimpleNamespace(get_all=lambda: users),
        groups=SimpleNamespace(
            get_all=lambda: [
                Group(id="G1", name="Planning - Edit"),
                Group(id="G2", name="Finance - View"),
                Group(id="G3", name="Unmanaged"),
            ],
            get_users=lambda gid: members[gid],
        ),
    )
    rows = {r.login: r for r in compare(tm1, read_paw(paw, RULES), RULES)}
    assert set(rows) == {"jdoe", "new", "left"}
    assert rows["jdoe"].status == "groups differ"
    assert rows["jdoe"].instances == ["Plan", "Sales"]
    assert rows["jdoe"].missing_groups == ["Sales - View"]
    assert rows["jdoe"].extra_groups == []  # Finance - View and Unmanaged are not managed
    assert rows["new"].status == "only in TM1"
    assert rows["left"].status == "only in PAW" and rows["left"].paw_state == "active"
