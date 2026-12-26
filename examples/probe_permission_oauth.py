"""Look for a way to write permissions with an OAuth login, on a throwaway folder.

Usage (log in with OAuth: PAW_CLIENT_ID set, PAW_USER not set):

    python examples/probe_permission_oauth.py "shared/Some test folder" --group "Some group" [--env ENV]

PAW's web UI writes permissions through an endpoint that refuses OAuth tokens, and the
documented PUT assets('<id>')/permissions accepts them but keeps no entry for the bodies
tried so far. This script tries other request shapes and paths, each one on a new folder
named "pypaw oauth test <time>" that it creates inside the folder you give and deletes
at the end. It never touches an existing asset. After each attempt it reads the
permissions back and says whether the group's entry was kept.
"""

import argparse
import time
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.package import resolve_folder_id
from pypaw.permissions import Principals

RIGHTS = ["list", "open"]


def attempts(paw, asset_id, group_id, only_post=False):
    asset = f"content/assets('{asset_id}')/permissions"
    ui_entries = [{"teams": [group_id], "users": [], "permissions": RIGHTS}]
    ui_body = {"inherit": True, "permissions": ui_entries, "assets": [asset_id]}
    plural = [{"groups": [group_id], "users": [], "permissions": RIGHTS}]
    params = {"recursive": "false"}
    api_entries = [{"group": group_id, "permissions": RIGHTS}]
    if only_post:
        return [
            ("POST bulk, UI body", "POST", "content/bulkpermissions", ui_body, params),
            ("POST bulk, UI body, inherit off", "POST", "content/bulkpermissions", {**ui_body, "inherit": False}, None),
            (
                "POST bulk, API entries",
                "POST",
                "content/bulkpermissions",
                {"inherit": False, "permissions": api_entries, "assets": [asset_id]},
                None,
            ),
            (
                "POST bulk, assets as objects",
                "POST",
                "content/bulkpermissions",
                {"inherit": False, "permissions": ui_entries, "assets": [{"id": asset_id}]},
                None,
            ),
            ("POST bulk, ids only", "POST", "content/bulkpermissions", {"assets": [asset_id]}, None),
        ]
    return [
        ("PUT asset permissions, UI entries", "PUT", asset, {"inherit": True, "permissions": ui_entries}, None),
        ("PUT asset permissions, UI body", "PUT", asset, ui_body, None),
        ("PUT asset permissions, groups/users lists", "PUT", asset, {"inherit": True, "permissions": plural}, None),
        ("PATCH content/bulkpermissions", "PATCH", "content/bulkpermissions", ui_body, params),
        ("POST content/bulkpermissions", "POST", "content/bulkpermissions", ui_body, params),
        ("PUT content/bulkpermissions", "PUT", "content/bulkpermissions", ui_body, params),
        ("PATCH content/assets/bulkpermissions", "PATCH", "content/assets/bulkpermissions", ui_body, params),
        ("PATCH /idvisualizations (no /neo)", "PATCH", "/idvisualizations/c/v2/bulkpermissions", ui_body, params),
    ]


def kept(paw, asset_id, group_id):
    document = paw.content.get_permissions(asset_id) or {}
    return any(e.get("group") == group_id for e in document.get("permissions", []))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("parent", help="folder to create the throwaway folders in")
    parser.add_argument("--group", required=True, help="a group to grant list/open (by name)")
    parser.add_argument("--post", action="store_true", help="only POST content/bulkpermissions, showing its answers")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    print(f"Login mode: {type(paw.rest.auth).__name__}")
    principals = Principals.load(paw)
    group_id = principals.id("group", args.group)
    if not group_id:
        raise SystemExit(f"Group {args.group!r} not found in /api/v1/content/groups")
    parent = args.parent.strip("/")
    parent_id = resolve_folder_id(paw, parent)

    for label, method, path, body, params in attempts(paw, "{id}", group_id, args.post):
        name = f"pypaw oauth test {time.strftime('%Y%m%d-%H%M%S')}"
        folder = paw.content.create_folder(name, parent, parent_id=parent_id)
        try:
            body = _fill(body, folder.id)
            path = path.replace("{id}", folder.id)
            url = f"{paw.rest.root_url}{path}" if path.startswith("/") else path
            try:
                response = paw.rest.request(method, url, json=body, params=params)
                status = str(response.status_code)
                if args.post:
                    print(f"  answer: {response.text[:400]}")
            except PAWRestException as e:
                status = f"{e.status_code} {e.message[:80]}"
            result = "KEPT" if kept(paw, folder.id, group_id) else "not kept"
            print(f"{label:45} HTTP {status:12} -> {result}")
        finally:
            paw.content.delete(folder.id)
        time.sleep(1)  # one folder name per second
    print("\nEvery throwaway folder was deleted.")


def _fill(value, asset_id):
    if isinstance(value, str):
        return value.replace("{id}", asset_id)
    if isinstance(value, list):
        return [_fill(v, asset_id) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, asset_id) for k, v in value.items()}
    return value


if __name__ == "__main__":
    main()
