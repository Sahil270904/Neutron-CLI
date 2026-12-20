"""Add, update, enable, or disable a Neutron CLI user.

Usage:
    python scripts/add_user.py sahil              # prompts for the secret word twice
    python scripts/add_user.py --disable sahil    # revoke access immediately
    python scripts/add_user.py --enable sahil     # restore access
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bcrypt  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.db.init_db import init_database  # noqa: E402
from app.db.models import User  # noqa: E402
from app.db.session import session_scope  # noqa: E402


def _prompt_secret() -> str:
    secret = getpass.getpass("Secret word: ")
    if not secret:
        print("Secret word cannot be empty.", file=sys.stderr)
        raise SystemExit(1)
    if len(secret.encode("utf-8")) > 72:
        print("Secret word is too long (bcrypt's limit is 72 bytes).", file=sys.stderr)
        raise SystemExit(1)
    confirm = getpass.getpass("Confirm secret word: ")
    if secret != confirm:
        print("Secret words do not match.", file=sys.stderr)
        raise SystemExit(1)
    return secret


def _set_active(username: str, active: bool) -> int:
    with session_scope() as session:
        user = session.scalar(select(User).where(User.username == username))
        if user is None:
            print(f"No such user: {username}", file=sys.stderr)
            return 1
        user.is_active = active
        print(f"{'Enabled' if active else 'Disabled'} user: {user.username}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Add or update a Neutron CLI user")
    parser.add_argument("username", nargs="?", help="Username (stored lowercase)")
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--disable", metavar="USERNAME", help="Revoke a user's access immediately")
    flags.add_argument("--enable", metavar="USERNAME", help="Restore a user's access")
    args = parser.parse_args()

    if not args.username and not args.disable and not args.enable:
        parser.error("provide a username, or use --enable/--disable USERNAME")

    init_database()

    if args.disable:
        return _set_active(args.disable.strip().lower(), False)
    if args.enable:
        return _set_active(args.enable.strip().lower(), True)

    username = args.username.strip().lower()
    if not username:
        parser.error("username cannot be empty")

    secret = _prompt_secret()
    secret_hash = bcrypt.hashpw(secret.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    with session_scope() as session:
        existing = session.scalar(select(User).where(User.username == username))
        if existing is not None:
            existing.secret_hash = secret_hash
            existing.is_active = True
            print(f"Updated user: {existing.username}")
        else:
            session.add(User(username=username, secret_hash=secret_hash, is_active=True))
            print(f"Added user: {username}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
