<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/fxmenard/pypaw/main/docs/images/pypaw-logo-dark.svg">
    <img alt="pypaw" src="https://raw.githubusercontent.com/fxmenard/pypaw/main/docs/images/pypaw-logo-light.svg" width="420">
  </picture>
</h1>


[![CI](https://github.com/fxmenard/pypaw/actions/workflows/ci.yml/badge.svg)](https://github.com/fxmenard/pypaw/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pypaw)](https://pypi.org/project/pypaw/)
[![Python versions](https://img.shields.io/pypi/pyversions/pypaw)](https://pypi.org/project/pypaw/)

**pypaw** is a Python client for the REST API of IBM Planning Analytics Workspace (PAW),
built in the spirit of [TM1py](https://github.com/cubewise-code/tm1py): one entry point,
one service per kind of object, plain Python objects in return.

pypaw complements TM1py, it does not replace it: TM1py works with TM1 itself (cubes,
dimensions, processes), pypaw with what lives in PAW (books, folders, permissions, users)
and hands you a TM1py connection through PAW when you need both.

> Status: alpha. The API surface follows IBM's documentation and Postman collection;
> endpoints are being validated against live PAW releases. Feedback and pull requests welcome.

## What it covers

| Service | PAW resource | Needs PAW |
|---|---|---|
| `paw.content` | books, views, folders: list, read spec, create, update, delete, permissions | 2.1.21 / 3.1.8 |
| `paw.databases` | list, start, stop, restart; create, delete, backups (TM1 12) | 2.1.24 / 3.1.11 |
| `paw.users`, `paw.groups` | users, groups, membership, bulk operations | 2.1.25 / 3.1.12 |
| `paw.tm1("db")` | a full **TM1py** `TM1Service`, routed through PAW with the same login | 2.1.21 / 3.1.8 |
| `paw.rest` | raw `GET/POST/PUT/PATCH/DELETE` for anything not wrapped yet (this PAW only) | |

## Compatibility

What has been run against a live PAW, and how. Everything else follows IBM's
documentation but has not been tried yet: reports are welcome.

| Feature | PAW Local 2.1.25, session login | PAW Local 2.1.25, OAuth | PAW 3.x / SaaS, TM1 12 |
|---|---|---|---|
| Sign in | tested | tested (authorization code + PKCE) | not tested (API key) |
| List folders and books, read their JSON | tested | tested | not tested |
| Update a book in place (same id, permissions kept) | tested | tested | not tested |
| Package export | tested | not tested | not tested |
| Package import, instance remap, deploy to another PAW | tested | not tested | not tested |
| Read permissions | tested | tested | not tested |
| Write permissions | tested | not possible (PAW refuses it, see [permissions](https://github.com/fxmenard/pypaw/blob/main/docs/permissions.md)) | not tested |
| Export with temporary Full control for an administrator (`--grant-access`) | tested | not possible (needs a permission write) | not tested |
| Import with temporary Full control for an administrator (`--grant-access`) | tested | not possible (needs a permission write) | not tested |
| Import deleting what the package does not have (`--delete-missing`, with backup) | tested | not tested | not tested |
| Recreate deleted assets from that backup (`--restore-deleted`) | tested with `--grant-access` only (recreated with a new id, inherited permissions as before; opening it in the UI not checked) | not tested | not tested |
| Applications: list, read, export, plan an import, create with sections and tasks, update (`paw.applications`) | list, read, export and plan tested; create tested: in two runs on the source PAW (`--resume`), the copy opens without errors; in one run on another PAW with `--map-folder` (opening it there not yet checked); update not tested | not tested | not tested |
| List databases | tested | not tested | not tested |
| List users, rename a user | tested | not tested | not tested |
| Groups and their members (all pages) | tested | not tested | not tested |
| `paw.tm1("db")` TM1py bridge | not tested | tested | not tested |
| Database start/stop, backups | not tested | not tested | not tested |

## Install

```bash
pip install pypaw
pip install "pypaw[tm1py]"  # with the TM1py bridge
```

From source: `pip install -e ".[dev,tm1py]"`.

## Authenticate

PAW secures its REST API with OAuth 2.0 and, per IBM, supports only the interactive
**authorization-code** flow (scope `v0userContext`). pypaw handles it for you:

1. In PAW, go to **Administration > Integrations**, add an OAuth client, and register the
   redirect URL `http://localhost:8765/callback`.
2. Connect. The first run opens your browser to sign in; tokens are refreshed and cached.

```python
from pypaw import PAWService

with PAWService(
    "paw.mycompany.com",
    client_id="...",
    client_secret="...",
    token_cache="~/.pypaw/token.json",  # optional: sign in once, reuse afterwards
) as paw:
    for book in paw.content.get_books("shared/Finance", recursive=True):
        print(book.name, book.id)
```

The token cache holds a refresh token: treat it like a password. pypaw creates it
readable by you only (mode 0600, folder 0700). On Windows those modes do not keep other
users out; the folder's access rights do, so keep the cache in your user profile (the
default `~/.pypaw/` is) and never in a shared or synced folder.

Other ways in:

```python
# A bearer token you already have (string, or a callable that returns a fresh one)
PAWService("paw.mycompany.com", access_token=my_token_provider)

# No OAuth client available: log in like the web UI (experimental; add namespace="..." for CAM)
PAWService("paw.mycompany.com", user="jdoe", password=getpass.getpass())

# Planning Analytics as a Service, with a PA API key (tenant id is in your PAW URL)
PAWService("eu-central-1.planninganalytics.saas.ibm.com", api_key="...", tenant="ABC123XYZ")
```

## Examples

```python
# Content
folder = paw.content.create_folder("Reports 2027", "shared/Finance")
spec = paw.content.get_content(book.id)  # the book's full JSON specification
paw.content.delete_by_path("shared/Finance/Old report")

# Databases
for db in paw.databases.get_all():
    print(db.name, db.state)
paw.databases.restart("Planning Sample")

# Users and groups
admins = paw.groups.get_users("ADMIN")

# TM1, through PAW, with all of TM1py
tm1 = paw.tm1("Planning Sample")
df = tm1.cells.execute_mdx_dataframe("SELECT ... FROM [Sales]")
```

### Asset packages between environments

Export a folder with its permissions, then import it into another PAW: look at the plan
first, then apply it. Nothing is written by `plan()`; `apply()` backs up what it replaces,
reads every permission back at the end, and returns a result instead of printing.

```python
from pypaw.remap import InstanceNaming

source.packages.export("shared/Sales", "packages/Sales", permissions=True)

naming = InstanceNaming({"DEV": "DEV", "QAL": "QAL", "PROD": ""})
plan = target.packages.plan(
    "packages/Sales",  # imported where it came from, or give target_folder
    rename=naming.renamer("QAL"),  # SALESDEV -> SALESQAL in the assets
    permissions=True,  # align rights on the package's (default mode "align")
    delete_missing=False,  # True: also delete what the package does not have
    grant_access=False,  # True: a PAW admin takes Full control where needed
)
print(plan.counts(), [a.path for a in plan.permission_changes], plan.missing_principals)
result = target.packages.apply(plan, backup_dir="backups/sales")
if not result.ok:  # failed writes, or rights that did not hold
    print(result.failed, result.not_held)
target.packages.restore_permissions("backups/sales")  # undo, if needed
```

Temporary access can also be used on its own. Permissions are saved to a file before
any change and put back on exit, even after an error:

```python
from pypaw import TemporaryAccess
from pypaw.permissions import Principals

with TemporaryAccess(paw, Principals.load(paw), "backups/access.json") as access:
    access.ensure_path("shared/Finance/Closed folder")  # Full control on each level that needs it
    spec = paw.content.get_content(asset_id)
```

The scripts in [examples/](examples/) (`package_export.py`, `package_import.py`) wrap these
calls with a command line, a dry run and confirmations.

Websheets: pypaw rewrites the asset's reference to its TM1 instance, not the Excel workbook
behind it, which lives in the instance and is authored in Planning Analytics for Excel.
Workbooks whose formulas do not name an instance move between environments unchanged.

## Design

```
PAWService                      entry point (like TM1py's TM1Service)
├── rest       RestService      session, auth, retries, error mapping
├── content    ContentService   /api/v1/content
├── databases  DatabaseService  /api/v1/databases
├── users      UserService      /api/v1/useradmin/users
├── groups     GroupService     /api/v1/useradmin/groups
└── tm1(db)    TM1py TM1Service /api/v1/tm1/<db>/api/v1
```

Every service takes an optional `base_path`, so a deployment that exposes a resource
elsewhere can be served without waiting for a release.

## Permissions

PAW only lets users with Full control change permissions, and an administrator only
has it on the root of `/shared`. pypaw reads permissions everywhere and carries them in
packages by name. Writing them needs a session login (PAW refuses OAuth tokens there). See
[docs/permissions.md](https://github.com/fxmenard/pypaw/blob/main/docs/permissions.md)
for the rules, the workarounds and `examples/audit_permissions.py`.

## Contributing

See [CONTRIBUTING.md](https://github.com/fxmenard/pypaw/blob/main/CONTRIBUTING.md); security reports go through [SECURITY.md](https://github.com/fxmenard/pypaw/blob/main/SECURITY.md). Run `pytest` (offline, no PAW needed) and `ruff check`.

## References

- [Planning Analytics Workspace REST API](https://www.ibm.com/docs/en/planning-analytics/2.1.0?topic=workspace-planning-analytics-rest-api) (IBM Docs)
- [Configuring authorized applications (OAuth)](https://www.ibm.com/docs/en/planning-analytics/2.1.0?topic=api-authorized-applications-oauth)
- [Planning Analytics Postman collection](https://www.postman.com/martian-comet-648710/planning-analytics/collection/jrzjrwv/planning-analytics)
- [TM1py](https://github.com/cubewise-code/tm1py)

## License

MIT, © 2026 Fx Menard. pypaw is a community project, not affiliated with or endorsed by IBM.
