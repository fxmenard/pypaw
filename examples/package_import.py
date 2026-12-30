"""Import a package into a Workspace folder, remapping TM1 instances to the target environment.

Usage:

    python examples/package_import.py packages/Sales_20261220 --env QAL            # plan only
    python examples/package_import.py packages/Sales_20261220 --env QAL --to "shared/Sales"
    python examples/package_import.py packages/Sales_20261220 --env QAL --apply    # write

Without --apply nothing is written: the plan (folders and assets to create, update or
skip, and every instance reference rewritten, e.g. SALESDEV -> SALESQAL) is printed
and saved to dumps/import_plan_<ENV>.csv. Assets of the package replace those of the
target (their current content is backed up to dumps/import_backup_<time>/ first);
--keep-existing skips them instead. Assets of the target that are not in the package
are kept, and listed when their folder's permissions change; --delete-missing deletes
them instead (listed in the plan, backed up first, deleted last and only if everything
else succeeded, refused beyond --max-deletes or when the package has unreadable assets;
--restore-deleted DIR recreates them, with new ids). Cubes, titles and
folder names are never rewritten.

With --permissions, the permissions saved by package_export.py --permissions are
applied by user login and group name; users and groups missing on the target are
reported and skipped, the rest applied as in the source (create the missing ones
later, then import again to add their rights). For folders and assets that already
exist on the target, --permissions-mode decides: align (default) copies the package's
permissions, but removes nothing where a user or group of the package is missing on
the target; replace copies them exactly; merge adds without removing; new keeps them.
The plan names the users and groups each change adds and removes.
--groups-only skips rights given to individual users. Permissions changed on existing
assets are backed up first; put them back with --restore-permissions DIR.
Applying permissions needs a session login (PAW_USER): PAW refuses OAuth tokens there.
"""

import argparse
import csv
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

import envconfig
from connect import connect

from pypaw.exceptions import PAWException

DUMPS = Path("dumps")


