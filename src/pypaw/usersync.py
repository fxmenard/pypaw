"""Compare PAW users and groups with TM1, TM1 being the reference. Read only.

TM1 decides who should exist and in which groups; PAW is checked against it::

    rules = SyncRules.from_dict(json.load(open("user_mapping.json")))
    tm1_side = read_tm1([paw.tm1("Sales"), paw.tm1("Finance")], rules)
    paw_side = read_paw(paw, rules)
    for row in compare(tm1_side, paw_side, rules):
        print(row.login, row.status, row.missing_groups, row.extra_groups)

Only the PAW groups named by the rules ("managed" groups) are compared: groups PAW
users get by other means are left alone. Nothing here writes to PAW or TM1.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Pattern, Set, Tuple

#: TM1's own groups, never mapped unless a rule names them explicitly
TM1_BUILTIN_GROUPS = {"admin", "dataadmin", "securityadmin", "operationsadmin", "everyone"}


@dataclass
class SyncRules:
    """How TM1 names map to PAW names.

    ``groups``: TM1 group -> PAW group (or a list of PAW groups), exact names.
    ``group_patterns``: ``[(regex on the TM1 group, PAW group template)]``, e.g.
    ``("^(.*)_Read$", r"\\1 - View")``; the first match wins, after ``groups``.
    ``strip_domain``: compare ``DOMAIN\\login`` and ``login@domain`` as ``login``.
    ``ignore_users``: logins left out on both sides (service accounts, admin).
    """

    groups: Dict[str, List[str]] = field(default_factory=dict)
    group_patterns: List[Tuple[Pattern, str]] = field(default_factory=list)
    strip_domain: bool = True
    ignore_users: Set[str] = field(default_factory=set)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SyncRules":
        groups = {k: [v] if isinstance(v, str) else list(v) for k, v in (data.get("groups") or {}).items()}
        patterns = [(re.compile(p["tm1"], re.IGNORECASE), p["paw"]) for p in data.get("group_patterns") or []]
        return cls(
            groups={k.lower(): v for k, v in groups.items()},
            group_patterns=patterns,
            strip_domain=bool(data.get("strip_domain", True)),
            ignore_users={u.lower() for u in data.get("ignore_users") or []},
        )

    def login(self, name: str) -> str:
        """The key a user is compared by: lower case, without domain if asked."""
        key = (name or "").strip()
        if self.strip_domain:
            key = key.rsplit("\\", 1)[-1].split("@", 1)[0]
        return key.lower()

    def paw_groups_for(self, tm1_group: str) -> List[str]:
        """The PAW groups a TM1 group gives, or [] when the rules leave it out."""
        mapped = self.groups.get(tm1_group.lower())
        if mapped is not None:
            return mapped
        if tm1_group.lower() in TM1_BUILTIN_GROUPS:
            return []
        for pattern, template in self.group_patterns:
            match = pattern.fullmatch(tm1_group)
            if match:
                return [match.expand(template)]
        return []

    def managed_paw_groups(self, seen_tm1_groups: Iterable[str]) -> Set[str]:
        """Every PAW group the rules can produce: the only ones compared (lower case)."""
        managed = {g.lower() for targets in self.groups.values() for g in targets}
        for group in seen_tm1_groups:
            managed.update(g.lower() for g in self.paw_groups_for(group))
        return managed


@dataclass
class Tm1User:
    login: str
    names: Set[str] = field(default_factory=set)  # as each instance spells it
    groups: Set[str] = field(default_factory=set)  # TM1 groups, all instances
    instances: Set[str] = field(default_factory=set)


@dataclass
class PawUser:
    login: str
    name: Optional[str] = None
    state: Optional[str] = None
    groups: Set[str] = field(default_factory=set)  # PAW group names


@dataclass
class Difference:
    login: str
    status: str  # "only in PAW", "only in TM1", "groups differ", "in sync"
    paw_state: Optional[str] = None
    instances: List[str] = field(default_factory=list)
    missing_groups: List[str] = field(default_factory=list)  # PAW should add
    extra_groups: List[str] = field(default_factory=list)  # PAW has, TM1 does not justify


def read_tm1(services: Iterable[Any], rules: SyncRules) -> Dict[str, Tm1User]:
    """Users of one or more TM1 databases (TM1py ``TM1Service``), merged by login.

    Disabled TM1 users count as absent.
    """
    users: Dict[str, Tm1User] = {}
    for tm1 in services:
        instance = _instance_name(tm1)
        for user in tm1.security.get_all_users():
            if getattr(user, "enabled", None) is False:
                continue
            key = rules.login(user.name)
            if not key or key in rules.ignore_users:
                continue
            entry = users.setdefault(key, Tm1User(key))
            entry.names.add(user.name)
            entry.groups.update(user.groups)
            entry.instances.add(instance)
    return users


def read_paw(paw: Any, rules: SyncRules, group_names: Optional[Iterable[str]] = None) -> Dict[str, PawUser]:
    """PAW users with their groups. ``group_names``: read the members of these groups
    only (default: every group), which saves one request per group left out."""
    users: Dict[str, PawUser] = {}
    for user in paw.users.get_all():
        key = rules.login(user.login_id or "")
        if key and key not in rules.ignore_users:
            users[key] = PawUser(key, user.name, user.state)
    wanted = {g.lower() for g in group_names} if group_names is not None else None
    for group in paw.groups.get_all():
        if not group.name or (wanted is not None and group.name.lower() not in wanted):
            continue
        for member in paw.groups.get_users(group.id):
            entry = users.get(rules.login(member.login_id or ""))
            if entry is not None:
                entry.groups.add(group.name)
    return users


def compare(tm1: Dict[str, Tm1User], paw: Dict[str, PawUser], rules: SyncRules) -> List[Difference]:
    """One row per user found on either side, sorted by login."""
    managed = rules.managed_paw_groups(g for u in tm1.values() for g in u.groups)
    rows = []
    for key in sorted(set(tm1) | set(paw)):
        t, p = tm1.get(key), paw.get(key)
        if t is None:
            rows.append(Difference(key, "only in PAW", p.state))
            continue
        if p is None:
            rows.append(Difference(key, "only in TM1", instances=sorted(t.instances)))
            continue
        should = {g.lower(): g for tg in t.groups for g in rules.paw_groups_for(tg)}
        has = {g.lower(): g for g in p.groups if g.lower() in managed}
        missing = sorted(should[g] for g in set(should) - set(has))
        extra = sorted(has[g] for g in set(has) - set(should))
        status = "groups differ" if missing or extra else "in sync"
        rows.append(Difference(key, status, p.state, sorted(t.instances), missing, extra))
    return rows


def _instance_name(tm1: Any) -> str:
    url = getattr(getattr(tm1, "_tm1_rest", None), "_base_url", "") or ""
    match = re.search(r"/tm1/([^/]+)/", url)
    return match.group(1) if match else url or "tm1"
