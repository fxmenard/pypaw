"""Find out whether your PAW accepts an asset update with the current login (e.g. OAuth).

Usage (same environment variables as smoke_test.py):

    python examples/probe_update.py "shared/Some Folder/Some Book" [--env ENV]

The documented content API (/api/v1/content) has no update call, and the legacy
/pacontent service only accepts a browser session. This script reads one asset, saves
it with its permissions to dumps/probe_update_<timestamp>/, then sends its own current content back to a
few candidate URLs, one after the other, and stops at the first one PAW accepts.

The content sent is the content just read, so a successful call changes nothing but the
asset's modified date. Still, try it on an asset you own and can restore: the saved copy
can be written back with cleanup_instances.py --restore.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import envconfig
from connect import connect

from pypaw.package import resolve_folder_id


def find_asset(paw, path):
    parent, _, name = path.strip("/").rpartition("/")
    folder_id = resolve_folder_id(paw, parent)
    children = paw.content.get_children_by_id(folder_id) if folder_id else paw.content.get_children(parent)
    match = next((c for c in children if (c.name or "").lower() == name.lower()), None)
    if match is None:
        sys.exit(f"{path!r} not found")
    return match


def candidates(root, asset, content):
    a_id, a_type = asset.id, asset.type
    props = asset.raw.get("custom_properties") or {}
    full = {"name": asset.name, "type": a_type, "custom_properties": props, "content": content}
    v1 = f"{root}/api/v1/content"
    yield "PUT   api/v1 assets('id')/content", "PUT", f"{v1}/assets('{a_id}')/content", content
    yield "PUT   api/v1 assets('id') full body", "PUT", f"{v1}/assets('{a_id}')", full
    yield "PATCH api/v1 assets('id') content only", "PATCH", f"{v1}/assets('{a_id}')", {"content": content}
    yield (
        "PUT   api/v1 assets(id=,type=)",
        "PUT",
        f"{v1}/assets(id='{a_id}',type='{a_type}')?$expand=content",
        {
            "content": content,
            "custom_properties": props,
        },
    )
    yield "PUT   idvisualizations v2 content", "PUT", f"{root}/idvisualizations/c/v2/content/{a_type}/{a_id}/", full


def main(path):
    paw = connect()
    rest = paw.rest
    session = rest._s

    asset = find_asset(paw, path)
    content = paw.content.get_content(asset.id)
    permissions = paw.content.get_permissions(asset.id)
    out = Path("dumps") / f"probe_update_{time.strftime('%Y%m%d_%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    backup = out / f"{asset.id}.json"
    saved = {"asset": asset.raw, "content": content, "permissions": permissions}
    backup.write_text(json.dumps(saved, ensure_ascii=False, indent=1), "utf-8")
    print(f"{asset.type} {asset.name} ({asset.id})")
    print(f"Saved a copy in {backup}\n")

    if input("Send its current content back to candidate URLs? Type yes to continue: ").strip() != "yes":
        sys.exit("Nothing sent.")

    accepted = None
    for label, method, url, body in candidates(rest.root_url, asset, content):
        try:
            response = session.request(method, url, json=body, timeout=(10, rest.timeout))
            status = response.status_code
            detail = response.text[:150].replace("\n", " ")
        except Exception as e:  # noqa: BLE001 (diagnostic script: report and go on)
            status, detail = type(e).__name__, str(e)[:150]
        print(f"    {status}  {label}  {detail}")
        if isinstance(status, int) and 200 <= status < 300:
            accepted = label
            try:
                returned = response.json().get("id")
            except ValueError:
                returned = None
            verdict = "same asset" if returned == asset.id else "NOT the same asset"
            print(f"    id in the answer: {returned} ({verdict})")
            break

    if accepted:
        after = paw.content.get_content(asset.id)
        same = json.dumps(after, sort_keys=True) == json.dumps(content, sort_keys=True)
        now = paw.content.get_permissions(asset.id)
        kept = json.dumps(now, sort_keys=True) == json.dumps(permissions, sort_keys=True)
        print(f"\nAccepted: {accepted}.")
        print(f"Content after the call: {'unchanged' if same else 'DIFFERENT, check it'}.")
        print(f"Permissions after the call: {'unchanged' if kept else 'DIFFERENT, check them'}.")
    else:
        print("\nNo candidate URL accepted the update with this login.")
    paw.logout()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("asset", help="asset path, e.g. shared/Some Folder/Some Book")
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)
    main(args.asset)
