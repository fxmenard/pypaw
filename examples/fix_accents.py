"""Repair garbled accents in PAW user names ('FranÃ§ois' -> 'François').

Usage (same environment variables as smoke_test.py):

    python examples/fix_accents.py                      # dry run: list what would change, write nothing
    python examples/fix_accents.py --only jdoe          # dry run limited to one login
    python examples/fix_accents.py --apply --only jdoe  # fix one user first, to check the result in PAW
    python examples/fix_accents.py --apply              # fix every affected user
    python examples/fix_accents.py --restore dumps/fix_accents_20261216-181500.json

--apply saves the current values of every user it will change to dumps/ BEFORE writing,
asks for confirmation, then writes only the fields that change. --restore puts the
saved values back exactly as they were.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.text import fix_mojibake

FIELDS = ("displayName", "firstName", "lastName")
DUMPS = Path("dumps")


def planned_changes(users, only=None):
    """[(user, {field: (old, new)})] for every user with at least one garbled field."""
    plan = []
    for user in users:
        if only and (user.login_id or "").lower() not in only:
            continue
        changes = {}
        for field in FIELDS:
            old = user.raw.get(field)
            if isinstance(old, str):
                new = fix_mojibake(old)
                if new != old:
                    changes[field] = (old, new)
        if changes:
            plan.append((user, changes))
    return plan


def confirm(question):
    return input(f"{question} [y/N] ").strip().lower() == "y"


def write(paw, plan_items, label):
    ok = failed = 0
    for user_id, login, values in plan_items:
        try:
            paw.users.update(user_id, **values)
            ok += 1
        except PAWRestException as e:
            failed += 1
            print(f"  FAILED {login}: HTTP {e.status_code} {e.message[:150]}")
    print(f"{label}: {ok} users updated, {failed} failed")


def run_fix(paw, args):
    only = {login.lower() for login in args.only} if args.only else None
    plan = planned_changes(paw.users.get_all(), only)
    print(f"{len(plan)} users with garbled names")
    for user, changes in plan:
        for field, (old, new) in changes.items():
            print(f"  {user.login_id:<12} {field:<12} {old!r} -> {new!r}")

    if not args.apply:
        print("\nDry run: nothing written. Add --apply to write these changes.")
        return
    if not plan:
        return

    DUMPS.mkdir(exist_ok=True)
    backup = DUMPS / f"fix_accents_{time.strftime('%Y%m%d-%H%M%S')}.json"
    saved = [{"id": u.id, "loginId": u.login_id, **{f: u.raw.get(f) for f in changes}} for u, changes in plan]
    backup.write_text(json.dumps(saved, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nCurrent values of these {len(plan)} users saved to {backup}")

    if not confirm(f"Write the fixes for {len(plan)} users to PAW?"):
        sys.exit("Cancelled, nothing written.")
    items = [(u.id, u.login_id, {f: new for f, (_, new) in changes.items()}) for u, changes in plan]
    write(paw, items, "Fix")
    print(f"To undo: python examples/fix_accents.py --restore {backup}")


def run_restore(paw, path):
    saved = json.loads(Path(path).read_text(encoding="utf-8"))
    print(f"{len(saved)} users to restore from {path}")
    if not confirm("Put these saved values back in PAW, exactly as they were?"):
        sys.exit("Cancelled, nothing written.")
    items = [(s["id"], s.get("loginId"), {f: s[f] for f in FIELDS if f in s}) for s in saved]
    write(paw, items, "Restore")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write the fixes (default: dry run)")
    parser.add_argument("--only", nargs="+", metavar="LOGIN", help="limit to these logins")
    parser.add_argument("--restore", metavar="BACKUP", help="restore values saved by an earlier --apply")
    envconfig.add_arguments(parser)
    args = parser.parse_args()

    paw = connect()
    try:
        if args.restore:
            run_restore(paw, args.restore)
        else:
            run_fix(paw, args)
    finally:
        paw.logout()


if __name__ == "__main__":
    main()
