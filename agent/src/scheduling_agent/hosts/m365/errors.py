"""Turn-error handling for the Microsoft 365 host.

Recruiters get a short, plain message with a reference ID; operators get one structured log line carrying the
same ID plus the full traceback. Raw exception text never reaches the chat: it can contain service URLs,
user IDs, and encoded sign-in state.
"""
from __future__ import annotations

import logging
import uuid
from urllib.parse import urlsplit

log = logging.getLogger("scheduling_agent.m365")

NOTHING_CHANGED = "Nothing was booked or sent."

SIGN_IN_UNAVAILABLE = ("I couldn't start Microsoft sign-in, so I can't reach your calendar right now. "
                       "This is a setup problem on our side, not something you did. " + NOTHING_CHANGED)
SIGN_IN_FAILED = ("Microsoft sign-in didn't complete, so I can't reach your calendar. "
                  "Please send your message again to retry. " + NOTHING_CHANGED)
GRAPH_DENIED = ("Microsoft 365 refused access to a calendar or mailbox I needed. Check that you've granted the "
                "requested permissions and have access to the people involved. " + NOTHING_CHANGED)
SERVICE_BUSY = ("A Microsoft service I depend on is busy or unavailable. Please try again in a minute. "
                + NOTHING_CHANGED)
GENERIC = "Something went wrong on my side and I stopped. " + NOTHING_CHANGED


def new_incident_id() -> str:
    return uuid.uuid4().hex[:8]


def _http_details(err: BaseException) -> tuple[int | None, str, str]:
    """(status, host, path) for aiohttp/requests-style HTTP errors; query strings are dropped (they carry user IDs)."""
    status = getattr(err, "status", None) or getattr(getattr(err, "response", None), "status_code", None)
    url = getattr(getattr(err, "request_info", None), "real_url", None) or getattr(err, "url", None) \
        or getattr(getattr(err, "request", None), "url", None)
    if url is None:
        return status, "", ""
    parts = urlsplit(str(url))
    return status, parts.hostname or "", parts.path


def classify(err: BaseException) -> tuple[str, str]:
    """Map an exception to (kind, recruiter-facing message)."""
    status, host, path = _http_details(err)
    if "/api/usertoken/" in path.lower():
        # Token service: 404/500 here almost always means the bot's OAuth connection is missing or misconfigured.
        return ("sign_in_unavailable", SIGN_IN_UNAVAILABLE) if status is None or status >= 404 \
            else ("sign_in_failed", SIGN_IN_FAILED)
    if host.endswith("graph.microsoft.com"):
        if status in (401, 403):
            return "graph_denied", GRAPH_DENIED
        if status in (429, 502, 503, 504):
            return "service_busy", SERVICE_BUSY
    if status in (429, 502, 503, 504) or isinstance(err, (TimeoutError, ConnectionError)):
        return "service_busy", SERVICE_BUSY
    return "unexpected", GENERIC


def user_message(kind_message: tuple[str, str], incident: str) -> str:
    return f"{kind_message[1]} (Reference: {incident})"


def log_incident(err: BaseException, incident: str, kind: str, where: str, activity=None) -> None:
    """One searchable ERROR line (`incident=<id>`) with conversation context but no message text, plus traceback."""
    status, host, path = _http_details(err)
    ctx = {}
    if activity is not None:
        ctx = {
            "activity_type": getattr(activity, "type", None),
            "activity_id": getattr(activity, "id", None),
            "channel": getattr(activity, "channel_id", None),
            "conversation": getattr(getattr(activity, "conversation", None), "id", None),
            "user_aad": getattr(getattr(activity, "from_property", None), "aad_object_id", None),
        }
    http = f" http_status={status} http_target={host}{path}" if host or status else ""
    fields = " ".join(f"{k}={v}" for k, v in ctx.items() if v)
    log.error("incident=%s kind=%s where=%s error=%s%s %s", incident, kind, where, type(err).__name__, http, fields,
              exc_info=err)
