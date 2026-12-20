"""Email tool — sends via Gmail SMTP (App Password) or dry-run mode.

The agent graph intercepts calls to this tool and pauses for human approval
(see app/agent/graph.py) before this function is ever executed.
"""

from __future__ import annotations

import json
import logging
import smtplib
from email.message import EmailMessage

from langchain_core.tools import tool

from app.config import get_settings
from app.tools.schemas import SendEmailArgs

logger = logging.getLogger(__name__)


@tool(args_schema=SendEmailArgs)
def send_email(to: str, subject: str, body: str, cc: str | None = None) -> str:
    """Draft and send an email to a recipient.

    The system pauses and asks the user to APPROVE the draft (to, cc, subject, body)
    before anything is sent. Use lookup_contact first to get the recipient's address.
    Returns JSON describing whether the email was sent, dry-run, or failed.
    """
    settings = get_settings()
    sender = settings.sender_address

    if settings.email_mode == "dry_run":
        logger.info("[dry_run] Email to %s | subject=%r | %d chars", to, subject, len(body))
        return json.dumps(
            {
                "sent": False,
                "status": "dry_run",
                "to": to,
                "cc": cc,
                "subject": subject,
                "message": (
                    "EMAIL_MODE=dry_run: the email was NOT actually sent. "
                    "Set EMAIL_MODE=smtp in .env with Gmail credentials to send for real."
                ),
            }
        )

    # --- Real SMTP send ---
    if not settings.smtp_user or not settings.smtp_password or not settings.smtp_password.get_secret_value():
        raise RuntimeError(
            "SMTP is not configured. Set SMTP_USER and SMTP_PASSWORD (Gmail App Password) "
            "in .env, or switch EMAIL_MODE=dry_run."
        )
    if not sender:
        raise RuntimeError("EMAIL_FROM / SMTP_USER is not set.")

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = subject
    msg.set_content(body)

    recipients = [to] + ([cc] if cc else [])

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(settings.smtp_user, settings.smtp_password.get_secret_value())
        server.send_message(msg, from_addr=sender, to_addrs=recipients)

    logger.info("Email sent to %s (subject=%r)", recipients, subject)
    return json.dumps(
        {
            "sent": True,
            "status": "sent",
            "from": sender,
            "to": to,
            "cc": cc,
            "subject": subject,
            "message": f"Email sent successfully to {', '.join(recipients)}.",
        }
    )
