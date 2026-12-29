"""Compare PAW users and groups with TM1, TM1 being the reference. Read only.

TM1 decides who should exist and in which groups; PAW is checked against it. The
reference is the union of every TM1 database read: a user declared in one of them
only is not "gone"::

    rules = SyncRules.from_dict(json.load(open("user_rules.json")))
    tm1_side = read_tm1({db: paw.tm1(db) for db in paw.databases.get_all_names()}, rules)
    paw_side = read_paw(paw, rules)
    for row in compare(tm1_side, paw_side, rules):
        print(row.login, row.status, row.missing_groups, row.extra_groups)

Rules map TM1 groups to PAW groups. They are cumulative: every rule that matches
applies, so several TM1 groups, from one or several databases, can lead to the same
PAW group. Only the PAW groups the rules name ("managed" groups) are compared: groups
PAW users get by other means are left alone. When TM1 and PAW names have nothing in
common, :func:`suggest_rules` drafts rules from the members the groups share.

Nothing here writes to PAW or TM1.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Pattern, Set, Tuple

#: TM1's own groups, only mapped when a rule names them exactly
TM1_BUILTIN_GROUPS = {"admin", "dataadmin", "securityadmin", "operationsadmin", "everyone"}


@dataclass
class Rule:
    """TM1 group (exact name or regex) -> PAW group, optionally for one database only."""

    paw: str
    tm1: Optional[str] = None
    pattern: Optional[Pattern] = None
    instance: Optional[str] = None

    def apply(self, instance: str, group: str) -> Optional[str]:
        if self.instance and self.instance.lower() != instance.lower():
            return None
        if self.tm1 is not None:
            return self.paw if self.tm1.lower() == group.lower() else None
        if group.lower() in TM1_BUILTIN_GROUPS:
            return None
        match = self.pattern.fullmatch(group) if self.pattern else None
        return match.expand(self.paw) if match else None


@dataclass
class SyncRules:
    """How TM1 names map to PAW names. ``from_dict`` reads this JSON::

        {
          "strip_domain": true,
          "ignore_users": ["admin"],
          "rules": [
            {"tm1": "Planners", "paw": "Planning - Edit"},
            {"tm1": "Readers", "instance": "Sales", "paw": "Sales - View"},
            {"tm1_pattern": "^(.*)_Read$", "paw": "\\\\1 - View"}
          ]
        }

    ``paw`` may also be a list of PAW groups. ``strip_domain`` compares
    ``DOMAIN\\login`` and ``login@domain`` as ``login``.
    """

    rules: List[Rule] = field(default_factory=list)
    strip_domain: bool = True
    ignore_users: Set[str] = field(default_factory=set)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SyncRules":
        rules: List[Rule] = []
        for item in data.get("rules") or []:
            targets = item["paw"] if isinstance(item["paw"], list) else [item["paw"]]
            pattern = re.compile(item["tm1_pattern"], re.IGNORECASE) if item.get("tm1_pattern") else None
            for paw in targets:
                rules.append(Rule(paw, item.get("tm1"), pattern, item.get("instance")))
        # shorter forms: {"groups": {tm1: paw | [paw]}, "group_patterns": [{"tm1", "paw"}]}
        for tm1, paw in (data.get("groups") or {}).items():
            rules.extend(Rule(p, tm1) for p in ([paw] if isinstance(paw, str) else paw))
        for item in data.get("group_patterns") or []:
            rules.append(Rule(item["paw"], pattern=re.compile(item["tm1"], re.IGNORECASE)))
        return cls(rules, bool(data.get("strip_domain", True)), {u.lower() for u in data.get("ignore_users") or []})

    def login(self, name: str) -> str:
        """The key a user is compared by: lower case, without domain if asked."""
        key = (name or "").strip()
        if self.strip_domain:
            key = key.rsplit("\\", 1)[-1].split("@", 1)[0]
        return key.lower()

    def paw_groups_for(self, instance: str, group: str) -> List[str]:
        """Every PAW group this TM1 group gives (all matching rules), or []."""
        found: List[str] = []
        for rule in self.rules:
            paw = rule.apply(instance, group)
            if paw and paw.lower() not in (f.lower() for f in found):
                found.append(paw)
        return found

    def managed_paw_groups(self, seen: Iterable[Tuple[str, str]] = ()) -> Set[str]:
        """Every PAW group the rules can produce (lower case): the only ones compared.

        Exact rules always count; pattern rules count for the (instance, group) pairs seen.
        """
        managed = {r.paw.lower() for r in self.rules if r.tm1 is not None}
        for instance, group in seen:
            managed.update(g.lower() for g in self.paw_groups_for(instance, group))
        return managed


@dataclass
class Tm1User:
    login: str
    names: Set[str] = field(default_factory=set)  # as each database spells it
    groups: Set[Tuple[str, str]] = field(default_factory=set)  # (database, TM1 group)
    instances: Set[str] = field(default_factory=set)  # databases declaring the user


@dataclass
class Tm1Side:
    users: Dict[str, Tm1User] = field(default_factory=dict)
    read: List[str] = field(default_factory=list)  # databases read
    failed: Dict[str, str] = field(default_factory=dict)  # database -> error

    def pairs(self) -> Set[Tuple[str, str]]:
        return {pair for u in self.users.values() for pair in u.groups}


@dataclass
class PawUser:
    login: str
    name: Optional[str] = None
    state: Optional[str] = None
    groups: Set[str] = field(default_factory=set)  # PAW group names


@dataclass
class Difference:
    login: str
    #: "in sync", "groups differ", "only in TM1", "only in PAW", or "only in PAW
    #: (unverified)" when some TM1 databases could not be read
    status: str
    paw_state: Optional[str] = None
    instances: List[str] = field(default_factory=list)
    missing_groups: List[str] = field(default_factory=list)  # PAW should add
    extra_groups: List[str] = field(default_factory=list)  # PAW has, TM1 does not justify


def read_tm1(services: Mapping[str, Any], rules: SyncRules, on_error: Optional[Callable] = None) -> Tm1Side:
    """Users of the TM1 databases ``{name: TM1py TM1Service or a callable returning one}``.

    Disabled TM1 users count as absent. A database that cannot be read is listed in
    ``failed`` (and given to ``on_error(name, exception)``), never treated as empty.
    """
    side = Tm1Side()
    for name, service in services.items():
        try:
            tm1 = service() if callable(service) else service
            users = tm1.security.get_all_users()
        except Exception as e:  # noqa: BLE001 (any failure means "not read")
            side.failed[name] = f"{type(e).__name__}: {e}"[:300]
            if on_error:
                on_error(name, e)
            continue
        side.read.append(name)
        for user in users:
            if getattr(user, "enabled", None) is False:
                continue
            key = rules.login(user.name)
            if not key or key in rules.ignore_users:
                continue
            entry = side.users.setdefault(key, Tm1User(key))
            entry.names.add(user.name)
            entry.instances.add(name)
            entry.groups.update((name, g) for g in user.groups)
    return side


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


def compare(tm1: Tm1Side, paw: Dict[str, PawUser], rules: SyncRules) -> List[Difference]:
    """One row per user found on either side, sorted by login."""
    managed = rules.managed_paw_groups(tm1.pairs())
    gone = "only in PAW (unverified)" if tm1.failed else "only in PAW"
    rows = []
    for key in sorted(set(tm1.users) | set(paw)):
        t, p = tm1.users.get(key), paw.get(key)
        if t is None:
            rows.append(Difference(key, gone, p.state))
            continue
        if p is None:
            rows.append(Difference(key, "only in TM1", instances=sorted(t.instances)))
            continue
        should = {g.lower(): g for i, tg in t.groups for g in rules.paw_groups_for(i, tg)}
        has = {g.lower(): g for g in p.groups if g.lower() in managed}
        missing = sorted(should[g] for g in set(should) - set(has))
        extra = sorted(has[g] for g in set(has) - set(should))
        # a group TM1 does not justify may come from an unread database: do not call it extra
        if tm1.failed:
            extra = []
        status = "groups differ" if missing or extra else "in sync"
        rows.append(Difference(key, status, p.state, sorted(t.instances), missing, extra))
    return rows


@dataclass
class Suggestion:
    instance: str
    tm1_group: str
    paw_group: str
    shared: int  # users in both groups
    tm1_size: int
    paw_size: int

    @property
    def score(self) -> float:
        """Share of the TM1 group's members found in the PAW group (0 to 1)."""
        return self.shared / self.tm1_size if self.tm1_size else 0.0


