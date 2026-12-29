from types import SimpleNamespace

from pypaw.objects import Group, User
from pypaw.usersync import SyncRules, compare, read_paw, read_tm1, suggest_rules, suggestions_to_rules


def tm1_service(users):
    return SimpleNamespace(security=SimpleNamespace(get_all_users=lambda: users))


def tm1_user(name, groups, enabled=True):
    return SimpleNamespace(name=name, groups=groups, enabled=enabled)


def broken():
    raise ConnectionError("database stopped")


RULES = SyncRules.from_dict(
    {
        "ignore_users": ["svc_tm1"],
        "rules": [
            {"tm1": "Planners", "paw": "Planning - Edit"},
            {"tm1": "Readers", "instance": "Sales", "paw": "Sales - View"},
            {"tm1": "Readers", "instance": "Plan", "paw": "Sales - View"},
            {"tm1_pattern": "^(.*)_Read$", "paw": r"\1 - View"},
        ],
    }
)


def fake_paw(users, groups, members):
    return SimpleNamespace(
        users=SimpleNamespace(get_all=lambda: users),
        groups=SimpleNamespace(get_all=lambda: groups, get_users=lambda gid: members.get(gid, [])),
    )


def test_rules_are_cumulative_and_can_target_a_database():
    assert RULES.login("CORP\\JDoe") == "jdoe" and RULES.login("jdoe@corp.com") == "jdoe"
    assert RULES.paw_groups_for("Any", "planners") == ["Planning - Edit"]
    assert RULES.paw_groups_for("Sales", "Readers") == ["Sales - View"]
    assert RULES.paw_groups_for("Finance", "Readers") == []
    assert RULES.paw_groups_for("X", "Sales_Read") == ["Sales - View"]
    assert RULES.paw_groups_for("X", "ADMIN") == []


def test_compare_reports_both_sides_and_managed_groups_only():
    tm1 = read_tm1(
        {
            "Sales": tm1_service([tm1_user("CORP\\jdoe", ["Readers", "ADMIN"])]),
            "Plan": tm1_service([tm1_user("jdoe", ["Planners"]), tm1_user("new", []), tm1_user("gone", [], False)]),
        },
        RULES,
    )
    users = [
        User(id="1", login_id="JDOE"),
        User(id="2", login_id="left", state="active"),
        User(id="3", login_id="svc_tm1"),
    ]
    groups = [Group(id="G1", name="Planning - Edit"), Group(id="G2", name="Other"), Group(id="G3", name="Sales - View")]
    paw = fake_paw(users, groups, {"G1": [users[0]], "G2": [users[0]]})
    rows = {r.login: r for r in compare(tm1, read_paw(paw, RULES), RULES)}
    assert set(rows) == {"jdoe", "new", "left"}
    assert rows["jdoe"].status == "groups differ"
    assert rows["jdoe"].instances == ["Plan", "Sales"]
    assert rows["jdoe"].missing_groups == ["Sales - View"] and rows["jdoe"].extra_groups == []
    assert rows["new"].status == "only in TM1"
    assert rows["left"].status == "only in PAW" and rows["left"].paw_state == "active"


def test_an_unreadable_database_makes_departures_unverified():
    tm1 = read_tm1({"Plan": tm1_service([tm1_user("jdoe", [])]), "Down": broken}, RULES)
    assert tm1.read == ["Plan"] and "database stopped" in tm1.failed["Down"]
    paw = fake_paw([User(id="2", login_id="left")], [], {})
    [row] = [r for r in compare(tm1, read_paw(paw, RULES), RULES) if r.login == "left"]
    assert row.status == "only in PAW (unverified)"


def test_suggest_rules_keeps_specific_groups_and_folds_scopes():
    regions = ["EMEA", "APAC", "AMER"]
    tm1_users = [tm1_user(f"{r.lower()}{n}", [f"collector_{r}"]) for r in regions for n in range(3)]
    tm1_users += [tm1_user(f"other{n}", ["Viewers"]) for n in range(9)] + [tm1_user("solo", ["Tiny"])]
    tm1 = read_tm1({"Sales": tm1_service(tm1_users)}, SyncRules())
    users = [User(id=u.name, login_id=u.name) for u in tm1_users]
    collectors = [u for u in users if not u.login_id.startswith(("other", "solo"))]
    paw = fake_paw(
        users,
        [Group(id="C", name="ctc_collector"), Group(id="A", name="All users")],
        {"C": collectors, "A": users},
    )
    found = suggest_rules(tm1, read_paw(paw, SyncRules()))
    assert {(s.tm1_group, s.paw_group) for s in found.rules} == {(f"collector_{r}", "ctc_collector") for r in regions}
    assert found.broad_groups == [("All users", 19)]
    assert found.too_small == [("Sales", "Tiny", 1)]
    draft = suggestions_to_rules(found)
    [pattern] = draft["patterns"]
    assert pattern["paw"] == "ctc_collector" and len(pattern["covers"]) == 3
    rules = SyncRules.from_dict({"rules": [pattern]})
    assert rules.paw_groups_for("Sales", "collector_LATAM") == ["ctc_collector"]
    assert SyncRules.from_dict(draft).paw_groups_for("Sales", "collector_EMEA") == ["ctc_collector"]


