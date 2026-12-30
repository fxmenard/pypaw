"""Read environments.json (git-ignored): PAW host and instance suffix per environment."""

import json
import os
from pathlib import Path

from pypaw.remap import InstanceNaming


def load(path="environments.json") -> dict:
    path = Path(path)
    if not path.exists():
        raise SystemExit(f"{path} not found: copy examples/environments.example.json to {path} and edit it")
    return json.loads(path.read_text(encoding="utf-8"))


def naming(config: dict) -> InstanceNaming:
    envs = config["environments"]
    return InstanceNaming({name: env.get("suffix", "") for name, env in envs.items()}, config.get("exceptions", {}))


def use(config: dict, env: str) -> None:
    """Point PAW_HOST (and PAW_CLIENT_ID) at the environment's PAW, when environments.json gives them."""
    envs = config["environments"]
    if env not in envs:
        raise SystemExit(f"unknown environment {env!r}; known: {', '.join(envs)}")
    if not envs[env].get("paw_host"):
        # never fall back silently to PAW_HOST: it may point at another environment's PAW
        raise SystemExit(f"environments.json gives no paw_host for {env}: fill it in first")
    os.environ["PAW_HOST"] = envs[env]["paw_host"]
    if envs[env].get("oauth_client_id"):
        os.environ["PAW_CLIENT_ID"] = envs[env]["oauth_client_id"]


def add_arguments(parser) -> None:
    """``--env`` / ``--config`` for scripts that only connect (``connect()`` reads them)."""
    parser.add_argument("--env", help="environment, as named in environments.json (sets PAW_HOST)")
    parser.add_argument("--config", default="environments.json")


def from_command_line(argv) -> None:
    """Apply ``--env NAME`` (and ``--config FILE``) found in ``argv``, for any example script."""
    import argparse

    parser = argparse.ArgumentParser(add_help=False)
    add_arguments(parser)
    known, _ = parser.parse_known_args(argv)
    if known.env:
        use(load(known.config), known.env)
