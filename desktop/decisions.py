"""Decision helpers for the Neutron desktop app approval dialogs.

The resume payloads returned here are the exact same dicts the classic CLI
prompts return (see ``cli.ask_fs_permission`` / ``cli.ask_approval``); the
LangGraph approval node does not care which interface collected the human's
answer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.tools.fs_permissions import build_fs_permission_payload

EMAIL_ABORT_FEEDBACK = "User aborted the approval prompt."


@dataclass(frozen=True)
class MenuChoice:
    """One selectable row in an approval menu."""

    label: str
    value: str
    hint: str | None = None


def classify(payload: dict[str, Any]) -> str:
    """Return the dialog kind for an interrupt payload: email/blocked/typed/fs."""
    if payload.get("type") not in ("fs_permission", "tool_approval"):
        return "email"
    if payload.get("blocked"):
        return "blocked"
    if payload.get("requires_typed_yes"):
        return "typed"
    return "fs"


def is_fs_like(payload: dict[str, Any]) -> bool:
    return payload.get("type") in ("fs_permission", "tool_approval")


def menu_options(current: dict[str, Any]) -> list[MenuChoice]:
    """Options for a filesystem / guardrail / code-run approval (CLI parity)."""
    action = str(current.get("action") or "FS_ACTION")
    scope = current.get("scope_folder")
    options = [MenuChoice("Yes, allow once", "y")]
    if current.get("can_allow_session") and scope:
        options.append(
            MenuChoice(
                f"Yes, allow {action} inside {scope} for this session",
                "a",
                hint="resets on exit · never for DELETE",
            )
        )
    elif current.get("can_allow_session"):
        options.append(
            MenuChoice(
                f"Yes, allow {current.get('tool') or action} for this session",
                "a",
                hint="resets on exit",
            )
        )
    if current.get("edit_fields"):
        options.append(MenuChoice("Edit target path", "e"))
    options.append(MenuChoice("No, deny", "n"))
    return options


def fs_choice_decision(
    choice: str | None,
    current: dict[str, Any],
    edited_args: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Build the resume decision for a menu choice. ``None`` means "edit"."""
    if choice == "e":
        return None
    if choice is None or choice == "n":
        return {"approved": False, "aborted": choice is None}
    decision: dict[str, Any] = {"approved": True}
    if edited_args:
        decision["edited_args"] = dict(edited_args)
    if choice == "a":
        decision["allow_session"] = True
        if current.get("scope_folder"):
            decision["scope_folder"] = current.get("scope_folder")
    return decision


def apply_edit(
    current: dict[str, Any],
    new_values: dict[str, str],
    original_args: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Rebuild a permission payload from edited paths.

    Mirrors ``cli._edit_fs_payload`` plus the loop in ``ask_fs_permission``:
    a single edit field left empty aborts (``(None, None)``); with several
    fields an empty value keeps the current one. Returns
    ``(rebuilt_payload, edited_args)``.
    """
    fields = list(current.get("edit_fields") or [])
    tool_args = dict(current.get("tool_args") or {})
    if not fields:
        return None, None
    updated = dict(tool_args)
    for field in fields:
        cur = str(tool_args.get(field) or "")
        entered = str(new_values.get(field) or "").strip()
        if len(fields) == 1:
            if not entered:
                return None, None
            updated[field] = entered
        else:
            updated[field] = entered or cur
    rebuilt = build_fs_permission_payload(
        tool=str(current.get("tool") or ""),
        args=updated,
        tool_call_id=str(current.get("tool_call_id") or ""),
    )
    edited = {
        k: v
        for k, v in (rebuilt.get("tool_args") or {}).items()
        if original_args.get(k) != v
    }
    return rebuilt, edited


# --- Email prompts -----------------------------------------------------------
def email_send_decision() -> dict[str, Any]:
    return {"approved": True}


def email_reject_decision(feedback: str) -> dict[str, Any]:
    return {"approved": False, "feedback": feedback.strip() or None}


def email_abort_decision() -> dict[str, Any]:
    return {"approved": False, "feedback": EMAIL_ABORT_FEEDBACK}


# --- Filesystem / tool prompts ----------------------------------------------
def fs_aborted_decision() -> dict[str, Any]:
    return {"approved": False, "aborted": True}


def typed_yes_decision(entered: str, confirm_word: str) -> dict[str, Any]:
    """DESTRUCTIVE calls only pass with the exact confirmation word typed."""
    if entered.strip() == confirm_word:
        return {"approved": True, "typed_yes": True}
    return {"approved": False, "aborted": False, "typed_yes": False}


def blocked_or_denied_typed_decision() -> dict[str, Any]:
    return {"approved": False, "aborted": False, "typed_yes": False}


def describe_decision(payload: dict[str, Any], decision: dict[str, Any]) -> tuple[str, str]:
    """One-line transcript summary of a decision: ``(text, tone)``."""
    approved = bool(decision.get("approved"))
    if not is_fs_like(payload):
        if approved:
            return "Email approved — sending", "ok"
        if decision.get("feedback") == EMAIL_ABORT_FEEDBACK:
            return "Email cancelled", "muted"
        feedback = decision.get("feedback")
        if feedback:
            return f"Email rejected · feedback: {feedback}", "warn"
        return "Email rejected", "warn"

    tool = str(payload.get("tool") or "")
    action = str(payload.get("action") or "ACTION")
    label = f"{tool or 'tool'} · {action}" if tool else action
    if not approved:
        if decision.get("aborted"):
            return f"Cancelled — {label}", "muted"
        return f"Denied — {label}", "danger"

    if decision.get("typed_yes"):
        verb = "Approved with typed YES"
    elif decision.get("allow_session"):
        scope = decision.get("scope_folder") or payload.get("scope_folder")
        verb = f"Allowed for this session inside {scope}" if scope else "Allowed for this session"
    elif decision.get("edited_args"):
        verb = "Edited target & allowed"
    else:
        verb = "Allowed once"
    return f"{verb} — {label}", "ok"
