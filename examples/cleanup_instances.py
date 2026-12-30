"""Remap TM1 instance references in Workspace assets to one environment (plan, then repair).

Usage:

    cp examples/environments.example.json environments.json   # then edit it
    python examples/cleanup_instances.py --env QAL                   # all of shared
    python examples/cleanup_instances.py --env QAL "shared/Finance" --limit 50
    python examples/cleanup_instances.py --env QAL "shared/Finance" --grant-access   # folders closed to you

Dry run by default: nothing is written to PAW without --apply. The script connects to the PAW of the chosen
environment (``paw_host`` in environments.json, else PAW_HOST), reads every asset under
the folder and works out, with the conservative rules of ``pypaw.remap.remap_instances``,
which instance references do not belong to that environment and what they become:
INSTANCEDEV -> INSTANCEQAL for ``--env QAL``, INSTANCEDEV / INSTANCEQAL -> INSTANCE for
``--env PROD``, INSTANCE -> INSTANCEUAT for ``--env UAT``.

Only renames whose target instance exists on that PAW are applied; the others are
reported as unresolved (--allow-missing applies them anyway). With --apply, each
asset's current content is saved to dumps/repair_backup_<time>/ first, and
``--restore dumps/repair_backup_<time>`` puts those versions back.

Websheets: pypaw changes only the asset's reference to its instance (``tm1websheetServer``
and the ``Servers('...')`` part of its path). The Excel workbook itself lives in the TM1
instance and is authored in Planning Analytics for Excel; formulas that name an instance
(``DBRW("SALESDEV:cube", ...)``) are out of pypaw's reach. Build websheets that do not name
their instance, so that they work unchanged in every environment.

Outputs (dumps/ is ignored by git):
  * dumps/cleanup_plan_<ENV>.csv: asset, type, JSON location, old and new instance,
    whether the new instance exists on that PAW, old and new full value;
  * dumps/cleanup_warnings_<ENV>.csv: other strings mentioning an instance, left as is
    (titles, cube names, folder paths...), for review;
  * dumps/cleanup_errors_<ENV>.csv: assets that could not be read;
  * dumps/cleanup_unresolved_<ENV>.csv: references whose target does not exist.
"""

import argparse
import contextlib
import csv
import json
import os
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from connect import connect
from list_assets import walk
from scan_instance_locations import load_spec

from pypaw import PAWRestException
from pypaw.access import TemporaryAccess
from pypaw.permissions import Principals
from pypaw.remap import InstanceNaming, fold_path, remap_instances

DUMPS = Path("dumps")


