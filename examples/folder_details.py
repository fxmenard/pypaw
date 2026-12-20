"""Show the assets directly inside one folder, with id and dates. Read only.

Usage (same environment variables as smoke_test.py):

    python examples/folder_details.py "shared/Some Folder" [--env ENV]

Handy to check that a write changed an asset in place (same id, newer modified date)
and did not add a copy next to it.
"""

import argparse
from pathlib import Path

import envconfig
from connect import connect

from pypaw.package import resolve_folder_id


def main(folder):
    paw = connect()
    folder_id = resolve_folder_id(paw, folder)
    children = paw.content.get_children_by_id(folder_id) if folder_id else paw.content.get_children(folder)
    print(f"{len(children)} assets in {folder!r}:")
    for child in sorted(children, key=lambda c: ((c.name or "").lower(), c.id)):
        system = child.raw.get("system_properties") or {}
        print(
            f"    {child.type:<12} {child.id}  created {system.get('created_date', '?')}"
            f"  modified {system.get('modified_date', '?')}  {child.name}"
        )
    paw.logout()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)
    main(args.folder)
