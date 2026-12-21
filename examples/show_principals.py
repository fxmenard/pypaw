"""Show how PAW describes users and groups, to match them with permission entries. Read only.

Usage (same environment variables as smoke_test.py):

    python examples/show_principals.py [--env ENV] [--find ID ...]

Prints the raw JSON of the first user and the first group of the user admin API, and,
for each --find id (as seen in show_permissions.py), the user or group it belongs to.
"""

import argparse
import json
from pathlib import Path

import envconfig
from connect import connect

from pypaw.permissions import Principals


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    parser.add_argument("--find", nargs="*", default=[], metavar="ID")
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    users, groups = paw.users.get_all(), paw.groups.get_all()
    print(f"{len(users)} users, {len(groups)} groups")
    for label, items in (("user", users), ("group", groups)):
        if items:
            print(f"\nFirst {label}, as PAW sends it:")
            print(json.dumps(items[0].raw, indent=1, ensure_ascii=False)[:1500])
    principals = Principals.load(paw)  # the ids asset permissions use
    for wanted in args.find:
        hits = [
            f"{kind} {principals.name(kind, wanted)}" for kind in ("user", "group") if principals.name(kind, wanted)
        ]
        print(f"\n{wanted}: {', '.join(hits) or 'not found'}")
        if not hits:
            matches = [i.raw for i in users + groups if wanted in json.dumps(i.raw)]
            print(
                f"    appears in {len(matches)} raw records" + (f": {json.dumps(matches[0])[:400]}" if matches else "")
            )
    paw.logout()


if __name__ == "__main__":
    main()
