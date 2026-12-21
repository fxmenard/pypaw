"""Find which request shape makes PAW store a permission entry. Writes to ONE test asset.

Usage (same environment variables as smoke_test.py):

    python examples/probe_set_permissions.py "shared/Test folder/Test asset" --group "Some group" [--env ENV]

PAW accepted earlier permission writes without error but kept no entries. This script
saves the asset's current explicit permissions, then tries several request shapes that
give the group read access ("list", "open"), reading the permissions back after each,
and stops at the first one PAW keeps. The saved permissions are written back at the end.
Use it on a test asset only.
"""

import argparse
import json
from pathlib import Path

import envconfig
from connect import connect

from pypaw.permissions import Principals


def find(paw, path):
    from pypaw.package import resolve_folder_id

    parent, _, name = path.strip("/").rpartition("/")
    folder_id = resolve_folder_id(paw, parent)
    children = paw.content.get_children_by_id(folder_id) if folder_id else paw.content.get_children(parent)
    match = next((c for c in children if (c.name or "").lower() == name.lower()), None)
    if match is None:
        raise SystemExit(f"{path!r} not found")
    return match


def has_entry(document, group_id):
    entries = document.get("permissions") if isinstance(document, dict) else document
    return any(e.get("group") == group_id and e.get("permissions") for e in entries or [] if isinstance(e, dict))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("asset")
    parser.add_argument("--group", required=True, help="a group name that exists on this PAW")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    asset = find(paw, args.asset)
    group_id = Principals.load(paw).id("group", args.group)
    if not group_id:
        raise SystemExit(f"group {args.group!r} not found in /content/groups")
    url = paw.content._path(f"assets('{asset.id}')/permissions")
    original = paw.content.get_permissions(asset.id)
    print(f"{asset.type} {asset.id}; group {args.group} = {group_id}")
    print(f"current explicit permissions: {json.dumps(original)[:300]}")
    if input("Try the request shapes on this asset? Type yes to continue: ").strip() != "yes":
        return

    entry = {"group": group_id, "permissions": ["list", "open"]}
    current = [e for e in original.get("permissions", []) if isinstance(e, dict)]
    inherit = original.get("inherit", True)
    shapes = [
        ("PUT  {permissions, inherit}", "PUT", {"permissions": current + [entry], "inherit": inherit}),
        ("PUT  {permissions}", "PUT", {"permissions": current + [entry]}),
        ("PUT  whole document", "PUT", {**original, "permissions": current + [entry]}),
        ("PUT  bare list", "PUT", current + [entry]),
        ("PATCH {permissions}", "PATCH", {"permissions": current + [entry]}),
        ("POST {permissions}", "POST", {"permissions": [entry]}),
        ("POST entry", "POST", entry),
    ]
    session = paw.rest._s
    kept = None
    for label, method, body in shapes:
        try:
            response = session.request(method, paw.rest.url(url), json=body, timeout=(10, 60))
            status, text = response.status_code, response.text[:200].replace("\n", " ")
        except Exception as e:  # noqa: BLE001 (diagnostic script: report and go on)
            status, text = type(e).__name__, str(e)[:200]
        after = paw.content.get_permissions(asset.id)
        ok = has_entry(after, group_id)
        print(f"    {status}  {'KEPT ' if ok else 'not kept'}  {label}  {text}")
        if ok:
            kept = label
            break

    restore = {"permissions": current, "inherit": inherit}
    paw.rest.PUT(url, json=restore)
    print(f"\nShape PAW keeps: {kept or 'none of them'}. Permissions put back to: {json.dumps(restore)[:200]}")
    print(f"Now: {json.dumps(paw.content.get_permissions(asset.id))[:300]}")
    paw.logout()


if __name__ == "__main__":
    main()
