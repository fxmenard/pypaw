"""Scan every asset under a folder and list the JSON locations that hold a TM1 instance name.

Usage (same environment variables as smoke_test.py; point PAW_HOST at the PAW to scan):

    python examples/scan_instance_locations.py                  # everything under shared
    python examples/scan_instance_locations.py "shared/Finance" --limit 50

Read only. For each asset that is not a folder it downloads the full JSON and records
every string that either equals or contains, as a whole token, an instance name this
PAW knows (name or display name), or sits under a key that looks like a server
reference (server, serverName, database, dataSource, ...).

Outputs (dumps/ is ignored by git):
  * dumps/instance_locations.csv: one row per location pattern, with counts, asset
    types and whether the values are known instances. No values: safe to share.
  * dumps/instance_values.csv: location, value, known instance or not, and one sample
    asset path. For you only.
  * dumps/scan_errors.csv: assets whose JSON could not be read.
"""

import argparse
import csv
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

import envconfig
from connect import connect
from list_assets import walk

from pypaw import PAWRestException
from pypaw.remap import find_instance_references, fold_path, server_like_values

DUMPS = Path("dumps")
MAX_VALUE = 2000  # longer strings (embedded JSON, HTML) are cut in instance_values.csv


def load_spec(paw, asset, path):
    try:
        spec = paw.content.get_content(asset.id)
    except PAWRestException:
        spec = paw.content.get_by_path(path, include_content=True).raw.get("content")
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError:
            pass
    return spec


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", nargs="?", default="shared")
    parser.add_argument("--limit", type=int, help="stop after this many assets (for a trial run)")
    envconfig.add_arguments(parser)
    args = parser.parse_args()

    paw = connect()
    databases = paw.databases.get_all()
    known = {d.name for d in databases if d.name} | {d.display_name for d in databases if d.display_name}
    known_lower = {k.lower() for k in known}
    print(f"{len(databases)} TM1 instances known to this PAW")

    # location -> stats
    mentions = Counter()
    assets_per_location = defaultdict(set)
    types_per_location = defaultdict(Counter)
    known_hits = Counter()
    unknown_hits = Counter()
    by_key = defaultdict(bool)  # True if the location was found through a server-like key
    values = {}  # (location, value) -> sample asset path
    errors = []
    type_counts = Counter()

    started = time.monotonic()
    scanned = 0
    for path, asset in walk(paw, args.folder):
        if asset.is_folder:
            continue
        if args.limit and scanned >= args.limit:
            break
        scanned += 1
        type_counts[asset.type or "?"] += 1
        if scanned % 25 == 0:
            print(f"    {scanned} assets scanned ({time.monotonic() - started:.0f}s)")
        try:
            spec = load_spec(paw, asset, path)
        except PAWRestException as e:
            errors.append((path, asset.type, e.status_code))
            continue

        found = {}  # json path -> (value, through server-like key)
        for ref in find_instance_references(spec, known):
            found[ref.path] = (ref.value, False)
        for json_path, value in server_like_values(spec):
            found[json_path] = (value, True)

        for json_path, (value, through_key) in found.items():
            location = fold_path(json_path)
            mentions[location] += 1
            assets_per_location[location].add(asset.id)
            types_per_location[location][asset.type or "?"] += 1
            by_key[location] |= through_key
            if value.strip().lower() in known_lower or find_instance_references(value, known):
                known_hits[location] += 1
            else:
                unknown_hits[location] += 1
            values.setdefault((location, value), path)

    paw.logout()
    DUMPS.mkdir(exist_ok=True)

    with (DUMPS / "instance_locations.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["location", "mentions", "assets", "asset_types", "known_values", "other_values", "server_key"])
        for location, count in mentions.most_common():
            asset_types = " ".join(f"{t}:{n}" for t, n in types_per_location[location].most_common())
            writer.writerow(
                [
                    location,
                    count,
                    len(assets_per_location[location]),
                    asset_types,
                    known_hits[location],
                    unknown_hits[location],
                    by_key[location],
                ]
            )

    with (DUMPS / "instance_values.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["location", "value", "known_instance", "sample_asset"])
        for (location, value), sample in sorted(values.items()):
            shown = value if len(value) <= MAX_VALUE else f"{value[:MAX_VALUE]}... [{len(value):,} chars]"
            writer.writerow([location, shown, value.strip().lower() in known_lower, sample])

    with (DUMPS / "scan_errors.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["path", "type", "http_status"])
        writer.writerows(errors)

    print(f"\n{scanned} assets scanned in {time.monotonic() - started:.0f}s, {len(errors)} unreadable")
    for kind, count in type_counts.most_common():
        print(f"  {count:>6}  {kind}")
    print(f"\n{len(mentions)} locations (mentions / assets / known values / other values):")
    for location, count in mentions.most_common(60):
        print(
            f"  {count:>6} {len(assets_per_location[location]):>5} {known_hits[location]:>6} "
            f"{unknown_hits[location]:>6}  {location}"
        )
    print(
        f"\nSaved {DUMPS / 'instance_locations.csv'} (shareable), {DUMPS / 'instance_values.csv'} (for you), "
        f"{DUMPS / 'scan_errors.csv'}"
    )


if __name__ == "__main__":
    main()
