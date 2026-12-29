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
   - Prefer option 3 where a group holds Full control: it leaves folder permissions
     untouched. Whether the REST API accepts the same change from an administrator
     without Full control is **[Untested]**; pypaw only warns in that case, it does not
     stop the write, and it reads every write back.

pypaw never tries to get around these rules. When it cannot act, it says so and names
what is missing.

## What pypaw does with permissions

- `export_package(..., permissions=True)` saves each asset's explicit permissions by
  login and group name. The start folder keeps its effective permissions.
- `plan_import(..., principals=Principals.load(target))` plans them on the target:
  - Assets created by the import get the package's permissions.
  - Existing assets keep their own, unless `permission_mode="merge"` (add, never
    remove) or `"replace"` is given.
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
