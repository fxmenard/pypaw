"""Find which PAW endpoint knows the user and group ids used in asset permissions. Read only.

Usage (same environment variables as smoke_test.py):

    python examples/probe_principals.py --env ENV --find ID [ID ...]

Asset permissions name users and groups by ids (24 hex digits) that the user admin
API does not use. This script sends GET requests to candidate endpoints and reports,
for each, its HTTP status, the size of the answer and whether the ids appear in it.
Answers that contain an id are saved to dumps/principals_probe/ for a closer look.
"""

import argparse
import re
from pathlib import Path

import envconfig
from connect import connect

CANDIDATES = [
    "/api/v1/users",
    "/api/v1/Users",
    "/api/v1/groups",
    "/api/v1/Groups",
    "/api/v1/user",
    "/api/v1/users/me",
    "/api/v1/principals",
    "/api/v1/content/principals",
    "/api/v1/content/users",
    "/api/v1/content/groups",
    "/api/v1/accounts",
    "/api/v1/roles",
    "/api/v0/users",
    "/api/v0/groups",
    "/pacontent/v1/Users",
    "/pacontent/v1/Groups",
    "/pacontent/v1/Principals",
    "/rolemgmt/v1/users",
    "/rolemgmt/v1/groups",
    "/rolemgmt/v1/roles",
    "/rolemgmt/v1/principals",
    "/wa/api/v1/users",
    "/wa/api/v1/groups",
    "/api/v1/useradmin/users?limit=5",
    "/api/v1/useradmin/groups?limit=5",
    "/api/v1/session",
    "/login/session",
]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    parser.add_argument("--find", nargs="+", required=True, metavar="ID")
    parser.add_argument("--extra", nargs="*", default=[], metavar="PATH", help="more paths to try")
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    session, root = paw.rest._s, paw.rest.root_url
    out = Path("dumps") / "principals_probe"
    out.mkdir(parents=True, exist_ok=True)
    for path in CANDIDATES + args.extra:
        try:
            response = session.get(root + path, timeout=(10, 60))
            status, text = response.status_code, response.text
        except Exception as e:  # noqa: BLE001 (diagnostic script: report and go on)
            print(f"    {type(e).__name__:<6} {path}")
            continue
        found = [i for i in args.find if i in text]
        hexes = len(set(re.findall(r"\b[0-9a-f]{24}\b", text)))
        flag = "FOUND " + ", ".join(found) if found else ""
        print(f"    {status}  {len(text):>8} bytes  {hexes:>5} hex ids  {flag}  {path}")
        if found:
            name = re.sub(r"[^A-Za-z0-9]+", "_", path).strip("_")
            (out / f"{name}.txt").write_text(text, encoding="utf-8")
    paw.logout()


if __name__ == "__main__":
    main()
