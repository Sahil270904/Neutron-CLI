"""Contacts lookup tool — resolves a person's name to their email in Postgres."""

from __future__ import annotations

import json

from langchain_core.tools import tool
from sqlalchemy import or_, select

from app.db.models import Contact
from app.db.session import session_scope
from app.tools.schemas import LookupContactArgs


@tool(args_schema=LookupContactArgs)
def lookup_contact(name: str, relationship: str | None = None) -> str:
    """Look up a contact's email address and details in the user's contact database.

    ALWAYS use this to resolve a person's email before sending an email, unless the
    user explicitly typed the full email address. Returns matching contacts as JSON.
    If several contacts match, ask the user which one they mean.
    """
    query = name.strip()
    pattern = f"%{query}%"

    with session_scope() as session:
        stmt = select(Contact).where(
            or_(Contact.name.ilike(pattern), Contact.email.ilike(pattern))
        )
        if relationship:
            stmt = stmt.where(Contact.relationship.ilike(f"%{relationship.strip()}%"))
        contacts = session.scalars(stmt.order_by(Contact.name).limit(10)).all()

        payload = {
            "found": bool(contacts),
            "count": len(contacts),
            "contacts": [
                {
                    "name": c.name,
                    "email": c.email,
                    "relationship": c.relationship,
                    "notes": c.notes,
                }
                for c in contacts
            ],
        }

    if not contacts:
        payload["message"] = (
            f"No contact matching '{query}' was found. Ask the user for the email address "
            "instead of guessing."
        )
    return json.dumps(payload)