def test_explain_paw_groups_and_snapshot(tmp_path):
    from pypaw.usersync import explain_paw_groups, explanations_to_rules, load_snapshot, save_snapshot

    tm1_users = [tm1_user(f"e{n}", ["col_EMEA", "Data_FR"]) for n in range(4)]
    tm1_users += [tm1_user(f"a{n}", ["col_APAC"]) for n in range(3)] + [tm1_user("x", ["Data_FR"])]
    tm1 = read_tm1({"Sales": tm1_service(tm1_users)}, SyncRules())
    users = [User(id=u.name, login_id=u.name) for u in tm1_users] + [User(id="z", login_id="z")]
    members = [u for u in users if u.login_id[0] in "ea"] + [users[-1]]
    paw = read_paw(fake_paw(users, [Group(id="C", name="ctc_collector")], {"C": members}), SyncRules())
    save_snapshot(tm1, paw, tmp_path / "snap.json")
    tm1, paw = load_snapshot(tmp_path / "snap.json")
    [row] = explain_paw_groups(tm1, paw)
    assert row.terms == [("Sales", "col_EMEA"), ("Sales", "col_APAC")]  # Data_FR: x is not a collector
    assert row.missing == {"z"} and row.extra == set() and row.members == 8
    assert len(explanations_to_rules([row])["rules"]) == 2


def test_role_families_fold_scopes_and_propose_groups():
    from pypaw.usersync import families_to_rules, role_families

    tm1_users = [tm1_user(f"r{r}", [f"FIN_Report_{r}", f"GEO_{r}"]) for r in ("EMEA", "APAC", "AMER")]
    tm1_users += [tm1_user(f"c{n}", [f"Collector_{n}"]) for n in range(3)] + [tm1_user("z", ["Lonely"])]
    tm1 = read_tm1({"Sales": tm1_service(tm1_users)}, SyncRules())
    users = [User(id=u.name, login_id=u.name) for u in tm1_users]
    paw = read_paw(fake_paw(users, [Group(id="R", name="fin_report")], {"R": users[:3]}), SyncRules())
    families, alone = role_families(tm1, paw)
    by_prefix = {f.prefix: f for f in families}
    assert set(by_prefix) == {"FIN_Report_", "GEO_", "Collector_"}
    assert by_prefix["FIN_Report_"].scopes == ["AMER", "APAC", "EMEA"]
    assert by_prefix["GEO_"].scope_only and not by_prefix["Collector_"].scope_only
    assert alone == [("Sales", "Lonely")]
    draft = families_to_rules(families)
    report = next(r for r in draft["rules"] if r["tm1_pattern"].startswith("^FIN"))
    assert report["paw"] == "fin_report" and "new" not in report  # reused, members match
    collector = next(r for r in draft["rules"] if "Collector" in r["tm1_pattern"])
    assert collector["new"] and collector["paw"] == "Collector"
    assert [s["prefix"] for s in draft["scope_only"]] == ["GEO_"]
    assert SyncRules.from_dict(draft).paw_groups_for("Other", "FIN_Report_LATAM") == ["fin_report"]


def test_group_filter_leaves_out_personal_groups_and_excluded_databases():
    from pypaw.usersync import GroupFilter, group_members

    tm1 = read_tm1(
        {
            "Sales": tm1_service(
                [
                    tm1_user("jdoe", ["JDOE", "Collector_JDOE", "Collector_EMEA"]),
                    tm1_user("amy", ["Collector_EMEA", "IND_01"]),
                    tm1_user("bob", ["IND_01"]),
                ]
            ),
            "SalesArchive": tm1_service([tm1_user("old", ["Collector_EMEA"])]),
        },
        SyncRules(),
    )
    filt = GroupFilter(exclude_instances=["archive$"])
    members = group_members(tm1, filt=filt)
    assert set(members) == {("Sales", "Collector_EMEA"), ("Sales", "IND_01")}
    assert sorted(filt.personal_groups) == [("Sales", "Collector_JDOE"), ("Sales", "JDOE")]
    assert filt.excluded_groups == [("SalesArchive", "Collector_EMEA")]
    assert "old" in tm1.users  # still in the reference of who exists


def test_protected_paw_groups_are_never_managed():
    rules = SyncRules.from_dict(
        {"protected_groups": ["admin"], "rules": [{"tm1": "Ops", "paw": ["Ops - Edit", "Functional Admin"]}]}
    )
    assert rules.managed_paw_groups() == {"ops - edit"}
    tm1 = read_tm1({"X": tm1_service([tm1_user("amy", ["Ops"])])}, rules)
    paw = read_paw(fake_paw([User(id="1", login_id="amy")], [], {}), rules)
    [row] = compare(tm1, paw, rules)
    assert row.missing_groups == ["Ops - Edit"]
