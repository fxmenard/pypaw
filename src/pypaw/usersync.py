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

_SEPARATORS = re.compile(r"[_\- ]")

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
          "protected_groups": ["admin"],
          "rules": [
            {"tm1": "Planners", "paw": "Planning - Edit"},
            {"tm1": "Readers", "instance": "Sales", "paw": "Sales - View"},
            {"tm1_pattern": "^(.*)_Read$", "paw": "\\\\1 - View"}
          ]
        }

    ``paw`` may also be a list of PAW groups. ``protected_groups`` (regexes) names PAW
    groups the sync never compares nor changes, whatever the rules say: administrator
    groups kept by hand. ``strip_domain`` compares
    ``DOMAIN\\login`` and ``login@domain`` as ``login``.
    """

    rules: List[Rule] = field(default_factory=list)
    strip_domain: bool = True
    ignore_users: Set[str] = field(default_factory=set)
    #: regexes on PAW group names the sync never touches (admin groups kept by hand)
    protected_groups: List[str] = field(default_factory=list)

    def protected(self, paw_group: str) -> bool:
        return any(re.search(p, paw_group, re.IGNORECASE) for p in self.protected_groups)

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
        return cls(
            rules,
            bool(data.get("strip_domain", True)),
            {u.lower() for u in data.get("ignore_users") or []},
            list(data.get("protected_groups") or []),
        )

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
        return {g for g in managed if not self.protected(g)}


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
    last_login: Optional[str] = None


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


def tm1_services(paw: Any, databases: Optional[Iterable[str]] = None) -> Dict[str, Callable[[], Any]]:
    """``{database: callable}`` for :func:`read_tm1`, through ``paw.tm1`` (every database PAW lists by default).

    Each connection is opened only when read, so one unreachable database does not stop the others.
    """
    names = list(databases) if databases is not None else paw.databases.get_all_names()
    return {db: (lambda db=db: paw.tm1(db)) for db in names}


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
            users[key] = PawUser(key, user.name, user.state, last_login=user.last_login)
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
        should = {g.lower(): g for i, tg in t.groups for g in rules.paw_groups_for(i, tg) if g.lower() in managed}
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
class GroupFilter:
    """TM1 groups left out when drafting rules (never from the reference of who exists).

    ``exclude_instances``: regexes on database names (archives, sandboxes) whose groups
    should not shape rules; their users still count as present. ``personal``: leave out
    groups named after one user (``JDOE``, ``Collector_JDOE`` with that user among at
    most ``personal_max_members`` members): they say nothing about a role.
    """

    exclude_instances: List[str] = field(default_factory=list)
    personal: bool = True
    personal_max_members: int = 2
    personal_groups: List[Tuple[str, str]] = field(default_factory=list)  # filled by group_members
    excluded_groups: List[Tuple[str, str]] = field(default_factory=list)

    def instance_excluded(self, instance: str) -> bool:
        return any(re.search(p, instance, re.IGNORECASE) for p in self.exclude_instances)


def group_members(
    tm1: Tm1Side, known: Optional[Iterable[str]] = None, filt: Optional[GroupFilter] = None
) -> Dict[Tuple[str, str], Set[str]]:
    """``{(database, TM1 group): logins}`` used to draft rules: built-in groups out, and
    what ``filt`` excludes (recorded in it). ``known``: keep only these logins."""
    keep = set(known) if known is not None else None
    members: Dict[Tuple[str, str], Set[str]] = {}
    for user in tm1.users.values():
        for pair in user.groups:
            if pair[1].lower() not in TM1_BUILTIN_GROUPS:
                members.setdefault(pair, set()).add(user.login)
    if filt is None:
        filt = GroupFilter(personal=False)
    logins = set(tm1.users) | (keep or set())
    filt.personal_groups, filt.excluded_groups = [], []
    result = {}
    for pair, who in sorted(members.items()):
        if filt.instance_excluded(pair[0]):
            filt.excluded_groups.append(pair)
            continue
        name = pair[1].strip().lower()
        last = _SEPARATORS.split(name)[-1]
        if filt.personal and (
            name in logins or (last in logins and last in who and len(who) <= filt.personal_max_members)
        ):
            filt.personal_groups.append(pair)
            continue
        who = who & keep if keep is not None else who
        if who:
            result[pair] = who
    return result


@dataclass
class Suggestion:
    instance: str
    tm1_group: str
    paw_group: str
    shared: int  # users in both groups
    tm1_size: int
    paw_size: int
    population: int = 0  # PAW users compared

    @property
    def score(self) -> float:
        """Share of the TM1 group's members found in the PAW group (0 to 1)."""
        return self.shared / self.tm1_size if self.tm1_size else 0.0

    @property
    def lift(self) -> float:
        """How much likelier a member of the TM1 group is to be in the PAW group than
        anyone else: 1 means no link (a PAW group almost everyone is in scores high for
        every TM1 group, but its lift stays near 1)."""
        base = self.paw_size / self.population if self.population else 0.0
        return self.score / base if base else 0.0


