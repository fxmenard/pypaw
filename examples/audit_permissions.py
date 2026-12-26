"""Audit who can change permissions under a folder, and where you cannot. Read only.

Usage (same environment variables as smoke_test.py):

    python examples/audit_permissions.py "shared/Some Folder" [--env ENV] [--assets]

PAW lets only users with Full control ("secure") change an asset's permissions, and a
PAW administrator only gets that on the root of /shared. This lists every folder (and,
with --assets, every asset) under the start folder that has its own permissions or
cuts inheritance, the groups and users holding Full control there, and whether you
hold it. Saved to dumps/permissions_audit_<env>.csv. See docs/permissions.md.
"""

import argparse
import csv
import re
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.package import resolve_folder_id, walk
from pypaw.permissions import SECURE, Principals, principals_of_current_user, rights_of


def holders(document, principals):
    names = []
    for entry in document.get("permissions", []) if isinstance(document, dict) else []:
        kind = "user" if "user" in entry else "group" if "group" in entry else None
        if kind and SECURE in (entry.get("permissions") or []):
            names.append(f"{kind}:{principals.name(kind, entry[kind]) or entry[kind]}")
    return names


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    parser.add_argument("--assets", action="store_true", help="audit assets too, not only folders")
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    principals = Principals.load(paw)
    mine = principals_of_current_user(paw, principals)
    if mine is None:
        print("Could not tell who you are in PAW: the 'you' column is left empty.")

    items = []
    start_id = resolve_folder_id(paw, args.folder)
    if start_id:
        items.append((args.folder.strip("/"), start_id, "folder"))
    for path, asset in walk(paw, args.folder):
        if asset.is_folder or args.assets:
            items.append((path, asset.id, asset.type))

    rows, cut, lacking = [], 0, 0
    for i, (path, asset_id, kind) in enumerate(items, start=1):
        if i % 50 == 0:
            print(f"    {i}/{len(items)} ...")
        try:
            explicit = paw.content.get_permissions(asset_id)
            effective = paw.content.get_permissions(asset_id, effective=True)
        except PAWRestException as e:
            rows.append([path, kind, "", "", "", f"HTTP {e.status_code}"])
            continue
        inherit = bool(explicit.get("inherit", True))
        if inherit and not explicit.get("permissions") and path != args.folder.strip("/"):
            continue  # nothing of its own: same as its parent
        you = "" if mine is None else ("yes" if SECURE in rights_of(effective, mine) else "no")
        cut += not inherit
        lacking += you == "no"
        rows.append([path, kind, "yes" if inherit else "no", "; ".join(holders(effective, principals)), you, ""])

    env = args.env or "current"
    out = Path("dumps") / f"permissions_audit_{re.sub(r'[^A-Za-z0-9_-]', '_', env)}.csv"
    out.parent.mkdir(exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["path", "type", "inherits", "full_control_holders", "you_have_full_control", "error"])
        writer.writerows(rows)
    paw.logout()
    print(f"\n{len(items)} items read; {len(rows)} have their own permissions, {cut} cut inheritance")
    if mine is not None:
        print(f"You lack Full control on {lacking} of them (see the CSV for who holds it)")
    print(f"Details: {out}")


if __name__ == "__main__":
    main()
