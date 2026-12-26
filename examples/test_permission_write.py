"""Check that this PAW keeps the permissions pypaw writes, on a throwaway folder.

Usage (same environment variables as smoke_test.py):

    python examples/test_permission_write.py "shared/Some test folder" --group "Some group" [--env ENV]

It never touches an existing asset. It creates a new folder named
"pypaw permission test <time>" inside the folder you give (where you need Full control),
then on that new folder only:

  1. keeps inheritance and grants the group list/open (the web UI refuses this);
  2. cuts inheritance and grants you Full control and the group list/open;
  3. grants you Full control only, to see whether the group's entry is removed;
  4. restores inheritance with no explicit entries.

After each step it reads the permissions back and prints what PAW kept. The folder is
deleted at the end unless you pass --keep. Run it once per login mode (session, OAuth):
the endpoint pypaw uses is the one PAW's web UI uses, and it is not documented by IBM.
"""

import argparse
import time
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.package import resolve_folder_id
from pypaw.permissions import Principals

FULL = ["list", "open", "write", "manage", "secure"]


def show(paw, principals, asset_id, label):
    document = paw.content.get_permissions(asset_id) or {}
    print(f"  {label}: inherit={document.get('inherit')}")
    for entry in document.get("permissions", []):
        kind = "user" if "user" in entry else "group"
        name = principals.name(kind, entry[kind]) or entry[kind]
        print(f"    {kind} {name}: {', '.join(entry.get('permissions', []))}")
    return document


def step(paw, principals, asset_id, label, body):
    print(f"\n{label}")
    try:
        paw.content.set_permissions(asset_id, body)
        print("  OK: PAW kept every entry sent")
    except PAWRestException as e:
        print(f"  FAILED: HTTP {e.status_code}: {e.message[:300]}")
    return show(paw, principals, asset_id, "read back")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("parent", help="folder to create the throwaway folder in")
    parser.add_argument("--group", required=True, help="a group to grant list/open (by name)")
    parser.add_argument("--keep", action="store_true", help="do not delete the throwaway folder")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    print(f"Login mode: {type(paw.rest.auth).__name__}")
    principals = Principals.load(paw)
    me = paw.users.get_current()
    my_id = principals.user_id_for(me.id)
    group_id = principals.id("group", args.group)
    if not my_id:
        raise SystemExit("Cannot find your own id in /api/v1/content/users")
    if not group_id:
        raise SystemExit(f"Group {args.group!r} not found in /api/v1/content/groups")

    parent = args.parent.strip("/")
    name = f"pypaw permission test {time.strftime('%Y%m%d-%H%M%S')}"
    folder = paw.content.create_folder(name, parent, parent_id=resolve_folder_id(paw, parent))
    print(f"Created {parent}/{name} (id {folder.id})")
    show(paw, principals, folder.id, "before")

    try:
        me_full = {"user": my_id, "permissions": FULL}
        group_read = {"group": group_id, "permissions": ["list", "open"]}
        step(
            paw,
            principals,
            folder.id,
            "1. keep inheritance, add group",
            {"inherit": True, "permissions": [group_read]},
        )
        added = step(
            paw,
            principals,
            folder.id,
            "2. cut inheritance, you + group",
            {"inherit": False, "permissions": [me_full, group_read]},
        )
        after = step(paw, principals, folder.id, "3. you only", {"inherit": False, "permissions": [me_full]})

        def has_group(document):
            return any(e.get("group") == group_id for e in document.get("permissions", []))

        if not has_group(added):
            print("  (the group was never added, so removal cannot be judged)")
        elif has_group(after):
            print("  the group's entry was KEPT: omitted entries are not removed")
        else:
            print("  the group's entry was removed")
        step(paw, principals, folder.id, "4. inheritance back, no entries", {"inherit": True, "permissions": []})
    finally:
        if args.keep:
            print(f"\nKept {parent}/{name}")
        else:
            paw.content.delete(folder.id)
            print(f"\nDeleted {parent}/{name}")


if __name__ == "__main__":
    main()
