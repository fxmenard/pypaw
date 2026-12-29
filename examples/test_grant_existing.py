"""Check, on an existing folder you cannot open, that pypaw can grant you access and put it back.

Usage (session login, PAW_USER):

    python examples/test_grant_existing.py "shared/A closed folder" --env ENV
    python examples/test_grant_existing.py --restore dumps/access_backup_test_<time>.json --env ENV

It creates, changes and deletes no asset. On the folder you give, it:

  1. checks that you lack Full control there, and stops otherwise;
  2. tries to list it, and reads one asset if it can (read only);
  3. asks for confirmation, saves the folder's permissions and inheritance setting to
     dumps/access_backup_test_<time>.json, then grants you Full control on that folder only;
  4. lists it again, reads one asset, and notes the permissions of its children;
  5. puts the saved permissions back (also after an error), reads them back and compares,
     checks the children kept theirs, and tries to list the folder again.

If the script is cut short, put the permissions back with --restore FILE. A production
environment (empty suffix in environments.json) is refused unless you pass --allow-prod.
"""

import argparse
import json
import time
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.access import TemporaryAccess, _same, restore_access
from pypaw.package import resolve_folder_id
from pypaw.permissions import Principals

DUMPS = Path("dumps")
results = []


def check(label, ok, detail=""):
    results.append((label, ok))
    print(f"  {'OK  ' if ok else 'FAIL'} {label}{(': ' + detail) if detail else ''}")


def try_list(paw, folder_id):
    try:
        return paw.content.get_children_by_id(folder_id), ""
    except PAWRestException as e:
        return None, f"HTTP {e.status_code}"


def try_read_one(paw, children, depth=0):
    """Read the first asset found, looking down to three levels of subfolders."""
    asset = next((c for c in children or [] if not c.is_folder), None)
    if asset is None:
        if depth < 3:
            for sub in [c for c in children or [] if c.is_folder]:
                found, _ = try_list(paw, sub.id)
                result = try_read_one(paw, found, depth + 1)
                if result != "no asset found":
                    return f"{sub.name}/ {result}"
        return "no asset found"
    try:
        paw.content.get_content(asset.id)
        return f"read OK ({asset.type})"
    except PAWRestException as e:
        return f"read refused ({asset.type}, HTTP {e.status_code})"


def children_permissions(paw, children):
    out = {}
    for child in children or []:
        try:
            out[child.id] = paw.content.get_permissions(child.id)
        except PAWRestException as e:
            out[child.id] = f"HTTP {e.status_code}"
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", nargs="?", help="an existing folder you cannot open")
    parser.add_argument("--env", required=True, help="environment named in environments.json")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    parser.add_argument("--allow-prod", action="store_true", help="accept a production environment")
    parser.add_argument("--restore", type=Path, metavar="FILE", help="put back permissions saved by a cut-short run")
    args = parser.parse_args()
    config = envconfig.load(args.config)
    if config["environments"][args.env].get("suffix", "") == "" and not args.allow_prod and not args.restore:
        raise SystemExit(f"{args.env} is a production environment: use a test one, or pass --allow-prod.")
    envconfig.use(config, args.env)

    paw = connect()
    if type(paw.rest.auth).__name__ != "SessionLogin":
        raise SystemExit("Writing permissions needs a session login: set PAW_USER.")
    if args.restore:
        failed = restore_access(paw, args.restore)
        print("All permissions put back." if not failed else f"Failed: {failed}")
        return
    if not args.folder:
        parser.error("give the folder, or --restore FILE")

    folder = args.folder.strip("/")
    folder_id = resolve_folder_id(paw, folder)
    if not folder_id:
        raise SystemExit("Give a folder below a top-level folder.")
    principals = Principals.load(paw)
    backup = DUMPS / f"access_backup_test_{time.strftime('%Y%m%d-%H%M%S')}.json"
    access = TemporaryAccess(paw, principals, backup)

    print("\n1. before")
    if access.has_full_control(folder_id):
        raise SystemExit("  You already hold Full control on this folder: pick one you cannot open. Nothing changed.")
    check("you lack Full control", True)
    original = paw.content.get_permissions(folder_id)
    children, why = try_list(paw, folder_id)
    before_count = len(children) if children is not None else None
    print(f"  listing: {'refused ' + why if children is None else f'{before_count} children visible'}")
    print(f"  {try_read_one(paw, children)}")

    answer = input(f"\nGrant yourself Full control on {folder!r}, then put it back? Type yes: ")
    if answer.strip().lower() != "yes":
        raise SystemExit("Cancelled, nothing changed.")

    print("\n2. with the grant")
    with access:
        try:
            access.ensure(folder_id, folder)
            check("grant accepted", True)
        except PAWRestException as e:
            check("grant accepted", False, f"HTTP {e.status_code}: {e.message[:200]}")
        else:
            for attempt in range(3):  # in case PAW caches what the user may see
                children, why = try_list(paw, folder_id)
                if children or attempt == 2:
                    break
                time.sleep(5)
            during_count = len(children) if children is not None else None
            check("you can list the folder", children is not None, why)
            print(f"  {during_count} children visible (before: {before_count})")
            print(f"  {try_read_one(paw, children)}")
            during = children_permissions(paw, children)
            print(f"  {len(during)} children; their permissions noted")
        print(f"\n3. putting back (saved in {backup})")
    check("folder permissions identical to before", _same(paw.content.get_permissions(folder_id), original))
    if "during" in locals():
        after = children_permissions(paw, children)
        check(
            "children kept their permissions", json.dumps(after, sort_keys=True) == json.dumps(during, sort_keys=True)
        )
    listed, why = try_list(paw, folder_id)
    after_count = len(listed) if listed is not None else None
    print(f"  listing after: {'refused ' + why if listed is None else f'{after_count} children visible'}")
    check("backup file removed (everything put back)", not backup.exists())

    if "during_count" in locals():
        gained = (during_count or 0) > (before_count or 0)
        if gained:
            print(
                f"\nCONCLUSIVE: the grant opened the folder ({before_count or 0} -> {during_count} visible children)."
            )
        elif not during_count:
            print("\nNOT CONCLUSIVE: no child was visible even with the grant (empty folder, or PAW hides them).")
        else:
            print("\nNOT CONCLUSIVE: you already saw as many children before the grant.")

    failed = [label for label, ok in results if not ok]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed" + (f"; failed: {failed}" if failed else ""))


if __name__ == "__main__":
    main()
