"""Export a Workspace application, or plan its import into another PAW. Read only: nothing is written to PAW.

Usage (session login, PAW_USER):

    python examples/application_package.py export <app id> --env UAT        # -> packages/apps/<name>/
    python examples/application_package.py plan packages/apps/<name> --env DEV

``export`` saves the application, its permissions by name and the path of every asset its
tasks open. ``plan`` finds those assets by path on the target PAW, and the users and groups
by name, and reports what is missing. Creating the application on the target is not built
yet (see pypaw.applications). Use find_applications.py --list to get application ids.
"""

import argparse
import json
from pathlib import Path

import envconfig
from connect import connect

from pypaw.applications import safe_name


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("export", "plan"))
    parser.add_argument("what", help="export: the application id; plan: the exported directory")
    parser.add_argument(
        "--skip-missing-groups",
        action="store_true",
        help="plan: leave out groups missing on the target instead of stopping (tasks and rights lose them)",
    )
    parser.add_argument("--out", type=Path, help="export: directory (default packages/apps/<name>)")
    envconfig.add_arguments(parser)
    args = parser.parse_args()
    paw = connect()

    if args.action == "export":
        definition = paw.applications.get(args.what)
        out = args.out or Path("packages") / "apps" / safe_name(definition.get("name"))
        saved = paw.applications.export(args.what, out)
        paw.logout()
        refs = saved["references"]
        print(f"Exported {saved['name']!r} ({saved['path']}) to {out}")
        print(f"  {len(refs)} task assets, {len(saved['unresolved'])} without a known path")
        for r in refs[:40]:
            print(f"    {r['type']!s:12} {r['path']}")
        perms = saved["permissions"]
        print(f"  permissions: {len(perms.get('entries', []))} entries, {len(perms.get('unknown', []))} unnamed")
        return

    plan = paw.applications.plan_import(args.what, skip_missing_groups=args.skip_missing_groups)
    paw.logout()
    found = [r for r in plan.references if r["target_id"]]
    print(f"Plan for {plan.name!r} ({plan.path}) on {args.env or 'this PAW'}: nothing is written")
    there = f"yes, id {plan.exists}: an import would update it" if plan.exists else "no: an import would create it"
    print(f"  application already there: {there}")
    total = len(plan.references) + sum("path unknown" in m for m in plan.missing_assets)
    print(f"  task assets found by path: {len(found)} of {total}")
    same = sum(1 for r in found if r["source_id"] == r["target_id"])
    print(f"    with the same id as the source: {same} (all of them when planning on the source PAW)")
    if plan.missing_assets:
        print(f"\nMISSING assets ({len(plan.missing_assets)}): import them first (package_import.py)")
        for path in plan.missing_assets[:40]:
            print(f"    {path}")
    if plan.missing_principals:
        print(
            f"\nMISSING groups ({len(plan.missing_principals)}): create them first, or plan with --skip-missing-groups"
        )
        for who in plan.missing_principals[:40]:
            close = plan.group_suggestions.get(who.split(":", 1)[1])
            print(f"    {who}" + (f"   (close names here, to check: {'; '.join(close)})" if close else ""))
    if plan.skipped_groups:
        print(f"\nGroups missing on this PAW, LEFT OUT (--skip-missing-groups) ({len(plan.skipped_groups)}):")
        for who in plan.skipped_groups:
            close = plan.group_suggestions.get(who.split(":", 1)[1])
            print(f"    {who}" + (f"   (close names here, to check: {'; '.join(close)})" if close else ""))
    if plan.affected_tasks:
        print(f"\nTasks that lose a group ({len(plan.affected_tasks)}):")
        for line in plan.affected_tasks[:40]:
            print(f"    {line}")
    if plan.unassigned_tasks:
        print(f"\nWARNING: without the missing groups, {len(plan.unassigned_tasks)} task groups have NOBODY assigned:")
        for name in plan.unassigned_tasks:
            print(f"    {name}")
    if plan.skipped_users:
        print(f"\nUsers not found on this PAW, left out of the application ({len(plan.skipped_users)}):")
        for who in plan.skipped_users[:40]:
            print(f"    {who}")
    if plan.unnamed_on_source:
        print(
            f"\n{len(plan.unnamed_on_source)} ids in the permissions have no name on the source PAW either "
            "(deleted accounts?); left out:"
        )
        for who in plan.unnamed_on_source[:20]:
            print(f"    {who}")
    out = Path(args.what) / "plan_definition.json"
    out.write_text(json.dumps(plan.definition, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nDefinition with this PAW's ids: {out}")
    print("Ready to import" if plan.ok else "Not ready: see what is missing above")


if __name__ == "__main__":
    main()