@dataclass
class Suggestions:
    rules: List[Suggestion] = field(default_factory=list)  # best first
    too_small: List[Tuple[str, str, int]] = field(default_factory=list)  # (database, group, members)
    broad_groups: List[Tuple[str, int]] = field(default_factory=list)  # PAW groups most users are in


def suggest_rules(
    tm1: Tm1Side,
    paw: Dict[str, PawUser],
    min_score: float = 0.8,
    min_lift: float = 2.0,
    min_size: int = 3,
    broad_share: float = 0.5,
    filt: Optional[GroupFilter] = None,
) -> Suggestions:
    """Draft TM1 -> PAW group rules from shared members. A draft to review, not to apply.

    A PAW group is proposed for a (database, TM1 group) when it holds at least
    ``min_score`` of the TM1 group's members and is at least ``min_lift`` times likelier
    to hold them than anyone else. PAW groups holding more than ``broad_share`` of all
    users are left out (they match everything) and listed in ``broad_groups``. TM1
    groups under ``min_size`` members are listed in ``too_small`` instead: with so few
    people any overlap may be chance.
    """
    # only users both sides know say anything about the mapping
    tm1_members = group_members(tm1, paw, filt)
    paw_members: Dict[str, Set[str]] = {}
    for user in paw.values():
        for group in user.groups:
            paw_members.setdefault(group, set()).add(user.login)
    population = len(paw)
    result = Suggestions()
    broad = {g for g, m in paw_members.items() if population and len(m) / population > broad_share}
    result.broad_groups = sorted(((g, len(paw_members[g])) for g in broad), key=lambda x: -x[1])
    for (instance, tm1_group), members in sorted(tm1_members.items()):
        if len(members) < min_size:
            result.too_small.append((instance, tm1_group, len(members)))
            continue
        for paw_group, holders in paw_members.items():
            if paw_group in broad:
                continue
            s = Suggestion(
                instance, tm1_group, paw_group, len(members & holders), len(members), len(holders), population
            )
            if s.score >= min_score and s.lift >= min_lift:
                result.rules.append(s)
    result.rules.sort(key=lambda s: (-s.score, -s.lift, s.instance, s.tm1_group))
    return result


_SCOPE_SPLIT = re.compile(r"^(.*?[_\- ])([^_\- ]+)$")


def group_patterns(suggestions: Iterable[Suggestion], min_groups: int = 3) -> List[Dict[str, Any]]:
    """Fold TM1 groups that differ only by their last word (a scope: ``X_EMEA``,
    ``X_APAC``) and give the same PAW group into one pattern rule ``^X_.*$``."""
    folds: Dict[Tuple[str, str], Set[str]] = {}
    for s in suggestions:
        match = _SCOPE_SPLIT.match(s.tm1_group)
        if match:
            folds.setdefault((match.group(1), s.paw_group), set()).add(s.tm1_group)
    patterns = []
    for (prefix, paw_group), groups in sorted(folds.items()):
        if len(groups) >= min_groups:
            patterns.append({"tm1_pattern": f"^{re.escape(prefix)}.*$", "paw": paw_group, "covers": sorted(groups)})
    return patterns


def suggestions_to_rules(suggestions: "Suggestions | Iterable[Suggestion]") -> Dict[str, Any]:
    """The rules file :meth:`SyncRules.from_dict` reads, from :func:`suggest_rules`.

    Extra keys (score, lift, sizes, covers) are there to help the review; the reader
    ignores them. ``patterns`` holds candidate pattern rules: move the ones you accept
    into ``rules`` and drop the exact rules they cover.
    """
    found = suggestions.rules if isinstance(suggestions, Suggestions) else list(suggestions)
    rules = [
        {
            "tm1": s.tm1_group,
            "instance": s.instance,
            "paw": s.paw_group,
            "score": round(s.score, 2),
            "lift": round(s.lift, 1),
            "shared": s.shared,
            "tm1_size": s.tm1_size,
            "paw_size": s.paw_size,
        }
        for s in found
    ]
    draft: Dict[str, Any] = {
        "strip_domain": True,
        "ignore_users": [],
        "rules": rules,
        "patterns": group_patterns(found),
    }
    if isinstance(suggestions, Suggestions):
        draft["broad_paw_groups"] = [{"paw": g, "members": n} for g, n in suggestions.broad_groups]
        draft["too_small"] = [{"instance": i, "tm1": g, "members": n} for i, g, n in suggestions.too_small]
    return draft