def load_config(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(f"{path} not found: copy examples/environments.example.json to {path} and edit it")
    return json.loads(path.read_text(encoding="utf-8"))


def restore(paw, backup_dir: Path) -> None:
    files = sorted(backup_dir.glob("*.json"))
    answer = input(f"Restore {len(files)} assets from {backup_dir}? Type yes to continue: ")
    if answer.strip().lower() != "yes":
        print("Cancelled.")
        return
    failed = 0
    for file in files:
        saved = json.loads(file.read_text(encoding="utf-8"))
        extra = {"custom_properties": saved["custom_properties"]} if saved.get("custom_properties") else {}
        try:
            paw.content.update(saved["id"], saved["type"], saved["content"], **extra)
        except PAWRestException as e:
            failed += 1
            print(f"  failed {saved['path']}: HTTP {e.status_code}")
    print(f"Restored {len(files) - failed} of {len(files)} assets")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", nargs="?", default="shared")
    parser.add_argument("--env", required=True, help="target environment, as named in environments.json")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    parser.add_argument("--limit", type=int, help="stop after this many assets (trial run)")
    parser.add_argument("--allow-missing", action="store_true", help="also rename to instances this PAW lacks")
    parser.add_argument(
        "--grant-access",
        action="store_true",
        help="PAW administrators: take Full control where an asset cannot be read, then put the permissions back",
    )
    parser.add_argument("--apply", action="store_true", help="write the changes (after confirmation)")
    parser.add_argument("--restore", type=Path, metavar="BACKUP_DIR", help="put back the assets saved by --apply")
    args = parser.parse_args()

    config = load_config(args.config)
    envs = config["environments"]
    if args.env not in envs:
        raise SystemExit(f"unknown environment {args.env!r}; known: {', '.join(envs)}")
    naming = InstanceNaming({name: env.get("suffix", "") for name, env in envs.items()}, config.get("exceptions", {}))
    if not envs[args.env].get("paw_host"):
        raise SystemExit(f"environments.json gives no paw_host for {args.env}: fill it in first")
    os.environ["PAW_HOST"] = envs[args.env]["paw_host"]
    if envs[args.env].get("oauth_client_id"):
        os.environ["PAW_CLIENT_ID"] = envs[args.env]["oauth_client_id"]

    paw = connect()
    if args.restore:
        restore(paw, args.restore)
        paw.logout()
        return
    mode = "planning, then writing after confirmation" if args.apply else "dry run, nothing is written"
    print(f"{args.env} on {os.environ.get('PAW_HOST')} ({mode})")

    with contextlib.ExitStack() as stack:
        access = None
        if args.grant_access:
            if type(paw.rest.auth).__name__ != "SessionLogin":
                raise SystemExit("--grant-access needs a session login (set PAW_USER).")
            access_file = DUMPS / f"access_backup_{datetime.now():%Y%m%d_%H%M%S}.json"
            DUMPS.mkdir(exist_ok=True)
            access = stack.enter_context(TemporaryAccess(paw, Principals.load(paw), access_file, log=print))
        run(paw, args, envs, naming, access)
    if args.grant_access and access_file.exists():
        print(f"ERROR: permissions not put back: package_import.py --env {args.env} --restore-access {access_file}")
        raise SystemExit(1)
    paw.logout()


def run(paw, args, envs, naming, access):
    databases = paw.databases.get_all()
    on_this_paw = {d.name.lower() for d in databases if d.name}
    # every environment's spelling of the instances this PAW knows, to warn about leftovers
    bases = {naming.split(d.name)[0] for d in databases if d.name}
    known = {naming.rename(base, env) for base in bases for env in envs}

    unresolved = Counter()

    def rename(name: str) -> str:
        target = naming.rename(name, args.env)
        if target == name or target.lower() in on_this_paw or args.allow_missing:
            return target
        unresolved[(name, target)] += 1
        return name

    plan, warnings, errors, todo, unresolved_rows = [], [], [], [], []
    moves = Counter()
    scanned = 0
    for path, asset in walk(paw, args.folder):
        if asset.is_folder:
            continue
        if args.limit and scanned >= args.limit:
            break
        scanned += 1
        if scanned % 25 == 0:
            print(f"    {scanned} assets read, {len(plan)} changes planned")
        try:
            try:
                spec = load_spec(paw, asset, path)
            except PAWRestException as e:
                if access is None or e.status_code != 403:
                    raise
                access.ensure_path(path)  # each level that cuts inheritance; put back at the end
                spec = load_spec(paw, asset, path)
        except PAWRestException as e:
            errors.append((path, asset.type, e.status_code))
            continue
        props = asset.raw.get("custom_properties") or {}
        doc = {"content": spec, "custom_properties": props}
        new_doc, changes, refs = remap_instances(doc, rename, known)
        _, candidates, _ = remap_instances(doc, lambda n: naming.rename(n, args.env))
        for c in candidates:
            if c.new_instance.lower() not in on_this_paw and not args.allow_missing:
                unresolved_rows.append((path, asset.type, fold_path(c.path), c.old_instance, c.new_instance))
        for c in changes:
            plan.append((path, asset.type, c.path_str, c.old_instance, c.new_instance, c.old, c.new))
            moves[(c.old_instance, c.new_instance)] += 1
        for r in refs:
            warnings.append((path, asset.type, fold_path(r.path), r.instance, r.value[:300]))
        if changes:
            todo.append((path, asset, doc, new_doc))

    DUMPS.mkdir(exist_ok=True)
    for name, header, rows in (
        (
            f"cleanup_plan_{args.env}.csv",
            ["asset", "type", "location", "old_instance", "new_instance", "old", "new"],
            plan,
        ),
        (f"cleanup_warnings_{args.env}.csv", ["asset", "type", "location", "instance", "value"], warnings),
        (f"cleanup_errors_{args.env}.csv", ["asset", "type", "http_status"], errors),
        (
            f"cleanup_unresolved_{args.env}.csv",
            ["asset", "type", "location", "instance", "would_become"],
            unresolved_rows,
        ),
    ):
        with (DUMPS / name).open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            writer.writerows(rows)

    print(f"\n{scanned} assets read, {len(errors)} unreadable")
    print(f"{len(plan)} changes planned in {len(todo)} assets; {len(warnings)} other mentions left as is")
    for (old, new), count in moves.most_common(40):
        print(f"  {count:>6}  {old} -> {new}")
    if unresolved:
        print(f"\nNot changed, the target does not exist on this PAW ({sum(unresolved.values())} mentions):")
        for (old, target), count in unresolved.most_common(20):
            print(f"  {count:>6}  {old} (would become {target})")
    print(
        f"\nSee dumps/cleanup_plan_{args.env}.csv, cleanup_warnings_{args.env}.csv, cleanup_unresolved_{args.env}.csv"
    )

    if not args.apply or not todo:
        if not args.apply:
            print("Dry run: nothing was written. Add --apply to write.")
        return
    answer = input(f"\nUpdate {len(todo)} assets on {args.env}? Type yes to continue: ")
    if answer.strip().lower() != "yes":
        print("Cancelled, nothing was written.")
        return
    backup = DUMPS / f"repair_backup_{datetime.now():%Y%m%d_%H%M%S}"
    backup.mkdir(parents=True)
    failed = 0
    for i, (path, asset, doc, new_doc) in enumerate(todo, start=1):
        saved = {"id": asset.id, "type": asset.type, "path": path, **doc}
        (backup / (re.sub(r"[^A-Za-z0-9_.-]", "_", asset.id) + ".json")).write_text(
            json.dumps(saved, ensure_ascii=False), encoding="utf-8"
        )
        extra = {"custom_properties": new_doc["custom_properties"]} if doc["custom_properties"] else {}
        try:
            try:
                paw.content.update(asset.id, asset.type, new_doc["content"], **extra)
            except PAWRestException as e:
                if access is None or e.status_code != 403:
                    raise
                access.ensure_path(path)  # readable but not writable for you
                paw.content.update(asset.id, asset.type, new_doc["content"], **extra)
        except PAWRestException as e:
            failed += 1
            print(f"  failed {path}: HTTP {e.status_code} {e.message[:150]}")
        if i % 10 == 0:
            print(f"    {i}/{len(todo)} updated")
    print(f"\nDone: {len(todo) - failed} assets updated, {failed} failed")
    print(f"Previous versions saved in {backup}; undo with --restore {backup}")


if __name__ == "__main__":
    main()
