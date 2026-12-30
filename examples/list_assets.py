"""List every Workspace asset under a folder, with its type.

Usage (same environment variables as smoke_test.py):

    python examples/list_assets.py              # everything under shared
    python examples/list_assets.py "shared/Some Folder" --type workbench

Prints a count per type (safe to share), then the first assets of each type, and
saves the full list to dumps/assets.csv (dumps/ is ignored by git). Read only.
"""

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.package import resolve_folder_id

DUMPS = Path("dumps")


def walk(paw, folder, depth=0, max_depth=20, folder_id=None):
    if depth == 0 and folder_id is None:
        try:
            folder_id = resolve_folder_id(paw, folder)
        except PAWRestException:
            folder_id = None
    yield from _walk(paw, folder, depth, max_depth, folder_id)


def _walk(paw, folder, depth, max_depth, folder_id):
    """Yield (path, asset) depth-first; a folder that cannot be read is reported and skipped.

    Subfolders are listed by id first: path lookups fail on some PAW versions (or with
    OAuth) below the top level.
    """
    by_id_error = ""
    try:
        try:
            children = paw.content.get_children_by_id(folder_id) if folder_id else None
        except PAWRestException as e:
            children, by_id_error = None, f" (by id: HTTP {e.status_code} {e.message[:100]})"
        if children is None:
            children = paw.content.get_children(folder)
    except PAWRestException as e:
        print(f"    skipped {folder!r}: HTTP {e.status_code} {e.message[:150]}{by_id_error}")
        return
    for child in children:
        path = (child.raw.get("path") or f"{folder.rstrip('/')}/{child.name}").lstrip("/")
        yield path, child
        if child.is_folder and depth < max_depth:
            yield from _walk(paw, path, depth + 1, max_depth, child.id)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", nargs="?", default="shared")
    parser.add_argument("--type", help="only show this asset type in the per-type lists")
    parser.add_argument("--show", type=int, default=5, help="assets shown per type (default 5)")
    envconfig.add_arguments(parser)
    args = parser.parse_args()

    paw = connect()
    assets = []
    for i, (path, asset) in enumerate(walk(paw, args.folder), start=1):
        assets.append((path, asset))
        if i % 100 == 0:
            print(f"    ... {i} assets so far")

    counts = Counter(a.type or "?" for _, a in assets)
    print(f"\n{len(assets)} assets under {args.folder!r}")
    for kind, count in counts.most_common():
        print(f"  {count:>6}  {kind}")

    by_type = defaultdict(list)
    for path, asset in assets:
        by_type[asset.type or "?"].append(path)
    for kind, paths in sorted(by_type.items()):
        if args.type and kind.lower() != args.type.lower():
            continue
        print(f"\n{kind} (first {min(args.show, len(paths))} of {len(paths)}):")
        for path in paths[: args.show]:
            print(f"    {path}")

    DUMPS.mkdir(exist_ok=True)
    out = DUMPS / "assets.csv"
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["path", "type", "id"])
        for path, asset in assets:
            writer.writerow([path, asset.type, asset.id])
    print(f"\nFull list saved to {out}")
    paw.logout()


if __name__ == "__main__":
    main()
