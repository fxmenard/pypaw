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

from pypaw import PAWRestException
from pypaw.access import TemporaryAccess, ensure_access_for_plan, restore_access
from pypaw.package import (
    apply_import,
    load_manifest,
    plan_import,
    resolve_folder_id,
    restore_deleted,
    restore_permissions,
    verify_permissions,
)
from pypaw.permissions import (
    SECURE,
    Principals,
    full_control_holders,
    principals_of_current_user,
    rights_of,
)

DUMPS = Path("dumps")


def warn_without_full_control(paw, principals, target):
    """Say so when the logged-in user lacks Full control where the permissions would go."""
    mine = principals_of_current_user(paw, principals)
    if mine is None:
        print("\nNote: could not tell whether you hold Full control on the target.")
        return
    folder = target.strip("/")
    while folder:
        try:
            folder_id = resolve_folder_id(paw, folder)
        except PAWRestException:
            folder_id = None
        if not folder_id:
            folder = folder.rpartition("/")[0]  # not created yet: its parent decides
            continue
        effective = paw.content.get_permissions(folder_id, effective=True)
        if SECURE not in rights_of(effective, mine):
            print(
                f"\nWARNING: you lack Full control on {folder!r}: PAW will not let you set permissions there. "
                "See docs/permissions.md (or run audit_permissions.py)."
            )
            holders = full_control_holders(effective, principals)
            groups = [h.split(":", 1)[1] for h in holders if h.startswith("group:")]
            if groups:
                print(f"  Groups with Full control there: {', '.join(groups)}.")
                print("  An administrator who manages groups can join one of them (see docs/permissions.md).")
            elif holders:
                print(f"  Only named users hold Full control there: {', '.join(h.split(':', 1)[1] for h in holders)}.")
        return
    print("\nNote: could not read the target folder's permissions to check your Full control.")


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
    if args.restore_permissions:
        paw = connect()
        failed = restore_permissions(paw, args.restore_permissions)
        paw.logout()
        print(f"Permissions restored from {args.restore_permissions}; {len(failed)} failed")
        for path in failed:
            print(f"  failed {path}")
        return
    if args.restore_deleted:
        paw = connect()
        failed = restore_deleted(paw, args.restore_deleted)
        paw.logout()
        print(f"Recreated from {args.restore_deleted} (with new ids); {len(failed)} failed")
        for path in failed:
            print(f"  failed {path}")
        return
    if args.restore_access:
        paw = connect()
        failed = restore_access(paw, args.restore_access)
        paw.logout()
        print(f"{len(failed)} failed" + (f": {failed}" if failed else "; all permissions put back"))
        return
    if args.package is None:
        parser.error("the package directory is required")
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
    try:
        actions = plan_import(
            paw,
            args.package,
            target,
            rename,
            known,
            overwrite=not args.keep_existing,
            principals=principals,
            permission_mode=args.permissions_mode,
            users=not args.groups_only,
            delete_missing=args.delete_missing,
        )
    except ValueError as e:
        raise SystemExit(f"Refused: {e}. Nothing written.") from None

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
    if args.grant_access:
        principals = principals or Principals.load(paw)
        preview = TemporaryAccess(paw, principals, DUMPS / "unused.json", dry_run=True)
        print("\nAccess (--grant-access): folders and assets where you lack Full control now")
        ensure_access_for_plan(preview, paw, target, actions)
        print(f"  {len(preview.grants)} to grant (fewer if some inherit from those above)")
    elif principals is not None and any(a.kind == "permissions" for a in actions):
        warn_without_full_control(paw, principals, target)
    absent = Counter(m for a in actions for m in a.missing)
    if absent:
        print(f"\nWARNING: {len(absent)} users/groups of the source are unknown on this PAW; their rights are skipped:")
        for who, n in absent.most_common(15):
            print(f"  {n:>5}  {who}")
    changes = [a for a in actions if a.kind == "permissions" and a.target_id]
    if changes:
        print(f"\nPermissions of {len(changes)} existing folders and assets change:")
        for a in changes[:30]:
            print(f"  {a.path}: {a.note}")
    deletes = [a for a in actions if a.kind == "delete"]
    if args.delete_missing:
        print(f"\n{len(deletes)} folders and assets of the target are not in the package and will be DELETED:")
        for a in deletes:
            print(f"  {a.type:10} {a.path}")
        if len(deletes) > args.max_deletes:
            raise SystemExit(
                f"Refused: {len(deletes)} deletions exceed --max-deletes {args.max_deletes}. Nothing written."
            )
    kept = [a for a in actions if a.kind == "keep"]
    if kept:
        print(f"\n{len(kept)} assets of the target are not in the package and are kept:")
        for a in kept[:30]:
            print(f"  {a.path}: {a.note}")
    for a in [a for a in actions if a.kind == "error"][:10]:
        print(f"  error  {a.path}: {a.note}")
    print(f"Details: {plan_file}")

    if args.apply and args.grant_access and type(paw.rest.auth).__name__ != "SessionLogin":
        raise SystemExit("--grant-access needs a session login (set PAW_USER). Nothing was written.")
    if args.apply and args.permissions and type(paw.rest.auth).__name__ != "SessionLogin":
        # PAW writes permissions only through its web UI's endpoint, which refuses OAuth tokens
        raise SystemExit(
            "--permissions --apply needs a session login (set PAW_USER): PAW refuses OAuth "
            "tokens where permissions are written. Nothing was written."
        )
    if not args.apply:
        print("\nDry run: nothing was written. Add --apply to import.")
        paw.logout()
        return
    todo = [a for a in actions if a.kind in ("create-folder", "create", "update", "permissions", "delete")]
    expected = "yes"
    is_prod = config["environments"][args.env].get("suffix", "") == ""
    if is_prod and args.permissions and args.permissions_mode in ("replace", "align") and changes:
        expected = args.env  # replacing permissions in production: type its name, not just yes
    answer = input(f"\nWrite {len(todo)} changes to {target!r} on {args.env}? Type {expected} to continue: ")
    if answer.strip().lower() != expected.lower():
        print("Cancelled, nothing was written.")
        paw.logout()
        return
    if deletes:
        answer = input(f"Also DELETE {len(deletes)} folders and assets listed above? Type delete {len(deletes)}: ")
        if answer.strip().lower() != f"delete {len(deletes)}":
            print("Cancelled, nothing was written.")
            paw.logout()
            return
    backup = DUMPS / f"import_backup_{datetime.now():%Y%m%d_%H%M%S}"

    def progress(i, action):
        if i % 10 == 0:
            print(f"    {i}/{len(todo)} ... {action.path[-70:]}")

    if args.grant_access:
        access_file = DUMPS / f"access_backup_{datetime.now():%Y%m%d_%H%M%S}.json"
        with TemporaryAccess(paw, principals, access_file) as access:
            problem = ensure_access_for_plan(access, paw, target, todo)
            if problem:
                print(f"Stopped before importing: {problem}")
                failed = todo
            else:
                failed = apply_import(
                    paw, args.package, todo, rename, backup_dir=backup, progress=progress, access=access
                )
        if access_file.exists():
            print(
                f"ERROR: some permissions were not put back: retry with --env {args.env} --restore-access {access_file}"
            )
    else:
        failed = apply_import(paw, args.package, todo, rename, backup_dir=backup, progress=progress)
    wrong = verify_permissions(paw, todo)  # at the very end, after temporary access was put back
    paw.logout()
    if wrong:
        print(f"\nERROR: {len(wrong)} permission changes did not hold (read back at the end):")
        for a in wrong[:30]:
            print(f"  {a.path}: {a.note}")
        failed = failed + [a for a in wrong if a not in failed]
    print(f"\nDone: {len(todo) - len(failed)} written, {len(failed)} failed")
    for a in failed[:20]:
        print(f"  {a.kind} {a.path}: {a.note}")
    if kinds["update"] or deletes or any(a.kind == "permissions" and a.target_id for a in todo):
        print(f"Previous versions saved in {backup}")
        if (backup / "deleted").exists():
            print(f"Recreate what was deleted (new ids) with: --env {args.env} --restore-deleted {backup}")
        if (backup / "permissions").exists():
            print(f"Undo permission changes with: --env {args.env} --restore-permissions {backup}")

    if (args.grant_access and access_file.exists()) or failed:
        raise SystemExit(1)  # something did not hold: details above


if __name__ == "__main__":
    main()
