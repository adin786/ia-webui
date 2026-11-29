"""Local-only credential bootstrap. The web service never writes these files."""

import getpass
import json
import os
import sys
import tempfile
from pathlib import Path

from app import CREDENTIALS, ITERATIONS, password_digest


def write_secret(name, content):
    with tempfile.NamedTemporaryFile(dir=CREDENTIALS, mode="w", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            tmp.replace(CREDENTIALS / name)
        finally:
            tmp.unlink(missing_ok=True)


def configure_web(username, password):
    if not 1 <= len(username) <= 128 or not username.isascii() or not username.isprintable():
        raise SystemExit("Use a username with 1–128 printable ASCII characters.")
    if not 16 <= len(password) <= 128 or not password.isascii() or not password.isprintable():
        raise SystemExit("Use 16–128 printable ASCII characters.")
    salt = os.urandom(16)
    write_secret(
        "web.json",
        json.dumps(
            {
                "username": username,
                "salt": salt.hex(),
                "digest": password_digest(password.encode(), salt).hex(),
                "iterations": ITERATIONS,
            }
        ),
    )
    print("Web login updated. Restart Archive Inbox to apply it.")


def configure_archive(email, password):
    from internetarchive.config import get_auth_config

    try:
        cookies = get_auth_config(email, password)["cookies"]
        user, sig = (cookies[k] for k in ("logged-in-user", "logged-in-sig"))
        if any(not value or "\r" in value or "\n" in value for value in (user, sig)):
            raise ValueError("Invalid cookie")
    except Exception:
        raise SystemExit("Archive login failed. The previous session was not changed.") from None
    write_secret("ia.ini", f"[cookies]\nlogged-in-user = {user}\nlogged-in-sig = {sig}\n")
    print("Archive session saved. Password and S3 keys were not stored.")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("credential", choices=["web", "archive"])
    parser.add_argument("--username", default="admin", help="Local web login username.")
    parser.add_argument(
        "--stdin", action="store_true", help="Read credential JSON from a private pipe."
    )
    args = parser.parse_args()
    os.umask(0o077)
    if args.stdin:
        try:
            data = json.loads(sys.stdin.buffer.read(4097))
            password = data["password"]
            email = data.get("email", "")
            if not isinstance(password, str) or not isinstance(email, str):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            raise SystemExit("Invalid credential input.") from None
    elif not os.isatty(0):
        raise SystemExit("Run this command in an interactive terminal.")
    elif args.credential == "web":
        password = getpass.getpass(f"New web password for {args.username}: ")
        if password != getpass.getpass("Repeat password: "):
            raise SystemExit("Passwords did not match.")
    else:
        email = getpass.getpass("Internet Archive email: ")
        password = getpass.getpass("Internet Archive password: ")
    if args.credential == "web":
        configure_web(args.username, password)
    else:
        configure_archive(email, password)
