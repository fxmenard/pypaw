# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Security
- `paw.rest` refuses absolute URLs on another server, so credentials are only ever sent
  to the PAW you connected to.
- The OAuth token cache is created readable by its owner only from the start (mode
  0600 under a temporary name, then moved into place), instead of being restricted
  just after it was written. The README explains how to keep it private on Windows.

### Fixed
- `cleanup_instances.py --grant-access`: a PAW administrator can repair assets in folders
  closed to them; permissions are put back at the end.
- Every example script now honours `--env NAME`; some (`find_applications.py`,
  `inspect_asset.py`, ...) ignored it and asked for `PAW_HOST`.
- Backups taken during `--grant-access` (permissions before a change, deleted assets) now
  hold the permissions as they were before the temporary grant, so undoing never brings
  the administrator's Full control back.

### Added
- `paw.applications` (`pypaw.applications`): Workspace applications (Applications and
  Plans), read through the undocumented `/plan-service/api/v1` the PAW page uses. List,
  read, export (definition, logo, permissions by name, path of every asset a task opens)
  and `plan_import()`, which finds those assets by path and users and groups by name on
  another PAW and reports what is missing. `create()` (dry run by default) creates the
  application without its tasks, as the PAW page does, then sets its permissions;
  `add_sections()` (dry run by default, nobody notified) adds its sections without tasks.
  `plan_import(rename_path=folder_mapper({...}))` (`--map-folder SOURCE=TARGET`) finds the
  assets under another folder of the target. `plan_import(rename_instance=)` renames the TM1 instances of the sections' data scopes.
  `add_tasks()` fills each section with its tasks (asset ids of the target; a book's saved
  tab is kept only if the target book has it), and `import_application()` chains all
  steps, dry run by default. `plan_update()` / `update()` align an existing application
  (sections matched by name; sections only on the target kept unless asked; a full backup
  first; warns about sections with tasks in progress; lists the steps the PAW page was not
  seen doing). The application to change is named explicitly (`--name`) and keeps its
  name; `plan_restore()` (`restore BACKUP`) undoes an update from its backup. Examples: `find_applications.py`
  (list and summarize), `application_package.py export|plan`.
- `paw.packages` (`pypaw.packages.PackageService`): package export and import as a
  library API. `plan()` returns an `ImportPlan` to inspect (counts, permission changes,
  deletions, assets kept, missing users and groups, folders needing access) without
  writing; `apply()` returns an `ImportResult` (written, failed, permissions that did not
  hold, backup and access files) and never prints or asks. Temporary access, deletions
  and permissions happen only when asked; `apply()` refuses more deletions than
  `max_deletes` and permission writes without a session login. `restore_permissions`,
  `restore_deleted` and `restore_access` undo. The example scripts are now thin wrappers
  over it, with the same options.
- `--restore-deleted` is a dry run unless `--apply` (then asks for confirmation), works with
  `--grant-access` for folders closed to the administrator, and reports each item
  (`PackageService.restore_deleted` returns a `RestoreResult`). The command printed after
  an import now carries `--grant-access` and `--apply` when needed.
- `InstanceNaming.renamer(env)` and `usersync.tm1_services(paw)`.
- `package_import.py --delete-missing` (library: `plan_import(delete_missing=True)`):
  folders and assets under the target that the package does not have are deleted.
  Off by default. The plan lists each one; a separate confirmation names the count;
  `--max-deletes` (20) caps it; content and permissions are backed up first and an
  asset that cannot be backed up is not deleted; deletions run last, only if every
  other change succeeded; refused when the package lists unreadable assets.
  `--restore-deleted DIR` recreates them, with new ids (favourites and links to the
  old ids do not follow).
- `pypaw.access.TemporaryAccess` and `package_import.py --grant-access`: a PAW
  administrator (such as a migration service account with no group) takes Full control
  where it lacks it, and the exact permissions and inheritance are put back afterwards,
  even after an error. `--restore-access FILE` finishes an interrupted run. Opt-in only.
- `pypaw.usersync` (read only): compare PAW users and groups with TM1 databases, TM1
  being the reference (the union of the databases read). Rules map TM1 groups to PAW
  groups, many to many, cumulative, optionally per database. An unreadable database is
  reported and nobody is then classed as gone. `suggest_rules` drafts rules from the
  members groups share, weighing specificity (lift), leaving out groups most users are
  in and folding scopes into pattern rules; `explain_paw_groups` gives, per PAW group,
  the few TM1 groups whose union reproduces its members. `role_families` folds TM1 groups sharing a prefix (a role) into pattern rules towards
  global PAW groups, reused when members match or proposed as new. `GroupFilter` leaves personal groups (named after one user) and excluded databases
  (archives) out of drafted rules, their users still counting as present. `save_snapshot` /
  `load_snapshot` keep what was read. `examples/compare_users.py` (`--all-tm1`,
  `--families`, `--exclude-instances`, `--suggest`, `--explain`, `--snapshot`).
- README badges: CI, PyPI version, Python versions; a compatibility table of what was
  run against a live PAW, per login mode; how pypaw relates to TM1py.
- `OAuthAuthorizationCode(interactive=False)` / `PAWService(..., interactive=False)`:
  unattended scripts fail with a clear message instead of opening a browser when no
  token can be refreshed.
- Session login logs in again, once, when PAW ends the session during a long run (401).
- CI also tests Python 3.12.

### Fixed
- Groups read from the user admin API get their name and id (`displayName`, `groupId`
  on PAW 2.1.25); they had none, so groups could not be found by name and the caller's
  own groups were missed when checking Full control.