@dataclass
class Explanation:
    """How well TM1 groups reproduce one PAW group's members."""

    paw_group: str
    members: int
    terms: List[Tuple[str, str]] = field(default_factory=list)  # (database, TM1 group), in pick order
    covered: Set[str] = field(default_factory=set)  # members explained by the terms
    missing: Set[str] = field(default_factory=set)  # members no term explains
    extra: Set[str] = field(default_factory=set)  # term members not in the PAW group

    @property
    def coverage(self) -> float:
        return len(self.covered) / self.members if self.members else 0.0


def explain_paw_groups(
    tm1: Tm1Side,
    paw: Dict[str, PawUser],
    min_precision: float = 0.8,
    max_terms: int = 10,
    min_gain: int = 1,
    filt: Optional[GroupFilter] = None,
) -> List[Explanation]:
    """For each PAW group, the few TM1 groups whose union best reproduces its members.

    A TM1 group is a candidate when at least ``min_precision`` of its members (known to
    PAW) are in the PAW group. Candidates are then picked greedily, each time the one
    adding the most members not yet covered, until no candidate adds ``min_gain``
    members or ``max_terms`` are picked. One row per PAW group, worst coverage first:
    groups TM1 explains poorly are where the mapping needs a human.
    """
    tm1_members = group_members(tm1, paw, filt)
    paw_members: Dict[str, Set[str]] = {}
    for user in paw.values():
        for group in user.groups:
            paw_members.setdefault(group, set()).add(user.login)
    rows = []
    for paw_group, members in sorted(paw_members.items()):
        candidates = {pair: m for pair, m in tm1_members.items() if m and len(m & members) / len(m) >= min_precision}
        row = Explanation(paw_group, len(members))
        covered: Set[str] = set()
        union: Set[str] = set()
        while len(row.terms) < max_terms and candidates:
            pair, m = max(candidates.items(), key=lambda kv: (len(kv[1] & members - covered), -len(kv[1] - members)))
            if len(m & members - covered) < min_gain:
                break
            row.terms.append(pair)
            covered |= m & members
            union |= m
            del candidates[pair]
        row.covered, row.missing, row.extra = covered, members - covered, union - members
        rows.append(row)
    return sorted(rows, key=lambda r: (r.coverage, -r.members))


def explanations_to_rules(rows: Iterable[Explanation], min_coverage: float = 0.0) -> Dict[str, Any]:
    """A rules file from :func:`explain_paw_groups`, one exact rule per picked term."""
    rules = []
    for row in rows:
        if row.coverage < min_coverage:
            continue
        for instance, group in row.terms:
            rules.append({"tm1": group, "instance": instance, "paw": row.paw_group})
    return {"strip_domain": True, "ignore_users": [], "rules": rules}


def save_snapshot(tm1: Tm1Side, paw: Dict[str, PawUser], path: Any) -> None:
    """Keep what was read (logins and group names) in a JSON file, to try rules again
    without reading every database. It holds user logins: keep it out of git."""
    import json
    from pathlib import Path

    data = {
        "tm1": {
            "read": tm1.read,
            "failed": tm1.failed,
            "users": {
                k: {"names": sorted(u.names), "instances": sorted(u.instances), "groups": sorted(u.groups)}
                for k, u in tm1.users.items()
            },
        },
        "paw": {
            k: {"name": u.name, "state": u.state, "groups": sorted(u.groups), "last_login": u.last_login}
            for k, u in paw.items()
        },
    }
    Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def load_snapshot(path: Any) -> Tuple[Tm1Side, Dict[str, PawUser]]:
    import json
    from pathlib import Path

    data = json.loads(Path(path).read_text(encoding="utf-8"))
    side = Tm1Side(read=data["tm1"]["read"], failed=data["tm1"]["failed"])
    for key, u in data["tm1"]["users"].items():
        side.users[key] = Tm1User(key, set(u["names"]), {tuple(g) for g in u["groups"]}, set(u["instances"]))
    paw = {k: PawUser(k, u["name"], u["state"], set(u["groups"]), u.get("last_login")) for k, u in data["paw"].items()}
    return side, paw


