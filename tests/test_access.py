import json

from pypaw.access import TemporaryAccess, restore_access
from pypaw.permissions import Principals

ME = "u" * 24
GROUP = "g" * 24


class Content:
    def __init__(self, docs, effective):
        self.docs, self.effective, self.writes = docs, effective, []

    def get_permissions(self, asset_id, effective=False):
        return (self.effective if effective else self.docs)[asset_id]

    def set_permissions(self, asset_id, body):
        self.writes.append((asset_id, body))
        self.docs[asset_id] = {"inherit": body["inherit"], "permissions": body["permissions"]}
        self.effective[asset_id] = self.docs[asset_id]


class Me:
    id = "admin1"
    name = "me"


class Users:
    def get_current(self):
        return Me()

    def get_groups(self, user_id):
        return []


class Paw:
    def __init__(self, content):
        self.content, self.users = content, Users()


def principals():
    p = Principals()
    p.wa_users["admin1"] = ME
    return p


def test_grants_then_puts_back_exactly(tmp_path):
    closed = {
        "inherit": False,
        "permissions": [{"group": GROUP, "permissions": ["list", "open"]}, {"user": "x", "permissions": []}],
    }
    content = Content({"f": json.loads(json.dumps(closed))}, {"f": closed})
    backup = tmp_path / "b.json"
    with TemporaryAccess(Paw(content), principals(), backup, log=lambda m: None) as access:
        assert access.ensure("f", "shared/F")
        assert backup.exists()  # saved before the change
        granted = content.docs["f"]
        assert {"user": ME, "permissions": ["list", "open", "write", "manage", "secure"]} in granted["permissions"]
        assert not access.ensure("f", "shared/F")  # once only
    assert content.docs["f"] == {"inherit": False, "permissions": [{"group": GROUP, "permissions": ["list", "open"]}]}
    assert not backup.exists()


def test_inheriting_asset_gets_inheritance_back(tmp_path):
    inherited = {"inherit": True, "permissions": [{"group": GROUP, "permissions": ["list"]}]}
    content = Content({"a": {"inherit": True, "permissions": []}}, {"a": inherited})
    with TemporaryAccess(Paw(content), principals(), tmp_path / "b.json", log=lambda m: None) as access:
        access.ensure("a")
        assert content.docs["a"]["inherit"] is False
        assert {"group": GROUP, "permissions": ["list"]} in content.docs["a"]["permissions"]
    assert content.docs["a"] == {"inherit": True, "permissions": []}


def test_set_final_and_restore_from_file(tmp_path):
    content = Content({"f": {"inherit": False, "permissions": []}}, {"f": {"permissions": []}})
    backup = tmp_path / "b.json"
    access = TemporaryAccess(Paw(content), principals(), backup, log=lambda m: None)
    access.ensure("f")
    final = {"inherit": False, "permissions": [{"group": GROUP, "permissions": ["list"]}]}
    access.set_final("f", final)
    assert restore_access(Paw(content), backup, log=lambda m: None) == []  # as after a crash
    assert content.docs["f"] == final
    assert not backup.exists()


def test_dry_run_writes_nothing(tmp_path):
    content = Content({"f": {"inherit": False, "permissions": []}}, {"f": {"permissions": []}})
    access = TemporaryAccess(Paw(content), principals(), tmp_path / "b.json", dry_run=True, log=lambda m: None)
    assert access.ensure("f", "shared/F")
    assert content.writes == [] and not (tmp_path / "b.json").exists()


def test_ensure_chain_grants_each_level_that_cuts_inheritance(tmp_path):
    from pypaw.access import ensure_chain

    closed = {"inherit": False, "permissions": [{"group": GROUP, "permissions": ["list"]}]}
    content = Content(
        {k: json.loads(json.dumps(closed)) for k in ("top", "sub", "book")},
        {k: json.loads(json.dumps(closed)) for k in ("top", "sub", "book")},
    )
    with TemporaryAccess(Paw(content), principals(), tmp_path / "b.json", log=lambda m: None) as access:
        granted = ensure_chain(access, [("top", "shared/T"), ("sub", "shared/T/S"), ("book", "shared/T/S/B")])
        assert granted == ["shared/T", "shared/T/S", "shared/T/S/B"]
    assert all(content.docs[k] == closed for k in ("top", "sub", "book"))


def test_ensure_path_grants_each_level_that_needs_it(tmp_path, monkeypatch):
    import pypaw.package

    closed = {"inherit": False, "permissions": [{"group": GROUP, "permissions": ["list"]}]}
    inherits = {"inherit": True, "permissions": []}
    docs = {"a": dict(closed), "b": dict(inherits), "c": dict(closed)}
    content = Content(json.loads(json.dumps(docs)), {"a": closed, "b": closed, "c": closed})
    ids = {"shared/A": "a", "shared/A/B": "b", "shared/A/B/C": "c"}
    monkeypatch.setattr(pypaw.package, "resolve_folder_id", lambda paw, path: ids.get(path))
    with TemporaryAccess(Paw(content), principals(), tmp_path / "b.json") as access:
        granted = access.ensure_path("/shared/A/B/C")
        # B inherits from A once A is granted; C cuts inheritance and needs its own grant
        content.effective["b"] = content.docs["a"]
        assert granted[0] == "shared/A" and "shared/A/B/C" in granted
    assert content.docs["a"] == closed and content.docs["c"] == closed


def test_permissions_before_ignores_the_temporary_grant(tmp_path):
    closed = {"inherit": False, "permissions": [{"group": GROUP, "permissions": ["list"]}]}
    content = Content({"f": json.loads(json.dumps(closed))}, {"f": closed})
    with TemporaryAccess(Paw(content), principals(), tmp_path / "b.json") as access:
        access.ensure("f", "shared/F")
        assert any(e.get("user") == ME for e in content.docs["f"]["permissions"])
        before = access.permissions_before("f")
        access.set_final("f", {"inherit": True, "permissions": []})
        assert access.permissions_before("f") == before
    assert before == closed