def warn_without_full_control(paw, principals, target):
    """Say so when the logged-in user lacks Full control where the permissions would go."""
    holders = paw.packages.full_control_holders(target, principals)
    if holders is None:
        return
    print(
        f"\nWARNING: you lack Full control on {target!r} (or the folder above it): PAW will not let you set "
        "permissions there. See docs/permissions.md, or use --grant-access if you are a PAW administrator."
    )
    groups = [h.split(":", 1)[1] for h in holders if h.startswith("group:")]
    if groups:
        print(f"  Groups with Full control there: {', '.join(groups)}.")
    elif holders:
        print(f"  Only named users hold Full control there: {', '.join(h.split(':', 1)[1] for h in holders)}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("package", type=Path, nargs="?")
    parser.add_argument("--env", required=True, help="target environment, as named in environments.json")
    parser.add_argument("--to", help="target folder (default: the folder the package was exported from)")
    parser.add_argument("--config", default="environments.json")
    parser.add_argument(
        "--keep-existing", action="store_true", help="skip assets that already exist (default: replace them)"
    )
    parser.add_argument("--overwrite", action="store_true", help=argparse.SUPPRESS)  # now the default
    parser.add_argument(
        "--delete-missing",
        action="store_true",
        help="delete folders and assets under the target that the package does not have (backed up first)",
    )
    parser.add_argument("--max-deletes", type=int, default=20, help="refuse --delete-missing beyond this count")
    parser.add_argument("--restore-deleted", type=Path, metavar="BACKUP_DIR", help="recreate what was deleted")
    parser.add_argument("--no-remap", action="store_true", help="import the content unchanged")
    parser.add_argument("--permissions", action="store_true", help="also apply the permissions saved in the package")
    parser.add_argument(
        "--permissions-mode",
        choices=("align", "replace", "merge", "new"),
        default="align",
        help="for folders and assets that already exist: copy the package's (align, the default, removes nothing "
        "where a principal is missing), copy exactly (replace), add (merge) or keep theirs (new)",
    )
    parser.add_argument("--groups-only", action="store_true", help="skip rights given to individual users")
    parser.add_argument("--restore-permissions", type=Path, metavar="BACKUP_DIR", help="undo permission changes")
    parser.add_argument(
        "--grant-access",
        action="store_true",
        help="PAW administrators: take Full control where missing for the import, then put the permissions back",
    )
    parser.add_argument(
        "--restore-access",
        type=Path,
        metavar="FILE",
        help="put back permissions saved by an interrupted --grant-access",
    )
    parser.add_argument("--apply", action="store_true", help="write to PAW (after confirmation)")
    args = parser.parse_args()

    config = envconfig.load(args.config)
    envconfig.use(config, args.env)
    naming = envconfig.naming(config)
    if args.restore_permissions or args.restore_deleted or args.restore_access:
        paw = connect()
        if args.restore_permissions:
            failed = paw.packages.restore_permissions(args.restore_permissions)
            print(f"Permissions restored from {args.restore_permissions}; {len(failed)} failed")
        elif args.restore_deleted:
            if args.apply:
                preview = paw.packages.restore_deleted(args.restore_deleted, dry_run=True)
                todo = [e for e in preview.entries if e["status"] == "would recreate"]
                for e in todo:
                    print(f"  would recreate {e['type']:10} {e['path']}  ({e['note']})")
                if todo and input(f"Recreate {len(todo)} on {args.env}? Type yes to continue: ").strip() != "yes":
                    print("Cancelled, nothing was written.")
                    paw.logout()
                    return
            result = paw.packages.restore_deleted(
                args.restore_deleted, dry_run=not args.apply, grant_access=args.grant_access, log=print
            )
            for e in result.entries:
                print(f"  {e['status']:15} {e['type']:10} {e['path']}" + (f"  ({e['note']})" if e["note"] else ""))
            if not args.apply:
                print("\nDry run: nothing was written. Add --apply to recreate them (with new ids).")
            if result.access_file:
                print(f"ERROR: permissions not put back: --env {args.env} --restore-access {result.access_file}")
            failed = [e["path"] for e in result.failed]
            if failed or result.access_file:
                paw.logout()
                raise SystemExit(1)
            paw.logout()
            return
        else:
            failed = paw.packages.restore_access(args.restore_access, log=print)
            print(f"{len(failed)} failed" + ("" if failed else "; all permissions put back"))
        for path in failed:
            print(f"  failed {path}")
        paw.logout()
        return
    if args.package is None:
        parser.error("the package directory is required")

    paw = connect()
    databases = {d.name for d in paw.databases.get_all() if d.name}
    bases = {naming.split(n)[0] for n in databases}
    known = {naming.rename(b, env) for b in bases for env in config["environments"]}
    try:
        plan = paw.packages.plan(
            args.package,
            args.to,
            rename=None if args.no_remap else naming.renamer(args.env),
            known=known,
            overwrite=not args.keep_existing,
            permissions=args.permissions,
            permission_mode=args.permissions_mode,
            users=not args.groups_only,
            delete_missing=args.delete_missing,
            grant_access=args.grant_access,
        )
    except (ValueError, PAWException) as e:
        raise SystemExit(f"Refused: {e}. Nothing written.") from None
    where = f"{args.env} on {os.environ['PAW_HOST']}"
    n_assets = sum(1 for a in plan.of_kind("create", "update", "skip", "error") if a.type != "permissions")
    print(f"Planning {n_assets} assets from {args.package} into {plan.target!r} ({where})")

    moves = Counter((c.old_instance, c.new_instance) for a in plan.actions for c in a.changes)
    missing = sorted({new for _, new in moves if new.lower() not in {d.lower() for d in databases}})
    DUMPS.mkdir(exist_ok=True)
    plan_file = DUMPS / f"import_plan_{args.env}.csv"
    with plan_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["action", "path", "type", "remapped", "left_as_is", "note", "missing_on_target"])
        for a in plan.actions:
            remapped = "; ".join(f"{c.path_str}: {c.old_instance}->{c.new_instance}" for c in a.changes)
            writer.writerow([a.kind, a.path, a.type, remapped, len(a.warnings), a.note, "; ".join(a.missing)])

    print("\nPlan: " + ", ".join(f"{n} {k}" for k, n in Counter(plan.counts()).most_common()))
    for (old, new), n in moves.most_common(20):
        print(f"  {n:>5}  {old} -> {new}")
    if missing:
        print(f"\nWARNING: these target instances do not exist on this PAW: {', '.join(missing)}")
    if args.grant_access:
        print("\nAccess (--grant-access): folders and assets where you lack Full control now")
        for path in plan.access_needed:
            print(f"  would grant you Full control on {path}")
        print(f"  {len(plan.access_needed)} to grant (fewer if some inherit from those above)")
    elif plan.of_kind("permissions"):
        warn_without_full_control(paw, plan.principals, plan.target)
    if plan.missing_principals:
        print(
            f"\nWARNING: {len(plan.missing_principals)} users/groups of the source are unknown on this PAW; "
            "their rights are skipped:"
        )
        for who, n in Counter(plan.missing_principals).most_common(15):
            print(f"  {n:>5}  {who}")
    if plan.permission_changes:
        print(f"\nPermissions of {len(plan.permission_changes)} existing folders and assets change:")
        for a in plan.permission_changes[:30]:
            print(f"  {a.path}: {a.note}")
    if args.delete_missing:
        print(f"\n{len(plan.deletes)} folders and assets of the target are not in the package and will be DELETED:")
        for a in plan.deletes:
            print(f"  {a.type:10} {a.path}")
        if len(plan.deletes) > args.max_deletes:
            raise SystemExit(
                f"Refused: {len(plan.deletes)} deletions exceed --max-deletes {args.max_deletes}. Nothing written."
            )
    if plan.kept:
        print(f"\n{len(plan.kept)} assets of the target are not in the package and are kept:")
        for a in plan.kept[:30]:
            print(f"  {a.path}: {a.note}")
    for a in plan.errors[:10]:
        print(f"  error  {a.path}: {a.note}")
    print(f"Details: {plan_file}")

    if not args.apply:
        print("\nDry run: nothing was written. Add --apply to import.")
        paw.logout()
        return
    is_session = type(paw.rest.auth).__name__ == "SessionLogin"
    if not is_session and (args.grant_access or plan.of_kind("permissions")):
        raise SystemExit("Writing permissions needs a session login (set PAW_USER). Nothing was written.")
    todo = plan.changes
    expected = "yes"
    is_prod = config["environments"][args.env].get("suffix", "") == ""
    if is_prod and args.permissions and args.permissions_mode in ("replace", "align") and plan.permission_changes:
        expected = args.env  # changing existing permissions in production: type its name, not just yes
    answer = input(f"\nWrite {len(todo)} changes to {plan.target!r} on {args.env}? Type {expected} to continue: ")
    if answer.strip().lower() != expected.lower():
        print("Cancelled, nothing was written.")
        paw.logout()
        return
    if plan.deletes:
        answer = input(
            f"Also DELETE {len(plan.deletes)} folders and assets listed above? Type delete {len(plan.deletes)}: "
        )
        if answer.strip().lower() != f"delete {len(plan.deletes)}":
            print("Cancelled, nothing was written.")
            paw.logout()
            return
    backup = DUMPS / f"import_backup_{datetime.now():%Y%m%d_%H%M%S}"

    def progress(i, action):
        if i % 10 == 0:
            print(f"    {i}/{len(todo)} ... {action.path[-70:]}")

    result = paw.packages.apply(plan, backup, max_deletes=args.max_deletes, progress=progress, log=print)
    paw.logout()
    print(f"\nDone: {result.written} written, {len(result.failed)} failed")
    for a in result.failed[:20]:
        print(f"  {a.kind} {a.path}: {a.note}")
    if result.not_held:
        print(f"\nERROR: {len(result.not_held)} permission changes did not hold (read back at the end):")
        for a in result.not_held[:30]:
            print(f"  {a.path}: {a.note}")
    if backup.exists():
        print(f"Previous versions saved in {backup}")
        if (backup / "deleted").exists():
            grant = " --grant-access" if args.grant_access else ""
            print(
                f"Recreate what was deleted (new ids) with: --env {args.env}{grant} --restore-deleted {backup} --apply"
            )
        if (backup / "permissions").exists():
            print(f"Undo permission changes with: --env {args.env} --restore-permissions {backup}")
    if result.access_file:
        print(f"ERROR: some permissions were not put back: --env {args.env} --restore-access {result.access_file}")
    if not result.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
