"""Export a Workspace application, plan its import into another PAW, or create it there (create --apply).

Usage (session login, PAW_USER):

    python examples/application_package.py export <app id> --env UAT        # -> packages/apps/<name>/
    python examples/application_package.py plan packages/apps/<name> --env DEV
    python examples/application_package.py plan packages/apps/<name> --env DEV --map-folder "shared/A=shared/Test/A"
        # --map-folder: the assets of folder A were delivered under shared/Test/A
    python examples/application_package.py create packages/apps/<name> --env DEV --name "Test copy" [--apply]
        # the application (closed), its permissions, its sections, their tasks; nobody notified
    python examples/application_package.py update packages/apps/<name> --env DEV --name "Test copy" [--apply]
    python examples/application_package.py restore dumps/app_backup_<time>/application_<id>.json --env DEV [--apply]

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

from pypaw.applications import folder_mapper, safe_name


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("export", "plan", "create", "update", "restore"))
    parser.add_argument("what", help="export: the application id; plan: the exported directory")
    parser.add_argument(
        "--skip-missing-groups",
        action="store_true",
        help="plan: leave out groups missing on the target instead of stopping (tasks and rights lose them)",
    )
    parser.add_argument(
        "--name", help="create: name of the new application (default: the source's); update: the application to change"
    )
    parser.add_argument(
        "--map-folder",
        action="append",
        default=[],
        metavar="SOURCE=TARGET",
        help="plan/create/update: look for the assets of SOURCE folder under TARGET (repeatable)",
    )
    parser.add_argument("--no-remap", action="store_true", help="plan/create: keep TM1 instance names unchanged")
    parser.add_argument(
        "--delete-extra-sections", action="store_true", help="update: remove sections the source does not have"
    )
    parser.add_argument("--resume", metavar="APP_ID", help="create: carry on with an application a failed create made")
    parser.add_argument("--keep-me", action="store_true", help="create: stay in the participants at the end")
    parser.add_argument("--apply", action="store_true", help="create: really create it (after confirmation)")
    parser.add_argument("--out", type=Path, help="export: directory (default packages/apps/<name>)")
    envconfig.add_arguments(parser)
    args = parser.parse_args()
    paw = connect()

    if args.action == "restore":
        restore(paw, Path(args.what), args)
        paw.logout()
        return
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

    rename = None
    if args.env and not args.no_remap:
        rename = envconfig.naming(envconfig.load(args.config)).renamer(args.env)
    folders = {}
    for item in args.map_folder:
        source, sep, target = item.partition("=")
        if not sep or not source.strip() or not target.strip():
            parser.error(f"--map-folder takes SOURCE=TARGET, not {item!r}")
        folders[source] = target
    plan = paw.applications.plan_import(
        args.what,
        rename_path=folder_mapper(folders) if folders else None,
        skip_missing_groups=args.skip_missing_groups,
        rename_instance=rename,
    )
    if args.action == "update":
        update(paw, plan, args)
        paw.logout()
        return
    if args.action == "create":
        create(paw, plan, args)
        paw.logout()
        return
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
    if plan.dropped_tabs:
        print("\nTasks whose saved tab is not in the target book (they will open on the first tab):")
        for line in plan.dropped_tabs:
            print(f"    {line}")
    if plan.instances:
        print("\nTM1 instances in the sections' data scopes:")
        for old, new in plan.instances:
            print(f"    {old} -> {new}")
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


def create(paw, plan, args):
    """Create the application on this PAW: application (closed), sections, tasks, permissions."""
    from pypaw.applications import ApplicationImportError

    steps = paw.applications.import_application(plan, name=args.name, dry_run=True)
    body, rights = steps["create"]["post"], steps["create"]["permissions"]
    content = body["planContent"]
    sections = [u for phase in steps["sections"]["patch"][0]["value"] for u in phase["workUnits"]]
    tasks = sum(len(op["value"]) for op in steps["tasks"]["patch"])
    print(f"Would create application {body['name']!r} on {args.env or 'this PAW'}, closed, nobody notified:")
    people = content.get("participants", {})
    print(
        f"  1. the application: {len(people.get('users', []))} participant users, "
        f"{len(people.get('groups', []))} groups, logo {len(content.get('logo', '')):,} chars"
    )
    if steps["create"]["added_me"]:
        print("     you are added to the participants (PAW refuses an application without the logged-in user);")
        print("     taken out again at the end" + (" (--keep-me: no)" if args.keep_me else ", if PAW lets it"))
    print(f"  2. {len(sections)} sections: " + ", ".join(str(u.get("name")) for u in sections[:10]))
    print(f"  3. {tasks} tasks in {len(steps['tasks']['patch'])} sections")
    print(f"  4. its permissions, last: inherit={rights['inherit']}, {len(rights['add_permissions'])} entries")
    print("  Not copied: announcements, the plan's run state (open/submitted tasks, history).")
    if not plan.ok:
        raise SystemExit("Not ready (missing assets or groups, see `plan`): nothing created.")
    if not args.apply:
        print("\nDry run: nothing was sent. Add --apply to create it (use --name for a test copy).")
        return
    what = f"Carry on with application {args.resume}" if args.resume else f"Create {body['name']!r}"
    answer = input(f"\n{what} on {args.env}? Type yes to continue: ")
    if answer.strip().lower() != "yes":
        print("Cancelled, nothing was created.")
        return
    try:
        done = paw.applications.import_application(
            plan, name=args.name, dry_run=False, keep_me=args.keep_me, resume_id=args.resume
        )
    except ApplicationImportError as e:
        new_id = (e.steps.get("create") or {}).get("id")
        print(f"\nFAILED: {e.message}")
        if new_id:
            print(f"Done before the failure: {', '.join(e.steps['done'])}. The application exists (id {new_id}):")
            print(f"  carry on with: the same command plus --resume {new_id}")
            print(f"  or delete {body['name']!r} in Applications and Plans and run create again.")
        else:
            print("Nothing was created.")
        raise SystemExit(1) from None
    print(f"\nCreated {body['name']!r}, id {done['create']['id']}: {', '.join(done['done'])}")
    print(f"  you: {done['me']}")
    print("Check it in Applications and Plans; delete it there when the test is over.")


def update(paw, plan, args):
    """Align the existing application with the package; dry run unless --apply."""
    from datetime import datetime

    if not args.name:
        raise SystemExit("update needs --name: the exact name of the application to change on this PAW.")
    upd = paw.applications.plan_update(plan, delete_extra_sections=args.delete_extra_sections, name=args.name)
    report = upd["sections"]
    print(f"Would update application {args.name!r} (id {upd['app_id']}) on {args.env or 'this PAW'}, nobody notified:")
    print(f"  application fields changed: {', '.join(op['path'] for op in upd['application_ops']) or 'none'}")
    print(
        f"  sections aligned: {len(report['aligned'])}, added: {len(report['added'])}, "
        f"kept (target only): {len(report['kept'])}, removed: {len(report['removed'])}"
    )
    for title in ("added", "kept", "removed"):
        for name in report[title]:
            print(f"    {title:8} {name}")
    print(f"  permissions: {len(upd['permissions']['add_permissions'])} entries added (none removed: not supported)")
    if report["in_progress"]:
        print(
            f"\nWARNING: {len(report['in_progress'])} sections that change have open or submitted tasks on the "
            "target; their progress may be lost:"
        )
        for name in report["in_progress"]:
            print(f"    {name}")
    if upd["untested"]:
        print("\nNot proven by the page's requests (first time through pypaw):")
        for line in upd["untested"]:
            print(f"    {line}")
    if not plan.ok:
        raise SystemExit("Not ready (missing assets or groups, see `plan`): nothing sent.")
    if not args.apply:
        print("\nDry run: nothing was sent. Add --apply to update it (a full backup is saved first).")
        return
    answer = input(f"\nUpdate {args.name!r} on {args.env}? Type yes to continue: ")
    if answer.strip().lower() != "yes":
        print("Cancelled, nothing was sent.")
        return
    backup = Path("dumps") / f"app_backup_{datetime.now():%Y%m%d_%H%M%S}"
    result = paw.applications.update(upd, backup)
    print(f"Updated (job status {result.get('status') or 'unknown'}); previous version saved in {backup}")
    print(f"Undo with: restore {next(backup.glob('application_*.json'))} --env {args.env} [--apply]")


def restore(paw, backup_file, args):
    """Bring an application back to the state an update saved; dry run unless --apply."""
    from datetime import datetime

    upd = paw.applications.plan_restore(backup_file)
    report = upd["sections"]
    print(f"Would restore application {upd['current'].get('name')!r} (id {upd['app_id']}) from {backup_file}:")
    print(f"  application fields: {', '.join(op['path'] for op in upd['application_ops']) or 'none'}")
    print(
        f"  sections put back: {len(report['aligned'])}, re-added: {len(report['added'])}, "
        f"removed (not in the backup): {len(report['removed'])}"
    )
    for title in ("added", "removed"):
        for name in report[title]:
            print(f"    {title:8} {name}")
    print("  permissions added by the update are NOT taken away")
    if upd["untested"]:
        print("Not proven by the page's requests: " + "; ".join(upd["untested"]))
    if not args.apply:
        print("\nDry run: nothing was sent. Add --apply to restore it (the current state is saved first).")
        return
    if input("\nRestore it? Type yes to continue: ").strip().lower() != "yes":
        print("Cancelled, nothing was sent.")
        return
    backup = Path("dumps") / f"app_backup_{datetime.now():%Y%m%d_%H%M%S}"
    paw.applications.update(upd, backup)
    print(f"Restored; the state before the restore is saved in {backup}")


if __name__ == "__main__":
    main()
