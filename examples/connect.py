"""Shared connection helper for the example scripts (reads the same variables as smoke_test.py).

Password for session login, in this order:
  1. PAW_PASSWORD (environment variable; avoid it on shared machines);
  2. the operating system's credential store, through the optional ``keyring`` package
     (Windows Credential Manager, macOS Keychain, Secret Service on Linux);
  3. an interactive prompt. With ``keyring`` installed you are then offered to save it.

    pip install keyring                 # enables 2.
    python examples/connect.py --forget # removes the saved password for PAW_HOST/PAW_USER

The password is never written to a file by these scripts.
"""

import getpass
import os
import re
import sys

from pypaw import PAWAuthenticationException, PAWService

KEYRING_SERVICE = "pypaw"

try:
    import keyring
except ImportError:  # optional dependency
    keyring = None


def _keyring_account(host: str, user: str) -> str:
    return f"{user}@{host}"


def _saved_password(host: str, user: str):
    if keyring is None:
        return None
    try:
        return keyring.get_password(KEYRING_SERVICE, _keyring_account(host, user))
    except Exception:  # noqa: BLE001 (no usable backend: behave as if nothing is saved)
        return None


def _offer_to_save(host: str, user: str, password: str) -> None:
    if keyring is None or not sys.stdin.isatty():
        return
    answer = input("Save this password in the system credential store for next time? [y/N] ")
    if answer.strip().lower() == "y":
        keyring.set_password(KEYRING_SERVICE, _keyring_account(host, user), password)
        print("Saved. Remove it with: python examples/connect.py --forget")


def forget_password() -> None:
    host, user = os.environ["PAW_HOST"], os.environ["PAW_USER"]
    if keyring is None:
        sys.exit("keyring is not installed: nothing is saved.")
    try:
        keyring.delete_password(KEYRING_SERVICE, _keyring_account(host, user))
        print(f"Removed the saved password for {user} on {host}.")
    except keyring.errors.PasswordDeleteError:
        print(f"No saved password for {user} on {host}.")


def connect() -> PAWService:
    import envconfig

    envconfig.from_command_line(sys.argv[1:])  # --env NAME works with every example script
    host = os.environ.get("PAW_HOST")
    if not host:
        sys.exit("Set PAW_HOST first, or pass --env with a paw_host in environments.json.")
    verify = os.environ.get("PAW_CA_BUNDLE") or True
    if not os.environ.get("PAW_USER"):
        if not os.environ.get("PAW_CLIENT_ID"):
            sys.exit("Set PAW_USER (session login) or PAW_CLIENT_ID (OAuth) first.")
        print(f"OAuth login to {host} with client id {os.environ['PAW_CLIENT_ID']} (PAW_USER is not set)")
        return PAWService(
            host,
            client_id=os.environ["PAW_CLIENT_ID"],
            client_secret=os.environ.get("PAW_CLIENT_SECRET"),
            # one cache per PAW: a token from one environment is useless on another
            token_cache=os.path.expanduser(f"~/.pypaw/token_{re.sub(r'[^A-Za-z0-9.-]', '_', host)}.json"),
            verify=verify,
        )

    user, namespace = os.environ["PAW_USER"], os.environ.get("PAW_NAMESPACE")

    def login(password: str) -> PAWService:
        return PAWService(host, user=user, password=password, namespace=namespace, verify=verify)

    if os.environ.get("PAW_PASSWORD"):
        return login(os.environ["PAW_PASSWORD"])

    saved = _saved_password(host, user)
    if saved:
        try:
            return login(saved)
        except PAWAuthenticationException:
            print("The saved password was refused (changed?); please type it again.")

    password = getpass.getpass(f"Password for {user}: ")
    paw = login(password)
    if saved != password:
        _offer_to_save(host, user, password)
    return paw


if __name__ == "__main__":
    if sys.argv[1:] == ["--forget"]:
        forget_password()
    else:
        sys.exit(__doc__)
