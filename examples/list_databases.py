"""List the TM1 databases a PAW reports, as pypaw sees them and as PAW sends them. Read only.

Usage (same environment variables as smoke_test.py):

    python examples/list_databases.py [--env ENV]

The cleanup and import scripts only rename towards databases in this list. The raw
answer is saved to dumps/databases_<host>.json to compare PAWs.
"""

import argparse
import json
import re
from pathlib import Path

import envconfig
from connect import connect


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env", help="environment named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", type=Path, default=Path("environments.json"))
    args = parser.parse_args()
    if args.env:
        envconfig.use(envconfig.load(args.config), args.env)

    paw = connect()
    raw = paw.rest.GET("databases").json()
    out = Path("dumps") / f"databases_{re.sub(r'[^A-Za-z0-9.-]', '_', paw.rest.root_url.split('//')[-1])}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(raw, indent=1, ensure_ascii=False), encoding="utf-8")

    shape = type(raw).__name__
    if isinstance(raw, dict):
        shape += f" with keys {sorted(raw)[:10]}"
    print(f"PAW answered a {shape}; saved to {out}")
    names = paw.databases.get_all_names()
    print(f"{len(names)} databases seen by pypaw:")
    for name in sorted(names, key=str.lower):
        print(f"    {name}")
    paw.logout()


if __name__ == "__main__":
    main()