- `GroupService.get_users` and `UserService.get_groups` read every page (PAW pages user
  lists by 200), so large groups are no longer cut short.

### Changed
- Import defaults, for delivery from one environment to another: assets of the package
  replace those of the target (`--keep-existing` skips them), assets only in the target
  are kept, and the permissions of existing folders and assets are aligned on the
  package (`permission_mode="align"`, which removes nothing where a principal is
  missing on the target). The plan names the users and groups added and removed, and
  lists the kept assets whose folder's permissions change. Previous defaults:
  `--keep-existing --permissions-mode new`.

## [0.1.0a2] - 2026-12-26

### Changed
- Permissions are written through the request PAW's web UI sends (undocumented
  `bulkpermissions` endpoint, one asset, not recursive) instead of
  `PUT .../permissions`, which PAW 2.1.25 accepts but empties. Validated with a session
  login; PAW refuses OAuth tokens there, so `package_import.py --permissions --apply`
  stops before writing under OAuth.
- `--permissions-mode merge` on an asset that inherits copies the inherited rights as
  explicit entries, then cuts inheritance.

### Added
- `show_permissions.py` prints rights by user login and group name and leaves out the
  principals without any right; `--raw` prints PAW's answers unchanged.
- `examples/test_permission_write.py` checks permission writes on a throwaway folder.
- Packages can carry permissions (`export_package(..., permissions=True)`, then
  `plan_import(..., principals=Principals.load(target))`): saved by user login and group
  name, applied by id on the target, unknown users/groups reported and skipped; the start
  folder keeps its effective permissions. `ContentService.set_permissions`.
  Existing assets keep their permissions unless `permission_mode="merge"` (add, never
  remove) or `"replace"`; `users=False` keeps group rights only; changes to existing
  assets are backed up and undone with `restore_permissions`. Users and groups missing on
  the target are skipped and the rest applied as in the source (least privilege);
  inheritance is only kept when none of them exists, so nothing ends up admin-only.
- `docs/permissions.md`: PAW's permission rules, how to get Full control, what is
  documented, observed or untested. `examples/audit_permissions.py` (read only): who
  holds Full control under a folder and where you do not.
- `permissions.principals_of_current_user` and `rights_of`: the caller's own rights.
- `examples/package_export.py --permissions`, `examples/package_import.py --permissions`,
  `examples/show_permissions.py`, `examples/list_databases.py`.

### Fixed
- Package import plans and creates assets by folder id, so it works below the top
  level with OAuth (path lookups there fail on some PAW versions).

## [0.1.0a1] - 2026-12-20

First public alpha.

### Added
- `pypaw.package`: export a Workspace folder and everything under it to a local package
  (manifest + one JSON file per asset, no 100-asset limit), plan its import into another
  folder or PAW with instance remapping, then apply it (existing assets skipped unless
  overwrite; previous versions backed up).
- `examples/cleanup_instances.py --apply`: repairs assets in place (e.g. INSTANCE ->
  INSTANCEUAT), only towards instances that exist on that PAW, with a backup and
  `--restore`.
- `examples/package_export.py` and `examples/package_import.py --env QAL [--apply]`.
- `ContentService.create`/`update` fall back to `/pacontent/v1` like path lookups, and
  strip OData annotations from the content they send.
- `PAWService` entry point with `content`, `databases`, `users` and `groups` services.
- OAuth 2.0 authorization-code flow (PKCE, loopback redirect, refresh, token cache),
  bearer-token and Planning Analytics as a Service API-key authentication.
- `PAWService.tm1(database)`: a TM1py `TM1Service` that goes through PAW.
- Experimental `SessionLogin` (`user=`/`password=`): web-UI style `POST /login` for PAW without OAuth.
- `examples/smoke_test.py`: step-by-step first test against a live PAW.
- Offline test suite (`responses`).
- `examples/list_assets.py` (every asset under a folder, with its type) and
  `examples/probe_path.py` (which URL form a PAW accepts for asset paths).
- `examples/inspect_asset.py` also reports keys that look like a server reference.
- `examples/scan_instance_locations.py`: scans every asset under a folder and lists the
  JSON locations that hold a TM1 instance name (read only).
- `examples/summarize_locations.py`: groups the scanned locations into proposed remap
  categories (replace-value, replace-token, inspect, review-label) without a new scan.
- `pypaw.remap.InstanceNaming` (base name + suffix per environment) and
  `pypaw.remap.remap_instances`: conservative rewrite of instance references (server
  keys, `Servers('...')` in hrefs, first item of `path` lists; never cubes or labels).
- `examples/cleanup_instances.py --env QAL`: dry-run plan of the instance remapping for
  one environment, driven by a local `environments.json`.
- `pypaw.remap.fold_path` and `pypaw.remap.server_like_values` for that analysis.
- Example scripts can keep the session-login password in the OS credential store
  through the optional `keyring` extra (`python examples/connect.py --forget` removes it).

### Fixed
- `fold_path` folds whole UUIDs in generated keys.
- Requests use a 10 s connect timeout, so a wrong host or port fails fast.
- The OAuth loopback wait can be cancelled with Ctrl+C (also on Windows) and gives up
  after 120 s with a clear message.
- Asset paths keep plain `/` in URLs (web servers in front of PAW reject `%2F`).
- Content path lookups below the top level fall back to `/pacontent/v1` with
  double-encoded slashes when `/api/v1/content` answers 404 (seen on PAW 2.1.25).
