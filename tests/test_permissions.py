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
