"""Show the permissions PAW holds on an asset (and on its folder). Read only.

Usage (same environment variables as smoke_test.py):

    python examples/show_permissions.py "shared/Some Folder/Some Book" ["shared/Other"...] [--env ENV]

Prints the explicit and effective permissions of the asset and of its parent folder,
by user login and group name, leaving out the principals without any right (PAW lists
every user and group). --raw prints PAW's answers unchanged. The raw answers are always
saved, one file per asset, to dumps/permissions_<env>_<asset>.json.
"""

import argparse
import json
import re
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.package import resolve_folder_id
from pypaw.permissions import Principals


def find(paw, path):
    parent, _, name = path.strip("/").rpartition("/")
    folder_id = resolve_folder_id(paw, parent)
    children = paw.content.get_children_by_id(folder_id) if folder_id else paw.content.get_children(parent)
    match = next((c for c in children if (c.name or "").lower() == name.lower()), None)
    if match is None:
        raise SystemExit(f"{path!r} not found")
    return match


def permissions(paw, asset):
    result = {}
    for effective in (False, True):
        key = "effective" if effective else "explicit"
        try:
            result[key] = paw.content.get_permissions(asset.id, effective=effective)
        except PAWRestException as e:
            result[key] = f"HTTP {e.status_code}: {e.message[:200]}"
    return result


def summarize(label, document, principals):
    if not isinstance(document, dict):
        print(f"  {label}: {document}")
        return
    granted = [e for e in document.get("permissions", []) if e.get("permissions")]
    origin = document.get("path")
    print(f"  {label}: inherit={document.get('inherit')}" + (f", from {origin}" if label == "effective" else ""))
    if not granted:
        print("    (no explicit right)" if label == "explicit" else "    (nobody)")
    for entry in granted:
        kind = "user" if "user" in entry else "group"
        name = principals.name(kind, entry[kind]) or entry[kind]
        print(f"    {kind:5} {name}: {', '.join(entry['permissions'])}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("assets", nargs="+", metavar="asset")
    parser.add_argument("--raw", action="store_true", help="print PAW's answers unchanged")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    principals = None if args.raw else Principals.load(paw)
    for path in args.assets:
        asset = find(paw, path)
        dump = {"asset": {"path": path, "type": asset.type, **permissions(paw, asset)}}
        parent = path.strip("/").rpartition("/")[0]
        if "/" in parent:
            folder = find(paw, parent)
            dump["folder"] = {"path": parent, **permissions(paw, folder)}
        if args.raw:
            print(json.dumps(dump, indent=1, ensure_ascii=False))
        else:
            for part in dump.values():
                print(f"\n{part['path']}" + (f" ({part['type']})" if "type" in part else ""))
                for key in ("explicit", "effective"):
                    summarize(key, part[key], principals)
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", path.strip("/"))[-80:]
        out = Path("dumps") / f"permissions_{args.env or 'current'}_{safe}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(dump, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"  saved to {out}")
    paw.logout()


if __name__ == "__main__":
    main()
