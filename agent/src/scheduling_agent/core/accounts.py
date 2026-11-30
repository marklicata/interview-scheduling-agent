"""Which directory accounts may be scheduled against.

Many people have several accounts, but only one manages their calendar. Secondary accounts named sc-*
(smart-card / alternate admin accounts, e.g. "sc-jdoe01@contoso.com") never hold a person's
working calendar, so the agent never looks them up, checks their availability, or invites them.
If more than one usable account remains for a person, the user must choose; the agent never picks.
"""
from __future__ import annotations

SECONDARY_PREFIXES = ("sc-",)

AMBIGUOUS_INSTRUCTION = ("More than one account matches. Ask the user which account manages this person's "
                         "calendar before checking availability or inviting anyone; do not pick one yourself.")
SECONDARY_DETAIL = ("sc-* accounts are secondary accounts and never manage a calendar; ask for the person's "
                    "primary account.")


def is_secondary_account(address) -> bool:
    """True for sc-* accounts (by email or UPN local part, case-insensitive)."""
    local = str(address or "").strip().lower().split("@", 1)[0]
    return local.startswith(SECONDARY_PREFIXES)


def usable_matches(matches: list) -> list:
    """Drop secondary accounts from directory results (checks email, UPN, and id)."""
    out = []
    for m in matches or []:
        if not isinstance(m, dict) or "error" in m:
            out.append(m)
            continue
        if any(is_secondary_account(m.get(k)) for k in ("email", "upn", "id") if m.get(k)):
            continue
        out.append(m)
    return out