@dataclass
class Family:
    """TM1 groups sharing a name prefix (a role) and differing by the rest (a scope)."""

    prefix: str  # as written in the first group seen, separator included
    groups: Set[Tuple[str, str]] = field(default_factory=set)  # (database, TM1 group)
    members: Set[str] = field(default_factory=set)  # logins, when users were read
    best_paw_group: Optional[str] = None  # existing PAW group closest to the members
    best_overlap: float = 0.0  # Jaccard index between the members and that group

    @property
    def scopes(self) -> List[str]:
        return sorted({g[len(self.prefix) :] for _, g in self.groups})

    @property
    def scope_only(self) -> bool:
        """A one-word, upper-case prefix (GEO_, BRAND_) usually names a data scope, not a
        role; a word like ``Collector_`` stays a role. A guess for the review."""
        tokens = [t for t in _SEPARATORS.split(self.prefix) if t]
        return len(tokens) <= 1 and (not tokens or tokens[0].isupper() or tokens[0].isdigit())

    def rule(self, paw_group: Optional[str] = None) -> Dict[str, Any]:
        return {"tm1_pattern": f"^{re.escape(self.prefix)}.+$", "paw": paw_group or self.suggested_name}

    @property
    def suggested_name(self) -> str:
        return " ".join(t for t in _SEPARATORS.split(self.prefix) if t)


def role_families(
    tm1: Tm1Side,
    paw: Optional[Dict[str, PawUser]] = None,
    min_groups: int = 3,
    filt: Optional[GroupFilter] = None,
) -> Tuple[List[Family], List[Tuple[str, str]]]:
    """Group TM1 group names by prefix: ``FIN_Report_EMEA``, ``FIN_Report_APAC``, ... give
    the family ``FIN_Report_`` (the role) with scopes EMEA, APAC. Names are compared
    case-insensitively; a name joins the longest prefix (cut at ``_``, ``-`` or space)
    shared by at least ``min_groups`` names. Returns the families, largest first, and
    the groups in no family. With ``paw``, each family also gets the existing PAW group
    whose members are closest to its own (to reuse rather than create).
    """
    members = group_members(tm1, None, filt)
    names: Dict[str, Set[Tuple[str, str]]] = {}
    for pair in members:
        names.setdefault(pair[1], set()).add(pair)

    def prefixes(name: str) -> List[str]:
        cuts = [m.end() for m in _SEPARATORS.finditer(name) if m.end() < len(name)]
        # a prefix needs a word in it: "_", "-" alone are no role
        return [name[:c] for c in reversed(cuts) if any(ch.isalnum() for ch in name[:c])]  # longest first

    counts: Dict[str, int] = {}
    for name in names:
        for p in prefixes(name):
            counts[p.lower()] = counts.get(p.lower(), 0) + 1
    families: Dict[str, Family] = {}
    alone: List[Tuple[str, str]] = []
    for name, pairs in sorted(names.items()):
        chosen = next((p for p in prefixes(name) if counts[p.lower()] >= min_groups), None)
        if chosen is None:
            alone.extend(sorted(pairs))
            continue
        family = families.setdefault(chosen.lower(), Family(chosen))
        family.groups.update(pairs)
        for pair in pairs:
            family.members |= members[pair]
    if paw:
        paw_members: Dict[str, Set[str]] = {}
        for user in paw.values():
            for group in user.groups:
                paw_members.setdefault(group, set()).add(user.login)
        for family in families.values():
            known = {m for m in family.members if m in paw}
            for group, holders in paw_members.items():
                overlap = len(known & holders) / len(known | holders) if known | holders else 0.0
                if overlap > family.best_overlap:
                    family.best_paw_group, family.best_overlap = group, overlap
    return sorted(families.values(), key=lambda f: (-len(f.groups), f.prefix.lower())), alone


def families_to_rules(families: Iterable[Family], reuse_overlap: float = 0.7) -> Dict[str, Any]:
    """A rules draft, one pattern rule per family. A family reuses its closest existing
    PAW group when their members overlap by ``reuse_overlap`` (Jaccard), otherwise it
    proposes a new group name, marked ``"new": true``. Scope-only families are listed
    apart, without a rule."""
    rules, scope_only = [], []
    for f in families:
        if f.scope_only:
            scope_only.append({"prefix": f.prefix, "groups": len(f.groups), "scopes": f.scopes[:20]})
            continue
        reuse = f.best_paw_group if f.best_paw_group and f.best_overlap >= reuse_overlap else None
        rule = f.rule(reuse)
        rule.update(groups=len(f.groups), members=len(f.members), scopes=f.scopes[:20])
        if reuse:
            rule["overlap"] = round(f.best_overlap, 2)
        else:
            rule["new"] = True
            if f.best_paw_group:
                rule["closest_existing"] = {"paw": f.best_paw_group, "overlap": round(f.best_overlap, 2)}
        rules.append(rule)
    return {"strip_domain": True, "ignore_users": [], "rules": rules, "scope_only": scope_only}
