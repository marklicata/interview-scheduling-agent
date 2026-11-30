#!/usr/bin/env python3
"""Check what the scheduling agent can do through Work IQ, signed in as you.

Runs the production WorkIQCalendar code (hosts/m365/workiq_tools.py), not a copy:

  1. connect + whoami                  fetch /me
  2. availability for you + colleagues getSchedule via do_action: statuses + working hours only
  3. your own events                   calendarView via fetch
  4. people lookup                     /users $filter via fetch
  5. (--write) booking round trip      create a 15-min event on YOUR calendar only (no other attendees),
                                       find it again by idempotency key (duplicate-booking protection),
                                       then delete it

Prints statuses and counts, never subjects or bodies.

    agent/.venv/Scripts/python.exe scripts/workiq_probe.py you@microsoft.com colleague1@microsoft.com ...
    agent/.venv/Scripts/python.exe scripts/workiq_probe.py you@microsoft.com colleague@microsoft.com --write

Sign-in uses the Nexus app (admin-consented for WorkIQAgent.Ask) until interview-schedule-bot gets its own consent.
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent" / "src"))

from scheduling_agent.hosts.m365.workiq_tools import (  # noqa: E402
    WORKIQ_SCOPE, WorkIQCalendar, WorkIQClient, WorkIQTransportError)

CLIENT_ID = "f87f1f37-53a2-4cde-9e82-d2450a3f04c8"   # Nexus AI - Web/Core (public client, localhost redirect)
TENANT_ID = "72f988bf-86f1-41af-91ab-2d7cd011db47"


def token_for(login_hint: str) -> str:
    import msal
    app = msal.PublicClientApplication(CLIENT_ID, authority=f"https://login.microsoftonline.com/{TENANT_ID}")
    res = app.acquire_token_interactive([WORKIQ_SCOPE], login_hint=login_hint)
    if "access_token" not in res:
        raise SystemExit(f"sign-in failed: {res.get('error')}: {res.get('error_description')}")
    claims = json.loads(base64.urlsafe_b64decode(res["access_token"].split(".")[1] + "=="))
    print(f"[token] app={claims.get('appid') or claims.get('azp')} aud={claims.get('aud')} "
          f"scp={claims.get('scp')} user={claims.get('upn') or claims.get('preferred_username')}")
    return res["access_token"]


def step(title: str):
    print(f"\n=== {title} ===")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("me", help="your email (organizer)")
    ap.add_argument("others", nargs="*", help="colleagues to check availability for")
    ap.add_argument("--write", action="store_true", help="create + find + delete a test event on your calendar")
    a = ap.parse_args()

    token = token_for(a.me)
    client = WorkIQClient(token)
    people = {a.me: a.me, **{o: o for o in a.others}}
    cal = WorkIQCalendar(token, None, people, client=client)

    step("1. connect + whoami")
    try:
        print(f"server: {client.initialize()}")
    except WorkIQTransportError as exc:
        print(f"FAILED to connect: {exc}")
        return 1
    resp, err = cal._req("GET", "/me", params={"$select": "displayName,mail"})
    print(err or f"HTTP {resp.status_code}: {resp.json() if resp.status_code < 300 else resp.text[:300]}")

    step("2. availability (getSchedule) for the next 3 days")
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    for entry in cal.get_schedule(list(people), now.isoformat(), (now + timedelta(days=3)).isoformat()):
        evs = entry.get("events") or []
        kinds = sorted({e["status"] for e in evs})
        print(f"- {entry['participant_id']}: {entry['status']}"
              + (f", {len(evs)} blocks {kinds}, {sum('subject' in e for e in evs)} with subjects visible" if entry["status"] == "ok" else "")
              + (f", working hours {entry['working_hours']}" if entry.get("working_hours") else "")
              + (f" -- {entry.get('detail')}" if entry.get("detail") else ""))

    step("3. your calendarView, next 3 days")
    evs = cal.find_events(start=now.isoformat(), end=(now + timedelta(days=3)).isoformat())
    print(f"{len(evs)} events" if not (evs and "status" in evs[0]) else f"FAILED: {evs[0]}")

    step("4. people lookup")
    q = (a.others[0] if a.others else a.me).split("@")[0][:4]
    found = cal.lookup_people(q)
    print(f"query {q!r}: " + (f"FAILED: {found[0]['error']}" if found and "error" in found[0] else f"{len(found)} matches"))

    if a.write:
        step("5. booking round trip on your own calendar")
        key = f"probe-{uuid.uuid4().hex[:12]}"
        start = now + timedelta(days=7, hours=2)
        res = cal.create_event(session_id="workiq-probe", subject="[scheduling-agent probe - safe to delete]",
                               start=start.isoformat(), end=(start + timedelta(minutes=15)).isoformat(),
                               attendees=[a.me], idempotency_key=key)
        print(f"create: {res}")
        if res.get("status") == "success":
            again = cal.find_events(idempotency_key=key)
            ok = len(again) == 1 and again[0].get("idempotency_key") == key
            print(f"find by idempotency key: {'OK' if ok else 'NOT FOUND - duplicate protection would not work'} ({again})")
            resp, err = cal._req("DELETE", f"/me/events/{res['event_id']}")
            print(f"delete: {err or resp.status_code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
