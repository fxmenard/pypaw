"""Trace, step by step, a permission write on a new subfolder of a folder closed to you.

Usage (session login, PAW_USER; a throwaway folder only):

    python examples/probe_import_permissions.py "shared/A test folder" --group "Some group" --env ENV

It reproduces what package_import.py --grant-access does, with a read-back after every
step: grant you Full control on the folder, create a subfolder "pypaw probe <time>",
write the group's list/open on it with inheritance cut, put the folder's permissions
back, read the subfolder again, then delete the subfolder (granting and restoring once
more). Nothing else is touched. The raw answers are saved to dumps/probe_<time>.json.
"""

import argparse
import json
import time
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.access import TemporaryAccess
from pypaw.package import resolve_folder_id
from pypaw.permissions import Principals

log = {}


def show(paw, principals, asset_id, label):
    try:
        document = paw.content.get_permissions(asset_id) or {}
    except PAWRestException as e:
        print(f"  [{label}] read refused: HTTP {e.status_code}")
        return None
    log[label] = document
    granted = [e for e in document.get("permissions", []) if e.get("permissions")]
    names = []
    for entry in granted:
        kind = "user" if "user" in entry else "group"
        names.append(f"{kind}:{principals.name(kind, entry[kind]) or entry[kind]}={','.join(entry['permissions'])}")
    print(f"  [{label}] inherit={document.get('inherit')} {names or '(no own right)'}")
    return document


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", help="a throwaway folder closed to you")
    parser.add_argument("--group", required=True)
    parser.add_argument("--env", required=True)
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    config = envconfig.load(args.config)
    if config["environments"][args.env].get("suffix", "") == "":
        raise SystemExit("Refused on a production environment.")
    envconfig.use(config, args.env)

    paw = connect()
    if type(paw.rest.auth).__name__ != "SessionLogin":
        raise SystemExit("Needs a session login: set PAW_USER.")
    principals = Principals.load(paw)
    group_id = principals.id("group", args.group)
    if not group_id:
        raise SystemExit(f"Group {args.group!r} not found")
    folder = args.folder.strip("/")
    folder_id = resolve_folder_id(paw, folder)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = f"pypaw probe {stamp}"
    wanted = {"inherit": False, "permissions": [{"group": group_id, "permissions": ["list", "open"]}]}

    print("1. folder before")
    show(paw, principals, folder_id, "folder before")
    sub = None
    with TemporaryAccess(paw, principals, Path("dumps") / f"access_backup_probe_{stamp}.json", log=print) as access:
        print("2. grant on the folder")
        access.ensure(folder_id, folder)
        show(paw, principals, folder_id, "folder granted")
        print("3. create the subfolder")
        sub = paw.content.create_folder(name, folder, parent_id=folder_id)
        print(f"  created id={sub.id!r} raw={json.dumps(sub.raw)[:300]}")
        listed = [c for c in paw.content.get_children_by_id(folder_id) if c.name == name]
        print(f"  listed id={[c.id for c in listed]}")
        sub_id = listed[0].id if listed else sub.id
        show(paw, principals, sub_id, "sub after create")
        print("4. write the group's rights on the subfolder")
        try:
            paw.content.set_permissions(sub_id, wanted)
            print("  set_permissions: kept as sent")
        except PAWRestException as e:
            print(f"  set_permissions FAILED: HTTP {e.status_code}: {e.message[:300]}")
        show(paw, principals, sub_id, "sub after write")
        time.sleep(5)
        show(paw, principals, sub_id, "sub 5 s later")
        print("5. put the folder's permissions back")
    show(paw, principals, folder_id, "folder restored")
    show(paw, principals, sub_id, "sub after folder restored")

    print("6. clean up")
    with TemporaryAccess(
        paw, principals, Path("dumps") / f"access_backup_probe_{stamp}_cleanup.json", log=print
    ) as access:
        access.ensure(folder_id, folder)
        try:
            paw.content.delete(sub_id)
            print(f"  deleted {name}")
        except PAWRestException as e:
            print(f"  could not delete {name}: HTTP {e.status_code}; delete it in the UI")
    show(paw, principals, folder_id, "folder at the end")
    out = Path("dumps") / f"probe_{stamp}.json"
    out.write_text(json.dumps(log, indent=1), encoding="utf-8")
    print(f"Raw answers in {out}")


if __name__ == "__main__":
    main()
