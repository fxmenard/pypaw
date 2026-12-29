"""Compare PAW users and groups with TM1 databases, TM1 being the reference. Read only.

Usage (OAuth login: the TM1 databases are reached through PAW):

    python examples/compare_users.py --all-tm1 --rules user_rules.json [--env ENV]
    python examples/compare_users.py --tm1 Sales Finance --rules user_rules.json
    python examples/compare_users.py --all-tm1 --explain     # per PAW group, the TM1 groups behind it
    python examples/compare_users.py --snapshot dumps/users_snapshot_ENV.json --explain   # no re-reading

The reference is the union of the TM1 databases read: a user declared in one of them
only is not "gone". A database that cannot be read is reported, and nobody is then
classed as gone or as holding an unjustified group ("unverified").

The rules file maps TM1 groups to PAW groups (start from
examples/user_rules.example.json; user_rules.json at the repository root is
git-ignored). Rules are cumulative: several TM1 groups, from one or several databases,
can give the same PAW group, and one TM1 group can give several. Only PAW groups the
rules name are compared. Every row goes to dumps/users_compare_<env>.csv:

  only in PAW    in PAW but in none of the TM1 databases (or disabled there)
  only in TM1    in TM1 but no PAW account
  groups differ  missing_groups: PAW should add them; extra_groups: TM1 does not justify them

--suggest writes dumps/user_rules_draft_<env>.json: for each TM1 group, the PAW groups
holding most of its members (score: share of the TM1 group found in the PAW group) and
far more often than other users (lift). PAW groups most users are in, and TM1 groups
too small to judge, are listed apart; "patterns" proposes one rule for TM1 groups that
differ only by a scope (X_EMEA, X_APAC -> ^X_.*$). Review it, then use it as --rules.

--families folds TM1 groups that share a prefix (a role: FIN_Report_EMEA, FIN_Report_APAC
-> FIN_Report_) into one pattern rule towards a global PAW group: an existing one whose
members match (reuse), otherwise a new name to choose (marked "new"). One-word upper-case
prefixes (GEO_, BRAND_) usually name a data scope and are listed apart. It writes
dumps/user_rules_families_<env>.json.

--explain starts from the PAW groups instead: for each, the few TM1 groups whose union
best reproduces its members, with the share covered, the members left unexplained and
the extra people those TM1 groups would add. It writes dumps/paw_groups_explained_<env>.csv
and a rules draft dumps/user_rules_explained_<env>.json.

Every run that reads TM1 and PAW saves dumps/users_snapshot_<env>.json (logins and
group names; dumps/ is git-ignored); --snapshot reuses it without reading again.
"""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

import envconfig
from connect import connect

