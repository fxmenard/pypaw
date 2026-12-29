"""List the members of a group. Read only.

Usage (same environment variables as smoke_test.py):

    python examples/group_members.py "Some group" [--env ENV]

Prints the number of members and their logins, so a large group can be checked against
the PAW UI (PAW pages user lists, pypaw reads every page).
"""

import argparse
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
    match = next((g for g in paw.groups.get_all() if (g.name or "").lower() == args.group.lower()), None)
    if match is None:
        raise SystemExit(f"Group {args.group!r} not found")
    members = paw.groups.get_users(match.id)
    for user in sorted(members, key=lambda u: (u.login_id or "").lower()):
        print(f"  {user.login_id}  {user.name or ''}")
    print(f"\n{len(members)} members in {match.name}")
    paw.logout()


if __name__ == "__main__":
    main()
