"""Find Workspace applications and plans (Applications and Plans) and save their JSON. Read only.

Usage (a session login, PAW_USER, is what the PAW page itself uses):

    python examples/find_applications.py --env UAT                 # list, then read every application
    python examples/find_applications.py --env UAT --id <app id>   # read one application
    python examples/find_applications.py --env UAT --list          # list only

Applications are not stored under /shared: the Applications and Plans page reads them from a
separate service, ``/plan-service/api/v1`` (``AppsAndPlans``, then
``Applications('<id>')?$expand=Announcements,Workflows``), and their permissions from
``/neo/idvisualizations/c/v2/effectivepermissions/application/<id>``. Both were seen in the
browser's requests [Observed] and are not documented by IBM.

For each application it saves the definition and its permissions to
dumps/applications/<name>.json (dumps/ is ignored by git) and prints a SUMMARY: the
structure (top-level keys, list sizes), the values that look like asset ids or paths (and
whether each id is an asset this PAW knows), and the TM1 instance names it contains. The
question it answers: can an application be exported, then imported into another
environment with its asset references and instances remapped?
"""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

import envconfig
from connect import connect

from pypaw import PAWRestException
from pypaw.remap import find_instance_references, fold_path, walk_strings

OUT = Path("dumps") / "applications"
HEX_ID = re.compile(r"^[0-9a-f]{24}$|^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
PATH_LIKE = re.compile(r"^/?(shared|\.personal|personal)/", re.I)
IMAGE = re.compile(r"^data:image/|\.(png|jpe?g|gif|svg|webp)(\?|$)", re.I)


def get(paw, url, params=None):
    """GET ``url`` and return its JSON, or None after printing the HTTP status."""
    try:
        return paw.rest.GET(url, params=params).json()
    except PAWRestException as e:
        print(f"    {url} -> HTTP {e.status_code}")
    except ValueError:
        print(f"    {url} -> not JSON")
    return None


def items(answer):
    if isinstance(answer, dict):
        return answer.get("value") or answer.get("Assets") or []
    return answer if isinstance(answer, list) else []


def fold(path):
    return re.sub(r"\[\d+\]", "[*]", path)


def summarize(name, document, instances):
    strings = list(walk_strings(document))
    ids = Counter(fold_path(p) for p, v in strings if HEX_ID.match(v))
    paths = Counter(fold_path(p) for p, v in strings if PATH_LIKE.match(v))
    images = Counter(fold_path(p) for p, v in strings if IMAGE.search(v))
    refs = find_instance_references(document, instances)
    inst = Counter(fold(r.path_str) for r in refs)
    print(f"    {name}: {len(strings)} strings")
    for title, counter in (
        ("values that look like asset ids", ids),
        ("values that look like asset paths", paths),
        ("images", images),
        ("TM1 instance names", inst),
    ):
        print(f"      {title}: {sum(counter.values())}")
        for location, count in counter.most_common(15):
            print(f"        {count:>4}  {location}")


def structure(document, depth=0, limit=3):
    """Top-level keys, with list sizes, a few levels down."""
    lines = []
    if isinstance(document, dict) and depth < limit:
        for key, value in document.items():
            kind = f"list[{len(value)}]" if isinstance(value, list) else type(value).__name__
            lines.append(f"{'  ' * depth}{key}: {kind}")
            child = value[0] if isinstance(value, list) and value else value
            lines.extend(structure(child, depth + 1, limit))
    return lines


def check_ids(paw, document):
    """Which id-like values are assets of this PAW (content ids), with their path."""
    known, unknown = {}, set()
    for _, value in walk_strings(document):
        if len(known) + len(unknown) >= 200:
            break  # enough to tell where references live
        if HEX_ID.match(value) and value not in known and value not in unknown:
            try:
                asset = paw.content.get(value)
                known[value] = f"{asset.type} {asset.path or asset.name}"
            except PAWRestException:
                unknown.add(value)
    return known, unknown


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--id", help="read this application only")
    parser.add_argument("--list", action="store_true", help="list applications and plans, read nothing else")
    parser.add_argument("--limit", type=int, default=20, help="read at most this many applications (default 20)")
    envconfig.add_arguments(parser)
    args = parser.parse_args()

    paw = connect()
    databases = paw.databases.get_all()
    instances = {d.name for d in databases if d.name} | {d.display_name for d in databases if d.display_name}
    service = f"{paw.rest.root_url}/plan-service/api/v1"
    OUT.mkdir(parents=True, exist_ok=True)

    print("1. Applications and plans:")
    listing = get(
        paw, f"{service}/AppsAndPlans", {"$filter": "plans eq true and apps eq true", "$orderby": "lastModified desc"}
    )
    if listing is None:
        print("\nThe search FAILED: the plan service did not answer (see the HTTP status above).")
        paw.logout()
        raise SystemExit(1)
    entries = items(listing)
    (OUT / "apps_and_plans.json").write_text(json.dumps(listing, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"    {len(entries)} entries (saved in {OUT / 'apps_and_plans.json'})")
    if entries:
        print(f"    keys of an entry: {sorted(entries[0])}")
    for e in entries[:50]:
        kind = e.get("type") or e.get("Type") or ("plan" if e.get("isPlan") else "")
        print(f"    {str(kind):12} {e.get('id') or e.get('ID')!s:38} {e.get('name') or e.get('Name')!s}")
    if args.list:
        paw.logout()
        return

    if args.id:
        ids = [args.id]
    else:
        ids = []
        for e in entries:
            kind = str(e.get("type") or e.get("Type") or "").lower()
            if "plan" not in kind and (e.get("id") or e.get("ID")):
                ids.append(e.get("id") or e.get("ID"))
        ids = ids[: args.limit]
    print(f"\n2. Reading {len(ids)} applications")
    for app_id in ids:
        app = get(paw, f"{service}/Applications('{app_id}')", {"$expand": "Announcements,Workflows"})
        if app is None:
            continue
        name = str(app.get("name") or app.get("Name") or app_id)
        print(f"\n=== {name}")
        effective = get(paw, f"{paw.rest.root_url}/neo/idvisualizations/c/v2/effectivepermissions/application/{app_id}")
        own = get(paw, f"{paw.rest.root_url}/neo/idvisualizations/c/v2/permissions/application/{app_id}")
        document = {"application": app, "effective_permissions": effective, "permissions": own}
        out = OUT / (re.sub(r"[^A-Za-z0-9_.-]+", "_", name) + ".json")
        out.write_text(json.dumps(document, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"    saved {out} ({out.stat().st_size:,} bytes)")
        print("    structure:")
        for line in structure(app)[:60]:
            print(f"      {line}")
        summarize("definition", app, instances)
        known, unknown = check_ids(paw, app)
        print(f"    ids that are assets of this PAW: {len(known)}; other ids: {len(unknown)}")
        for where in list(known.values())[:20]:
            print(f"      {where}")
        read = {"effective": effective is not None, "own": own is not None}
        print(f"    permissions read: {read}")

    paw.logout()


if __name__ == "__main__":
    main()