from pypaw.usersync import (
    GroupFilter,
    SyncRules,
    compare,
    explain_paw_groups,
    explanations_to_rules,
    families_to_rules,
    load_snapshot,
    read_paw,
    read_tm1,
    role_families,
    save_snapshot,
    suggest_rules,
    suggestions_to_rules,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--snapshot", type=Path, help="reuse what an earlier run saved instead of reading TM1 and PAW")
    which.add_argument("--tm1", nargs="+", metavar="DATABASE", help="TM1 databases, as PAW names them")
    which.add_argument("--all-tm1", action="store_true", help="every TM1 database this PAW lists")
    parser.add_argument("--rules", type=Path, help="JSON mapping of TM1 groups to PAW groups")
    parser.add_argument("--suggest", action="store_true", help="draft rules from members shared by groups")
    parser.add_argument("--explain", action="store_true", help="per PAW group, the TM1 groups that reproduce it")
    parser.add_argument(
        "--families", action="store_true", help="fold TM1 groups into roles and draft global PAW groups"
    )
    parser.add_argument(
        "--exclude-instances",
        nargs="+",
        default=[],
        metavar="REGEX",
        help="databases whose groups must not shape rules (their users still count), e.g. archive",
    )
    parser.add_argument("--keep-personal", action="store_true", help="keep groups named after one user")
    parser.add_argument("--min-score", type=float, default=0.8, help="for --suggest (default 0.8)")
    parser.add_argument("--min-lift", type=float, default=2.0, help="for --suggest (default 2)")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if not (args.rules or args.suggest or args.explain or args.families):
        parser.error("give --rules, or --families / --explain / --suggest to draft them")
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    rules = SyncRules.from_dict(json.loads(args.rules.read_text(encoding="utf-8"))) if args.rules else SyncRules()
    env = args.env or "current"
    Path("dumps").mkdir(exist_ok=True)
    snapshot = Path("dumps") / f"users_snapshot_{env}.json"
    paw = None
    if args.snapshot:
        tm1_side, paw_all = load_snapshot(args.snapshot)
        print(f"Loaded {args.snapshot}: {len(tm1_side.users)} TM1 users, {len(paw_all)} PAW users")
    else:
        paw = connect()
        names = paw.databases.get_all_names() if args.all_tm1 else args.tm1
        print(f"Reading {len(names)} TM1 databases")
        tm1_side = read_tm1(
            {db: (lambda db=db: paw.tm1(db)) for db in names},
            rules,
            on_error=lambda db, e: print(f"  cannot read {db}: {type(e).__name__}"),
        )
        print(f"  read {len(tm1_side.read)}, failed {len(tm1_side.failed)}")
        print("Reading PAW users and the members of every group")
        paw_all = read_paw(paw, rules)
        save_snapshot(tm1_side, paw_all, snapshot)
        print(f"Saved {snapshot} (reuse it with --snapshot; it holds logins, keep it private)")

    filt = GroupFilter(exclude_instances=args.exclude_instances, personal=not args.keep_personal)

    if args.explain:
        rows = explain_paw_groups(tm1_side, paw_all, filt=filt)
        out = Path("dumps") / f"paw_groups_explained_{env}.csv"
        with out.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["paw_group", "members", "coverage", "covered", "missing", "extra", "tm1_groups"])
            for r in rows:
                terms = "; ".join(f"{i}:{g}" for i, g in r.terms)
                writer.writerow(
                    [r.paw_group, r.members, f"{r.coverage:.0%}", len(r.covered), len(r.missing), len(r.extra), terms]
                )
        draft = Path("dumps") / f"user_rules_explained_{env}.json"
        draft.write_text(json.dumps(explanations_to_rules(rows), indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"\n{'members':>8} {'covered':>8} {'extra':>6} {'groups':>6}  PAW group")
        for r in sorted(rows, key=lambda r: -r.members):
            print(f"{r.members:8} {r.coverage:8.0%} {len(r.extra):6} {len(r.terms):6}  {r.paw_group}")
        print(f"\nDetails: {out}\nRules: {draft}")

    if args.families:
        families, alone = role_families(tm1_side, paw_all, filt=filt)
        draft = families_to_rules(families)
        draft["personal_groups"] = [f"{i}:{g}" for i, g in filt.personal_groups]
        draft["excluded_groups"] = len(filt.excluded_groups)
        out = Path("dumps") / f"user_rules_families_{env}.json"
        out.write_text(json.dumps(draft, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"\n{len(families)} families of TM1 groups, {len(alone)} groups in none")
        print(f"Left out: {len(filt.personal_groups)} personal groups, {len(filt.excluded_groups)} from excluded DBs")
        print(f"{'groups':>6} {'users':>6}  {'kind':10} {'prefix':30} PAW group")
        for f in families:
            if f.scope_only:
                kind, target = "scope?", ""
            elif f.best_paw_group and f.best_overlap >= 0.7:
                kind, target = "reuse", f"{f.best_paw_group} ({f.best_overlap:.0%})"
            else:
                closest = f" (closest: {f.best_paw_group} {f.best_overlap:.0%})" if f.best_paw_group else ""
                kind, target = "new", f.suggested_name + closest
            print(f"{len(f.groups):6} {len(f.members):6}  {kind:10} {f.prefix:30} {target}")
        print(f"\nDraft: {out}  (rename the new groups, drop what is not a role)")

    if args.suggest:
        found = suggest_rules(tm1_side, paw_all, min_score=args.min_score, min_lift=args.min_lift, filt=filt)
        draft = suggestions_to_rules(found)
        out = Path("dumps") / f"user_rules_draft_{env}.json"
        out.write_text(json.dumps(draft, indent=1, ensure_ascii=False), encoding="utf-8")
        mapped = {(s.instance, s.tm1_group) for s in found.rules}
        print(f"\n{len(found.rules)} rules drafted for {len(mapped)} TM1 groups")
        print(f"{len(draft['patterns'])} candidate pattern rules (groups differing only by their last word)")
        if found.broad_groups:
            print(f"{len(found.broad_groups)} PAW groups left out, most users are in them:")
            for name, members in found.broad_groups:
                print(f"  {members:6}  {name}")
        print(f"{len(found.too_small)} TM1 groups too small to judge (listed in the draft)")
        print(f"Draft: {out}")
    if not args.rules:
        if paw:
            paw.logout()
        return

    managed = rules.managed_paw_groups(tm1_side.pairs())
    paw_side = {
        k: type(u)(u.login, u.name, u.state, {g for g in u.groups if g.lower() in managed}) for k, u in paw_all.items()
    }
    rows = compare(tm1_side, paw_side, rules)

    counts = Counter(r.status for r in rows)
    print(f"\n{len(tm1_side.users)} users in TM1, {len(paw_side)} in PAW")
    for status, count in sorted(counts.items()):
        print(f"  {count:5}  {status}")
    if tm1_side.failed:
        print(f"\nWARNING: {len(tm1_side.failed)} TM1 databases could not be read; departures and extra groups")
        print("are not judged. Unreadable: " + ", ".join(sorted(tm1_side.failed)))
    known = {g.lower() for u in paw_all.values() for g in u.groups}
    absent = sorted(g for g in managed if g not in known)
    if absent:
        print(f"\nWARNING: {len(absent)} PAW groups named by the rules do not exist in PAW: {', '.join(absent)}")

    out = Path("dumps") / f"users_compare_{env}.csv"
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["login", "status", "paw_state", "tm1_instances", "missing_groups", "extra_groups"])
        for r in rows:
            writer.writerow(
                [
                    r.login,
                    r.status,
                    r.paw_state or "",
                    " ".join(r.instances),
                    "; ".join(r.missing_groups),
                    "; ".join(r.extra_groups),
                ]
            )
    print(f"\nDetails: {out}")
    if paw:
        paw.logout()


if __name__ == "__main__":
    main()
