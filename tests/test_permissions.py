from pypaw.objects.user import Group, User
from pypaw.permissions import Principals, to_ids, to_names


def test_unknown_ids_such_as_everyone_are_kept_as_ids():
    source = Principals.build([User(id="u1", login_id="jdoe")], [Group(id="g1", name="Finance")])
    named = to_names(
        {"permissions": [{"group": "EVERYONE", "permissions": ["list"]}, {"group": "g1", "permissions": ["open"]}]},
        source,
    )
    assert named["unknown"] == ["group:EVERYONE"]
    target = Principals.build([], [Group(id="G-1", name="finance")])
    body, missing = to_ids(named, target)
    assert body == {
        "permissions": [{"group": "EVERYONE", "permissions": ["list"]}, {"group": "G-1", "permissions": ["open"]}],
        "inherit": True,
    }
    assert missing == []


def test_ids_under_other_keys_are_found_and_foreign_ids_are_missing():
    user = User.from_dict({"id": "admin-1", "userId": "0123456789abcdef01234567", "loginId": "jdoe"})
    source = Principals.build([user], [])
    named = to_names({"permissions": [{"user": "0123456789abcdef01234567", "permissions": ["open"]}]}, source)
    assert named["entries"][0]["user"] == "jdoe" and named["unknown"] == []

    foreign = {"entries": [{"group": "671759617738b8f8547ef7e8", "by": "id", "permissions": ["open"]}]}
    body, missing = to_ids(foreign, Principals())
    assert body["permissions"] == [] and missing == ["group:671759617738b8f8547ef7e8"]


def test_rights_of_combines_user_groups_and_everyone():
    from pypaw.permissions import rights_of

    effective = {
        "permissions": [
            {"user": "u1", "permissions": ["list"]},
            {"group": "g1", "permissions": ["open", "secure"]},
            {"group": "g2", "permissions": ["write"]},
            {"group": "EVERYONE", "permissions": ["list"]},
        ]
    }
    assert rights_of(effective, {("user", "u1"), ("group", "g1"), ("group", "EVERYONE")}) == {"list", "open", "secure"}


def test_full_control_holders_names_groups_and_users():
    from pypaw.permissions import full_control_holders

    principals = Principals(names={("group", "g1"): "Content admins"})
    document = {
        "permissions": [
            {"group": "g1", "permissions": ["list", "open", "write", "manage", "secure"]},
            {"group": "g2", "permissions": ["list", "open"]},
            {"user": "u9", "permissions": ["secure"]},
        ]
    }
    assert full_control_holders(document, principals) == ["group:Content admins", "user:u9"]


def test_same_ignores_principals_listed_without_rights():
    from pypaw.permissions import same

    current = {
        "inherit": False,
        "permissions": [{"group": "g1", "permissions": ["list"]}, {"group": "g2", "permissions": []}],
    }
    assert same(current, {"inherit": False, "permissions": [{"group": "g1", "permissions": ["list"]}]})
