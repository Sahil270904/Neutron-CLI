"""Add or update a contact in Neutron's Postgres contacts table.

Usage:
    python scripts/add_contact.py "Rahul Sharma" rahul@example.com --relationship friend --notes "College roommate"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db.init_db import init_database  # noqa: E402
from app.db.models import Contact  # noqa: E402
from app.db.session import session_scope  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Add or update a Neutron contact")
    parser.add_argument("name", help="Contact's display name")
    parser.add_argument("email", help="Contact's email address")
    parser.add_argument("--relationship", default=None, help="e.g. friend, family, colleague")
    parser.add_argument("--notes", default=None, help="Free-form notes about the contact")
    args = parser.parse_args()

    init_database()

    with session_scope() as session:
        existing = session.scalar(select(Contact).where(Contact.email == args.email))
        if existing is not None:
            existing.name = args.name
            if args.relationship is not None:
                existing.relationship = args.relationship
            if args.notes is not None:
                existing.notes = args.notes
            print(f"Updated contact: {existing.name} <{existing.email}>")
        else:
            session.add(
                Contact(
                    name=args.name,
                    email=args.email,
                    relationship=args.relationship,
                    notes=args.notes,
                )
            )
            print(f"Added contact: {args.name} <{args.email}>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
