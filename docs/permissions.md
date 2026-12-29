# Permissions in Planning Analytics Workspace

pypaw can read asset permissions on any PAW, carry them in a package by name, and
apply them on another PAW with a session login (see
[how pypaw writes permissions](#how-pypaw-writes-permissions)). This page explains PAW's rules
and how to work with them, whatever the installation.

Each statement is labelled:

- **[IBM]**: from IBM's documentation, linked.
- **[Observed]**: seen on PAW Local 2.1.25. Other releases may differ.
- **[Untested]**: what should work from the rules above. Nobody has tried it yet.

## How PAW decides who may change permissions

- **[IBM]** Changing an asset's permissions needs Full control on it. Only PAW
  administrators can change the permissions on the root of the Shared folder.
  ([Set permissions in Planning Analytics Workspace](https://www.ibm.com/support/pages/set-permissions-planning-analytics-workspace))
- **[IBM]** A folder or asset inherits its parent's permissions until "Inherit
  permissions from folder" is cleared. It then keeps only its own.
- **[Observed]** Being a PAW administrator, even an environment administrator, gives
  no Full control below the root of `/shared`. A folder that cuts inheritance without
  granting you Full control cannot be opened by you, administrator or not. An
  administrator can still change its permissions, though (see option 4 below).
- **[Observed]** The REST API calls Full control `secure`. The rights are `list`,
  `open`, `write`, `manage` and `secure`.

## Ids: the same user has two

- **[Observed]** Permissions name users and groups by ids of 24 hex digits. The user
  admin API (`/api/v1/useradmin`) uses other, shorter ids.
- **[Observed]** `GET /api/v1/content/users` (`id`, `name`, `wa-user-id`) and
  `GET /api/v1/content/groups` (`id`, `name`) link the two. `wa-user-id` is the user
  admin id. pypaw uses them (`Principals.load`).
- **[Observed]** These ids differ from one PAW to another. Packages therefore store
  user logins and group names, and pypaw finds the ids again on the target.

## Getting Full control where you need it

Pick the lightest option that works on your installation:

1. **A permanent admin group on the root of `/shared`** (recommended).
   - Create a group, for example "PAW content admins", holding the administrators and
     the service account used for automation.
   - As a PAW administrator, give this group Full control on the root of `/shared`.
   - **[IBM]** Every folder that inherits then gets Full control for the group.
2. **Folders that cut inheritance.**
   - Their owner, someone with Full control there, must add the admin group once.
   - Run `examples/audit_permissions.py "shared/..."` to list these folders, who holds
     Full control in each, and whether you do. It only reads.
3. **Joining a group that already has Full control** **[Observed]**.
   - When a folder grants Full control to a group, an administrator who can manage
     groups can add themselves to it and gets access to the folder and its assets.
     Tried by hand in the PAW UI, PAW 2.1.25.
   - It only helps where a group, not just named users, holds Full control.
   - For automation, add the migration service account to these groups beforehand,
     on purpose and with the groups' owners' agreement, rather than during a run.
   - `examples/package_import.py` and `examples/audit_permissions.py` name the groups
     holding Full control where you lack it. pypaw never adds an account to a group by
     itself: raising an account's rights stays a human decision.
4. **Granting yourself Full control on the folder** **[Observed]**.
   - In the PAW UI, an administrator could edit the permissions of a folder they could
     not open, add themselves with Full control, and then open the folder and its assets
     (folder applying its permissions to its contents, PAW 2.1.25).
   - This changes the folder's own permissions, and adding a principal cuts
     inheritance. Note the permissions and the inheritance setting first, and put them
     back afterwards: removing yourself does not restore inheritance.
   - pypaw automates this, on request only: see
     [A service account that is a PAW administrator](#a-service-account-that-is-a-paw-administrator).

## A service account that is a PAW administrator

In TM1, an ADMIN user can do everything. PAW gives its administrators no rights on folders
below the root of `/shared`, but lets them change the permissions of any folder. pypaw can
use that so that one migration service account, a PAW administrator with no group at all,
can carry out every import:

```
python examples/package_import.py packages/Sales --env QAL --grant-access          # lists what it would grant
python examples/package_import.py packages/Sales --env QAL --grant-access --apply
python examples/package_export.py "shared/Sales" --env QAL --grant-access
```

With `--grant-access` (library: `pypaw.access.TemporaryAccess`):

- the dry run lists the folders and assets where the account lacks Full control;
- before any change, each one's own permissions and inheritance setting are saved to
  `dumps/access_backup_<time>.json`;
- import: the account gets Full control on the nearest existing target folder, then on
  each existing folder that receives new assets and each existing asset the import
  changes, top down; export: when an asset cannot be read (403), on each folder from the
  start folder down to it and on the asset, then the read is tried again (an asset that inherits gets the rights it
  inherited as its own entries, since adding an entry cuts inheritance);
- at the end, even after an error, the saved permissions are written back, newest first,
  and read back to check they are identical. Permissions the import itself sets on those
  assets are written at that moment instead, without the account;
- if the run is cut short, `--restore-access dumps/access_backup_<time>.json` puts them back.

It needs a session login, as every permission write does. pypaw never does this unless
asked: raising an account's rights stays the caller's decision.

Status:

- **[Observed]** Through the API, on folders the administrator created: granting, putting
  back the exact permissions and restoring inheritance work, and children with their own
  permissions are left untouched (`recursive=false`). Checked with
  `examples/test_self_grant.py`.
- **[Observed]** Through the API, on an existing folder where the administrator had no Full
  control: the grant is accepted and the exact permissions are put back.
- **[Observed]** An administrator without rights can list a closed folder and its
  subfolders, but reading an asset there is refused (HTTP 403). Reading, not listing,
  tells whether access is missing. Exports list every asset refused this way in the
  manifest's `errors`.
- **[IBM]** Full control on a folder does not reach a subfolder or an asset that
  cuts inheritance: each such level needs its own grant, which `--grant-access` does.
- **[Observed]** Through the API, on an existing folder: a dashboard refused (403) became
  readable once the administrator had Full control on the folder and on the subfolder that
  cut inheritance, and was refused again once the exact permissions were put back.
  Checked with `examples/test_grant_existing.py` (`--check` lists, read only, any entry
  left in your name).
- **[Observed]** `package_export.py --grant-access` on such a folder: every asset read
  (17 assets, 6 folders), 4 folders opened and put back, nothing left in the account's
  name afterwards.
- **[Observed]** `package_import.py --permissions --grant-access` into a folder closed to
  the account: every permission change read back at the end as written (24 changes, 0
  failed), the folder's own permissions aligned on the source, nothing left in the
  account's name afterwards.
- **[Observed, probable cause]** Saving a folder's permissions in the PAW UI with "Apply
  permission changes recursively" checked (the default) seems to put every subfolder and
  asset back to inheritance, wiping their own permissions. After such a save, rights
  written by an import into that folder were gone. Clear that box when you only mean to
  change the folder itself. pypaw always writes one asset at a time (`recursive=false`).

## What pypaw does with permissions

- `export_package(..., permissions=True)` saves each asset's explicit permissions by
  login and group name. The start folder keeps its effective permissions.
- `plan_import(..., principals=Principals.load(target))` plans them on the target:
  - Assets created by the import get the package's permissions.
  - Existing folders and assets are aligned on the package by default
    (`permission_mode="align"`): a developer who added a group in the source gets it on
    the target, and rights the source no longer has are removed. Where a user or group
    of the package is missing on the target, nothing is removed on that element: the
    rights found are added and the missing ones reported. Other modes: `"replace"`
    (exact copy), `"merge"` (add, never remove), `"new"` (existing ones keep theirs).
  - The plan names, for each existing element, the users and groups added and removed.
  - Permissions that would leave an existing element to administrators only (no entry,
    inheritance cut) are never applied.
  - Assets of the target that are not in the package are kept, with their own
    permissions. The plan lists them when their folder's permissions change, and says
    which ones inherit from it.
  - Users and groups missing on the target are reported and skipped. The rest is
    applied as in the source, inheritance cut included.
  - Inheritance is kept only when none of the users and groups exists on the target,
    so that no folder ends up visible to administrators only.
- `examples/audit_permissions.py` reports where you lack Full control before you try.

## How pypaw writes permissions

- **[Observed]** PAW's web UI sends
  `PATCH /neo/idvisualizations/c/v2/bulkpermissions?recursive=true` with
  `{"inherit": false, "permissions": [{"teams": [<group ids>], "users": [<user ids>],
  "permissions": [...]}, ...], "assets": [<asset ids>]}`. It lists every user and
  group, gives an empty list to those without rights, and sends the CSRF token as the
  `ba-sso-authenticity` header. This endpoint is internal and undocumented by IBM.
- pypaw's `set_permissions` sends that request for one asset (`recursive=false`, so
  children are never touched), with an empty list for each current entry to remove,
  then reads the permissions back and fails if PAW did not keep them.
- **[Observed]** On PAW Local 2.1.25 this works with a session login: entries are
  added, removed and inheritance cut or restored (`examples/test_permission_write.py`
  checks it on a folder it creates and deletes).
- **[Observed]** It refuses OAuth tokens (401 `{"authenticate": {"location": "/login"}}`),
  like `/pacontent`. `package_import.py --permissions --apply` therefore stops before
  writing anything unless you log in with a session (`PAW_USER`).
- **[Observed]** With OAuth, no other route keeps the entries either. The documented
  `PUT assets('<id>')/permissions` and `POST /api/v1/content/bulkpermissions` both
  answer 200, apply `inherit` and drop every entry, whatever the body: the UI's
  `teams`/`users` shape, the API's `group`/`user` shape, or plural lists. A
  `bulkpermissions` body with no entries at all still cuts inheritance, so pypaw never
  sends it. Writing permissions needs a session login.
- **[Observed]** The API accepts explicit entries on an asset that still inherits,
  although the UI asks to untick "inherit permissions from parent folder" first.
  **[Observed]** On a folder imported that way, the effective permissions PAW reported
  came from the parent only: the folder's own entry did not count while it inherited.
  pypaw copies such assets as they are. When `--permissions-mode merge` adds rights to
  an asset that inherits, it copies the inherited rights as explicit entries and then
  cuts inheritance, so nobody loses access.
- **[Observed]** Read answers list every user and group of the PAW, most with an empty
  list. pypaw leaves those out of packages, of merges and of `show_permissions.py`.

## Before: `PUT .../permissions` drops the entries

- **[Observed]** On PAW Local 2.1.25, `PUT /api/v1/content/assets('<id>')/permissions`
  answers 200 for these bodies:
  - `{"permissions": [...], "inherit": ...}`;
  - `{"permissions": [...]}`;
  - the whole document as `GET` returns it.
- **[Observed]** PAW then applies `inherit` but keeps no entry. This also happened
  where the caller held Full control. A bare list answers 500, and `PATCH` and `POST`
  answer 405.
- Writing permissions this way can cut inheritance and grant nothing, which closes a
  folder. pypaw no longer uses this endpoint for writes.
