"""Import a package into a Workspace folder, remapping TM1 instances to the target environment.

Usage:

    python examples/package_import.py packages/Sales_20261220 --env QAL            # plan only
    python examples/package_import.py packages/Sales_20261220 --env QAL --to "shared/Sales"
    python examples/package_import.py packages/Sales_20261220 --env QAL --apply    # write

Without --apply nothing is written: the plan (folders and assets to create, update or
skip, and every instance reference rewritten, e.g. SALESDEV -> SALESQAL) is printed
and saved to dumps/import_plan_<ENV>.csv. Existing assets are skipped unless
--overwrite; their current content is then backed up to dumps/import_backup_<time>/
before being replaced. Cubes, titles and folder names are never rewritten.
"""

import argparse
import csv
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

import envconfig
from connect import connect

from pypaw.package import apply_import, load_manifest, plan_import
from pypaw.permissions import Principals

DUMPS = Path("dumps")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("package", type=Path)
    parser.add_argument("--env", required=True, help="target environment, as named in environments.json")
    parser.add_argument("--to", help="target folder (default: the folder the package was exported from)")
    parser.add_argument("--config", default="environments.json")
    parser.add_argument("--overwrite", action="store_true", help="update assets that already exist")
    parser.add_argument("--no-remap", action="store_true", help="import the content unchanged")
    parser.add_argument("--permissions", action="store_true", help="also apply the permissions saved in the package")
    parser.add_argument("--apply", action="store_true", help="write to PAW (after confirmation)")
    args = parser.parse_args()

    config = envconfig.load(args.config)
    envconfig.use(config, args.env)
    naming = envconfig.naming(config)
    manifest = load_manifest(args.package)
    target = args.to or manifest["source_folder"]
    rename = None if args.no_remap else (lambda n: naming.rename(n, args.env))

    paw = connect()
    databases = {d.name for d in paw.databases.get_all() if d.name}
    bases = {naming.split(n)[0] for n in databases}
    known = {naming.rename(b, env) for b in bases for env in config["environments"]}
    where = f"{args.env} on {os.environ['PAW_HOST']}"
    print(f"Planning {len(manifest['assets'])} assets from {args.package} into {target!r} ({where})")
    principals = None
    if args.permissions:
        if "permissions" not in manifest:
            raise SystemExit("this package has no permissions: export it again with --permissions")
        principals = Principals.load(paw)
    actions = plan_import(paw, args.package, target, rename, known, overwrite=args.overwrite, principals=principals)

    kinds = Counter(a.kind for a in actions)
    moves = Counter((c.old_instance, c.new_instance) for a in actions for c in a.changes)
    missing = sorted({new for _, new in moves if new.lower() not in {d.lower() for d in databases}})
    DUMPS.mkdir(exist_ok=True)
    plan_file = DUMPS / f"import_plan_{args.env}.csv"
    with plan_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["action", "path", "type", "remapped", "left_as_is", "note", "missing_on_target"])
        for a in actions:
            remapped = "; ".join(f"{c.path_str}: {c.old_instance}->{c.new_instance}" for c in a.changes)
            writer.writerow([a.kind, a.path, a.type, remapped, len(a.warnings), a.note, "; ".join(a.missing)])

    print("\nPlan: " + ", ".join(f"{n} {k}" for k, n in kinds.most_common()))
    for (old, new), n in moves.most_common(20):
        print(f"  {n:>5}  {old} -> {new}")
    if missing:
        print(f"\nWARNING: these target instances do not exist on this PAW: {', '.join(missing)}")
    absent = Counter(m for a in actions for m in a.missing)
    if absent:
        print(f"\nWARNING: {len(absent)} users/groups of the source are unknown on this PAW; their rights are skipped:")
        for who, n in absent.most_common(15):
            print(f"  {n:>5}  {who}")
    for a in [a for a in actions if a.kind == "error"][:10]:
        print(f"  error  {a.path}: {a.note}")
    print(f"Details: {plan_file}")

    if not args.apply:
        print("\nDry run: nothing was written. Add --apply to import.")
        paw.logout()
        return
    todo = [a for a in actions if a.kind in ("create-folder", "create", "update", "permissions")]
    answer = input(f"\nWrite {len(todo)} changes to {target!r} on {args.env}? Type yes to continue: ")
    if answer.strip().lower() != "yes":
        print("Cancelled, nothing was written.")
        paw.logout()
        return
    backup = DUMPS / f"import_backup_{datetime.now():%Y%m%d_%H%M%S}"

    def progress(i, action):
        if i % 10 == 0:
            print(f"    {i}/{len(todo)} ... {action.path[-70:]}")

    failed = apply_import(paw, args.package, todo, rename, backup_dir=backup, progress=progress)
    paw.logout()
    print(f"\nDone: {len(todo) - len(failed)} written, {len(failed)} failed")
    for a in failed[:20]:
        print(f"  {a.kind} {a.path}: {a.note}")
    if kinds["update"]:
        print(f"Previous versions of updated assets: {backup}")


if __name__ == "__main__":
    main()
