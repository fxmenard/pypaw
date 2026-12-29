"""List the members of a group. Read only.

Usage (same environment variables as smoke_test.py):

    python examples/group_members.py "Some group" [--env ENV]

Prints the number of members and their logins, so a large group can be checked against
the PAW UI (PAW pages user lists, pypaw reads every page).
"""

import argparse
import difflib
from pathlib import Path

import envconfig
from connect import connect


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("group", help="group name")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    groups = paw.groups.get_all()
    match = next((g for g in groups if (g.name or "").strip().lower() == args.group.strip().lower()), None)
    if match is None:
        close = difflib.get_close_matches(args.group, [g.name or "" for g in groups], n=5, cutoff=0.5)
        print(f"Group {args.group!r} not found among {len(groups)} groups.")
        if close:
            print("Close names: " + ", ".join(repr(c) for c in close))
        if groups:
            print(f"Keys PAW gives for a group: {sorted(groups[0].raw)}")
        raise SystemExit(1)
    members = paw.groups.get_users(match.id)
    for user in sorted(members, key=lambda u: (u.login_id or "").lower()):
        print(f"  {user.login_id}  {user.name or ''}")
    print(f"\n{len(members)} members in {match.name}")
    paw.logout()


if __name__ == "__main__":
    main()
