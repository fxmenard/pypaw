"""Export a Workspace folder, with everything under it, to a local package.

Usage:

    python examples/package_export.py "shared/Sales" --env DEV
    python examples/package_export.py "shared/Sales" --out packages/sales-2026-12

Read only. No limit on the number of assets. The package (manifest.json + one JSON
file per asset) goes to packages/<folder>_<date>/ by default; packages/ is ignored
by git because it holds your company's content.
"""

import argparse
import re
from datetime import date, datetime
from pathlib import Path

import envconfig
from connect import connect

from pypaw.access import TemporaryAccess
from pypaw.package import export_package
from pypaw.permissions import Principals


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder")
    parser.add_argument("--env", help="environment to read from, as named in environments.json (else PAW_HOST)")
    parser.add_argument("--config", default="environments.json")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--permissions", action="store_true", help="also save explicit permissions, by name")
    parser.add_argument(
        "--grant-access",
        action="store_true",
        help="PAW administrators: take Full control where an asset cannot be read, then put the permissions back",
    )
    args = parser.parse_args()

    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", args.folder.strip("/").rsplit("/", 1)[-1])
    out = args.out or Path("packages") / f"{name}_{date.today():%Y%m%d}"

    paw = connect()

    def progress(i, rel):
        if i % 25 == 0:
            print(f"    {i} items ... {rel[:80]}")

    if args.grant_access:
        if type(paw.rest.auth).__name__ != "SessionLogin":
            raise SystemExit("--grant-access needs a session login (set PAW_USER).")
        access_file = Path("dumps") / f"access_backup_{datetime.now():%Y%m%d_%H%M%S}.json"
        with TemporaryAccess(paw, Principals.load(paw), access_file) as access:
            result = export_package(paw, args.folder, out, progress, permissions=args.permissions, access=access)
        if access_file.exists():
            print(
                f"ERROR: Some permissions were not put back: package_import.py --env ENV --restore-access {access_file}"
            )
    else:
        result = export_package(paw, args.folder, out, progress, permissions=args.permissions)
    paw.logout()
    print(f"\nExported {len(result.assets)} assets and {len(result.folders)} folders to {out}")
    if result.unknown_principals:
        print(
            f"\nWARNING: {len(result.unknown_principals)} users/groups in the permissions have no known name; "
            "their rights cannot be carried to another PAW (check with show_principals.py --find <id>):"
        )
        for who in result.unknown_principals[:10]:
            print(f"    {who}")
    if result.errors:
        print(f"{len(result.errors)} assets could not be read (listed in manifest.json 'errors'):")
        for e in result.errors[:20]:
            print(f"    HTTP {e['http_status']}  {e['path']}")

    if args.grant_access and access_file.exists():
        raise SystemExit(1)  # some permissions differ from the saved ones: the file is kept


if __name__ == "__main__":
    main()
