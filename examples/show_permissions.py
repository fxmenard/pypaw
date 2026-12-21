"""Show the permissions PAW holds on an asset (and on its folder). Read only.

Usage (same environment variables as smoke_test.py):

    python examples/show_permissions.py "shared/Some Folder/Some Book" [--env ENV]

Prints the raw answer of GET assets('<id>')/permissions for the asset and its parent
folder, and saves both to dumps/permissions_<env>.json, so the format can be compared
between environments before packages carry permissions over.
"""

import argparse
import json
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.package import resolve_folder_id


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


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("asset")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    asset = find(paw, args.asset)
    dump = {"asset": {"path": args.asset, "type": asset.type, **permissions(paw, asset)}}
    parent = args.asset.strip("/").rpartition("/")[0]
    if "/" in parent:
        folder = find(paw, parent)
        dump["folder"] = {"path": parent, **permissions(paw, folder)}
    print(json.dumps(dump, indent=1, ensure_ascii=False))
    out = Path("dumps") / f"permissions_{args.env or 'current'}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(dump, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved to {out}")
    paw.logout()


if __name__ == "__main__":
    main()
