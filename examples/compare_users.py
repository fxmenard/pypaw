"""Compare PAW users and groups with one or more TM1 databases, TM1 being the reference.

Read only. Usage (OAuth login: the TM1 databases are reached through PAW):

    python examples/compare_users.py --tm1 Sales Finance --rules my_rules.json [--env ENV]

The rules file says how TM1 group names map to PAW group names (start from
examples/user_rules.example.json; user_rules.json at the repository root is git-ignored). Only PAW groups
the rules can produce are compared. Prints a summary and writes every row to
dumps/users_compare_<env>.csv:

  only in PAW    the user is in PAW but in none of the TM1 databases (or disabled there)
  only in TM1    the user is in TM1 but has no PAW account
  groups differ  missing_groups: PAW should add them; extra_groups: TM1 does not justify them
"""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

import envconfig
from connect import connect

from pypaw.usersync import SyncRules, compare, read_paw, read_tm1


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tm1", nargs="+", required=True, metavar="DATABASE", help="TM1 databases, as PAW names them")
    parser.add_argument("--rules", type=Path, required=True, help="JSON mapping of TM1 groups to PAW groups")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    rules = SyncRules.from_dict(json.loads(args.rules.read_text(encoding="utf-8")))
    paw = connect()
    print(f"Reading TM1: {', '.join(args.tm1)}")
    tm1_side = read_tm1([paw.tm1(db) for db in args.tm1], rules)
    managed = rules.managed_paw_groups(g for u in tm1_side.values() for g in u.groups)
    print(f"Reading PAW users and the members of {len(managed)} managed groups")
    paw_side = read_paw(paw, rules, group_names=managed)
    rows = compare(tm1_side, paw_side, rules)

    counts = Counter(r.status for r in rows)
    print(f"\n{len(tm1_side)} users in TM1, {len(paw_side)} in PAW")
    for status in ("in sync", "groups differ", "only in TM1", "only in PAW"):
        print(f"  {counts.get(status, 0):5}  {status}")
    known = {g.lower() for g in (x.name or "" for x in paw.groups.get_all())}
    absent = sorted(g for g in managed if g not in known)
    if absent:
        print(f"\nWARNING: {len(absent)} PAW groups named by the rules do not exist in PAW: {', '.join(absent)}")

    out = Path("dumps") / f"users_compare_{args.env or 'current'}.csv"
    out.parent.mkdir(exist_ok=True)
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
    paw.logout()


if __name__ == "__main__":
    main()
