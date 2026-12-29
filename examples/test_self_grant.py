"""Check that a PAW administrator can grant themselves access to a closed folder through the API.

Usage (session login, PAW_USER; run it on a test environment):

    python examples/test_self_grant.py "shared/Some test folder" --group "Some group" --env DEV

It never touches an existing asset. Inside the folder you give (where you need Full
control) it creates "pypaw grant test <time>" with three throwaway folders:

    closed/                 inheritance cut, the group can list/open, you have no entry
    closed/own rights/      its own entries (the group list/open, you Full control)
    closed/inherits/        inherits from "closed"

Then:
  1. it closes "closed" and checks that you can no longer list it;
  2. it grants you Full control on "closed" (recursive=false), lists it again and checks
     that "own rights" and "inherits" kept their permissions;
  3. it puts back the exact permissions "closed" had, and compares;
  4. on "inherits", it cuts inheritance to grant you Full control, then restores
     inheritance, and compares.

Every step reads the permissions back. The throwaway folder is deleted at the end unless
you pass --keep. Writing permissions needs a session login.
"""

import argparse
import time
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.package import resolve_folder_id
from pypaw.permissions import SECURE, Principals, principals_of_current_user, rights_of

FULL = ["list", "open", "write", "manage", "secure"]
results = []


def normalized(document):
    """inherit flag and the non-empty entries, comparable."""
    document = document or {}
    entries = set()
    for entry in document.get("permissions", []):
        rights = frozenset(entry.get("permissions") or [])
        for kind in ("user", "group"):
            if kind in entry and rights:
                entries.add((kind, entry[kind], rights))
    return bool(document.get("inherit")), entries


def check(label, ok, detail=""):
    results.append((label, ok))
    print(f"  {'OK  ' if ok else 'FAIL'} {label}{(': ' + detail) if detail else ''}")


def can_list(paw, folder_id):
    try:
        paw.content.get_children_by_id(folder_id)
        return True, ""
    except PAWRestException as e:
        return False, f"HTTP {e.status_code}"


def read(paw, folder_id):
    try:
        return paw.content.get_permissions(folder_id)
    except PAWRestException as e:
        print(f"  reading permissions -> HTTP {e.status_code}")
        return None


def write(paw, folder_id, body, label):
    try:
        paw.content.set_permissions(folder_id, body)
        check(label, True)
        return True
    except PAWRestException as e:
        check(label, False, f"HTTP {e.status_code}: {e.message[:200]}")
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("parent", help="folder to create the throwaway folders in")
    parser.add_argument("--group", required=True, help="a group to grant list/open (by name)")
    parser.add_argument("--keep", action="store_true", help="do not delete the throwaway folders")
    parser.add_argument("--env", required=True, help="environment named in environments.json (use a test one)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    if type(paw.rest.auth).__name__ != "SessionLogin":
        raise SystemExit("Writing permissions needs a session login: set PAW_USER.")
    principals = Principals.load(paw)
    my_id = principals.user_id_for(paw.users.get_current().id)
    group_id = principals.id("group", args.group)
    mine = principals_of_current_user(paw, principals)
    if not my_id or mine is None:
        raise SystemExit("Cannot find your own id in /api/v1/content/users")
    if not group_id:
        raise SystemExit(f"Group {args.group!r} not found in /api/v1/content/groups")

    parent = args.parent.strip("/")
    top_name = f"pypaw grant test {time.strftime('%Y%m%d-%H%M%S')}"
    top = paw.content.create_folder(top_name, parent, parent_id=resolve_folder_id(paw, parent))
    closed = paw.content.create_folder("closed", f"{parent}/{top_name}", parent_id=top.id)
    own = paw.content.create_folder("own rights", f"{parent}/{top_name}/closed", parent_id=closed.id)
    inherits = paw.content.create_folder("inherits", f"{parent}/{top_name}/closed", parent_id=closed.id)
    print(f"Created {parent}/{top_name} with closed/, closed/own rights/, closed/inherits/")

    me_full = {"user": my_id, "permissions": FULL}
    group_read = {"group": group_id, "permissions": ["list", "open"]}
    try:
        print("\nSetup")
        write(paw, own.id, {"inherit": False, "permissions": [me_full, group_read]}, "own rights: own entries")
        own_before = normalized(read(paw, own.id))
        inherits_before = normalized(read(paw, inherits.id))

        print("\n1. close 'closed' (group list/open, no entry for you)")
        write(paw, closed.id, {"inherit": False, "permissions": [group_read]}, "closed: written")
        original = read(paw, closed.id)
        effective = paw.content.get_permissions(closed.id, effective=True)
        check("you have no Full control on 'closed'", SECURE not in rights_of(effective, mine))
        listed, why = can_list(paw, closed.id)
        check(
            "'closed' is really closed to you (listing refused)",
            not listed,
            "listing still allowed: you created it or belong to the group, so steps 2-3 prove less" if listed else why,
        )

        print("\n2. grant yourself Full control on 'closed'")
        granted = write(
            paw, closed.id, {"inherit": False, "permissions": [group_read, me_full]}, "closed: self-grant accepted"
        )
        if granted:
            listed, why = can_list(paw, closed.id)
            check("you can list 'closed'", listed, why)
            check("'own rights' kept its entries", normalized(read(paw, own.id)) == own_before)
            check("'inherits' still inherits", normalized(read(paw, inherits.id)) == inherits_before)

            print("\n3. put back the exact permissions of 'closed'")
            write(paw, closed.id, original, "closed: restore written")
            check("'closed' identical to before", normalized(read(paw, closed.id)) == normalized(original))
            listed, why = can_list(paw, closed.id)
            print(f"  listing 'closed' after restore: {'allowed' if listed else 'refused ' + why}")

            print("\n4. on 'inherits': cut inheritance to grant yourself, then restore inheritance")
            write(paw, closed.id, {"inherit": False, "permissions": [group_read, me_full]}, "closed: reopened")
            copied = sorted(normalized(paw.content.get_permissions(inherits.id, effective=True))[1])
            entries = [{k: i, "permissions": sorted(r)} for k, i, r in copied]
            entries = [e for e in entries if e.get("user") != my_id] + [me_full]
            write(paw, inherits.id, {"inherit": False, "permissions": entries}, "inherits: self-grant, cut")
            write(paw, inherits.id, {"inherit": True, "permissions": []}, "inherits: inheritance restored")
            check("'inherits' identical to before", normalized(read(paw, inherits.id)) == inherits_before)
    finally:
        print()
        if args.keep:
            print(f"Kept {parent}/{top_name}")
        else:
            try:
                paw.content.set_permissions(closed.id, {"inherit": True, "permissions": []})
                paw.content.delete(top.id)
                print(f"Deleted {parent}/{top_name}")
            except PAWRestException as e:
                print(f"Could not delete {parent}/{top_name} (HTTP {e.status_code}): delete it in the PAW UI.")

    failed = [label for label, ok in results if not ok]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed" + (f"; failed: {failed}" if failed else ""))


if __name__ == "__main__":
    main()
