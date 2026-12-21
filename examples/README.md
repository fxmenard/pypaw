# Example scripts

The scripts in this folder talk to a live Planning Analytics Workspace. They all
connect through `connect.py`, which reads the settings below from environment
variables. Nothing here stores a password in a file.

Run them from the repository root, with the virtual environment active:

```bash
source .venv/Scripts/activate        # Git Bash on Windows (.venv/bin/activate elsewhere)
winpty python examples/smoke_test.py # winpty only in Git Bash on Windows
```

## Environment variables

| Variable | Required | Meaning |
| --- | --- | --- |
| `PAW_HOST` | yes (unless `environments.json` gives a host) | PAW address with its port, e.g. `paw.example.com:443`. No `https://`. |
| `PAW_USER` | for session login | Login name. When set, the scripts use session login (`POST /login`). |
| `PAW_NAMESPACE` | sometimes | CAM namespace or security realm, when your PAW needs one at login. |
| `PAW_PASSWORD` | no | Password for session login. Avoid it on shared machines: without it the scripts use the saved password (see below) or ask for it. |
| `PAW_CLIENT_ID` | for OAuth | OAuth client id, from Administration > Integrations > OAuth. Used only when `PAW_USER` is not set. |
| `PAW_CLIENT_SECRET` | for OAuth, if the client has one | OAuth client secret. Read it without echo: `read -s PAW_CLIENT_SECRET; export PAW_CLIENT_SECRET`. |
| `PAW_CA_BUNDLE` | no | Path to a CA bundle (PEM) when the PAW certificate is signed by an internal authority. |
| `PAW_DATABASE` | no | A TM1 database name, for the TM1py step of `smoke_test.py`. |

`connect.py` picks the login mode this way: `PAW_USER` set means session login,
otherwise OAuth with `PAW_CLIENT_ID`. With neither, it stops with a message.

Both modes can read, create and update asset content. One write needs session login:
changing an asset's `custom_properties` (PAW only accepts it through the legacy
/pacontent service). The scripts say so when that happens; nothing is written then.

Set a variable for one command only, so the shell does not stay pointed at another PAW:

```bash
PAW_HOST="paw-qal.example.com:443" winpty python examples/list_assets.py
```

## Saved password (optional)

With the `keyring` extra (`pip install -e ".[keyring]"`), the session-login password
can be kept in the operating system's credential store (Windows Credential Manager,
macOS Keychain, Secret Service). The scripts offer to save it after you type it;
`python examples/connect.py --forget` removes it for the current `PAW_HOST` and `PAW_USER`.

## OAuth token cache

OAuth tokens are cached in `~/.pypaw/token_<host>.json`, one file per PAW, so the
browser opens only when the refresh token expires. Delete the file to sign in again. The OAuth client's redirect
URI must be exactly `http://localhost:8765/callback`.

## environments.json

The cleanup and package scripts (`cleanup_instances.py`, `package_export.py`,
`package_import.py`) take `--env NAME` and read `environments.json` at the repository
root: the PAW host and the instance-name suffix of each environment, and optionally
`oauth_client_id` (each PAW has its own OAuth client; it sets `PAW_CLIENT_ID`). Copy
`examples/environments.example.json` and edit it. The file is git-ignored.

```json
{
  "environments": {
    "DEV":  {"paw_host": "paw-dev.example.com:443", "suffix": "DEV"},
    "QAL":  {"paw_host": "paw-qal.example.com:443", "suffix": "QAL"},
    "PROD": {"paw_host": "paw.example.com:443",     "suffix": ""}
  },
  "exceptions": {}
}
```

`--env` sets `PAW_HOST` from this file; the other variables above still apply.

## Local output

Scripts write what they download to `dumps/` and packages to `packages/`. Both are
git-ignored because they hold your organization's content.