def suggest_rules(
    tm1: Tm1Side, paw: Dict[str, PawUser], min_score: float = 0.6, min_shared: int = 2
) -> List[Suggestion]:
    """Draft TM1 -> PAW group rules from shared members, best first.

    For each (database, TM1 group), the PAW groups holding at least ``min_score`` of its
    members (and ``min_shared`` users) are proposed. A draft to review, not to apply.
    """
    tm1_members: Dict[Tuple[str, str], Set[str]] = {}
    for user in tm1.users.values():
        for pair in user.groups:
            if pair[1].lower() not in TM1_BUILTIN_GROUPS:
                tm1_members.setdefault(pair, set()).add(user.login)
    paw_members: Dict[str, Set[str]] = {}
    for user in paw.values():
        for group in user.groups:
            paw_members.setdefault(group, set()).add(user.login)
    found = []
    for (instance, tm1_group), members in tm1_members.items():
        for paw_group, holders in paw_members.items():
            shared = len(members & holders)
            suggestion = Suggestion(instance, tm1_group, paw_group, shared, len(members), len(holders))
            if shared >= min_shared and suggestion.score >= min_score:
                found.append(suggestion)
    return sorted(found, key=lambda s: (-s.score, -s.shared, s.instance, s.tm1_group))


def suggestions_to_rules(suggestions: Iterable[Suggestion]) -> Dict[str, Any]:
    """The rules file :meth:`SyncRules.from_dict` reads, from :func:`suggest_rules`."""
    rules = [
        {"tm1": s.tm1_group, "instance": s.instance, "paw": s.paw_group, "score": round(s.score, 2)}
        for s in suggestions
    ]
    return {"strip_domain": True, "ignore_users": [], "rules": rules}
