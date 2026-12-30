"""Find Workspace applications (Applications and Plans) and save their JSON. Read only.

Usage (same environment variables as smoke_test.py; a session login, PAW_USER, reaches
more endpoints than OAuth):

    python examples/find_applications.py

Applications are not stored under /shared. This script asks the content APIs where
they are, without changing anything:
  1. the asset types PAW declares;
  2. the top-level entries of the content store;
  3. assets of type "application", through /api/v1/content and the older /pacontent/v1.

For each application found it saves the asset, its content and its permissions to
dumps/applications/<name>.json (dumps/ is ignored by git) and prints a SUMMARY safe to
share: JSON locations only, no values. It points out the locations that look like
references to other assets (ids or paths), TM1 instance names and images.
"""

import json
import re
from collections import Counter
from pathlib import Path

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


def main():
    paw = connect()
    databases = paw.databases.get_all()
    instances = {d.name for d in databases if d.name} | {d.display_name for d in databases if d.display_name}
    root = paw.rest.root_url

    print("1. Asset types declared by PAW:")
    types = get(paw, "content/assettypes")
    declared = items(types) if types else []
    names = sorted({str(t.get("name") or t.get("id") or t) for t in declared})
    print(f"    {names}")
    for t in declared:  # what PAW says about the types of interest (keys and short values only)
        if isinstance(t, dict) and str(t.get("name") or t.get("id") or "").upper() in (
            "APPLICATION",
            "PLAN",
            "SECTION",
        ):
            shown = {k: v for k, v in t.items() if isinstance(v, (str, int, bool)) and len(str(v)) < 80}
            print(f"    {shown}")

    answered = 0  # requests PAW answered: without any, "0 found" proves nothing

    def probe(url, params=None):
        nonlocal answered
        answer = get(paw, url, params)
        if answer is not None:
            answered += 1
            print(f"    {url} {params or ''} -> {len(items(answer))} entries")
        return items(answer)

    print("\n2. Top-level entries of the content store:")
    legacy_root = f"{root}/pacontent/v1/Assets(path='%252F')/Assets"
    for url in ("content/assets(path='')/assets", "content/assets(path='/')/assets", legacy_root):
        for a in probe(url):
            print(f"      type={a.get('type')!s:12} path={a.get('path')!s}  name={a.get('name')!s}")

    print("\n3. Assets of type application:")
    found = {}
    queries = []
    for value in ("application", "APPLICATION"):
        f = {"$filter": f"type eq '{value}'"}
        queries += [("content/assets", f), (f"{root}/pacontent/v1/Assets", f), (legacy_root, f)]
    for url, params in queries:
        for a in probe(url, params):
            if str(a.get("type", "")).lower() == "application" and a.get("id"):
                found.setdefault(a["id"], a)
    if not answered:
        print(
            "\nThe search FAILED: PAW answered none of these requests, so this says nothing about whether\n"
            "applications exist. Next step: capture the requests the Applications and Plans page makes\n"
            "(browser F12: their addresses, then one JSON answer; no cookies or headers)."
        )
        paw.logout()
        raise SystemExit(1)
    print(f"    {len(found)} found ({answered} requests answered)")
    if not found:
        print(
            "\nNo application found through the content APIs. Next step: capture the requests the\n"
            "Applications and Plans page makes (browser F12), as explained in the chat."
        )
        paw.logout()
        return

    OUT.mkdir(parents=True, exist_ok=True)
    for asset_id, asset in found.items():
        print(f"\n=== type={asset.get('type')} path={asset.get('path')}")
        content = get(paw, f"content/assets('{asset_id}')/content")
        if content is None:
            content = get(
                paw, f"{root}/pacontent/v1/Assets(id='{asset_id}',type='application')", {"$expand": "content"}
            )
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except ValueError:
                pass
        permissions = get(paw, f"content/assets('{asset_id}')/permissions")
        document = {"asset": asset, "content": content, "permissions": permissions}
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(asset.get("name") or asset_id))
        out = OUT / f"{safe}.json"
        out.write_text(json.dumps(document, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"    saved {out} ({out.stat().st_size:,} bytes)")
        if isinstance(content, dict):
            print(f"    top-level keys of the content: {sorted(content)[:30]}")
        summarize("content", content, instances)

    paw.logout()


if __name__ == "__main__":
    main()
