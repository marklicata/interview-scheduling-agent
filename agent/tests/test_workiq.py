"""WorkIQCalendar: the Graph provider's behavior over Work IQ's MCP tools (HTTP mocked)."""
import json

import httpx
import pytest

from scheduling_agent.hosts.m365.workiq_tools import WorkIQCalendar, WorkIQClient


class FakeWorkIQ:
    """Speaks just enough MCP streamable HTTP; records every tools/call."""

    def __init__(self, handler, sse=False):
        self.handler = handler          # (tool, arguments) -> MCP tool result dict
        self.sse = sse
        self.calls = []
        self.headers_seen = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.headers_seen.append(dict(request.headers))
        msg = json.loads(request.content)
        if "id" not in msg:  # notification
            return httpx.Response(202)
        if msg["method"] == "initialize":
            body = {"jsonrpc": "2.0", "id": msg["id"], "result": {
                "protocolVersion": "2025-06-18", "serverInfo": {"name": "workiq", "version": "test"}}}
            return httpx.Response(200, json=body, headers={"Mcp-Session-Id": "sess-1"})
        tool, args = msg["params"]["name"], msg["params"]["arguments"]
        self.calls.append((tool, args))
        result = self.handler(tool, args)
        if isinstance(result, httpx.Response):
            return result
        body = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        if self.sse:
            text = f"event: message\ndata: {json.dumps(body)}\n\n"
            return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=body)


def ok(data, code=200):
    return {"content": [], "structuredContent": {"results": [{"data": data, "statusCode": code, "error": None}]}}


def action_ok(data, code=200):
    """do_action's observed form: structuredContent is the entity result itself (no results list)."""
    return {"content": [], "structuredContent": {"statusCode": code, "data": data}, "isError": False, "_meta": {}}


def calendar(handler, sse=False, people=None, candidates=None):
    fake = FakeWorkIQ(handler, sse=sse)
    client = WorkIQClient("tok", client=httpx.Client(transport=httpx.MockTransport(fake)))
    people = people or {"me": "me@contoso.com", "ana": "ana@contoso.com", "cand": "cand@example.com"}
    return WorkIQCalendar("tok", None, people, candidates or {"cand"}, client=client), fake


SCHEDULE = {"value": [
    {"scheduleId": "ana@contoso.com",
     "scheduleItems": [
         {"status": "busy", "isPrivate": False, "start": {"dateTime": "2026-12-01T17:00:00.0000000"},
          "end": {"dateTime": "2026-12-01T18:00:00.0000000"}},
         {"status": "tentative", "start": {"dateTime": "2026-12-01T19:00:00"}, "end": {"dateTime": "2026-12-01T19:30:00"}},
         {"status": "oof", "start": {"dateTime": "2026-12-02T00:00:00"}, "end": {"dateTime": "2026-12-03T00:00:00"}}],
     "workingHours": {"daysOfWeek": ["monday", "tuesday"], "startTime": "09:00:00.0000000",
                      "endTime": "17:00:00.0000000", "timeZone": {"name": "Pacific Standard Time"}}},
    {"scheduleId": "me@contoso.com", "error": {"message": "Permission denied to view free/busy"}}]}


@pytest.mark.parametrize("sse", [False, True])
def test_get_schedule_uses_do_action_and_keeps_statuses_without_contents(sse):
    cal, fake = calendar(lambda t, a: action_ok(SCHEDULE), sse=sse)
    out = {e["participant_id"]: e for e in
           cal.get_schedule(["ana", "me", "cand"], "2026-12-01T00:00:00Z", "2026-12-04T00:00:00Z")}

    assert fake.calls[0][0] == "do_action"
    assert fake.calls[0][1]["actionUrl"] == "/me/calendar/getSchedule"
    assert set(fake.calls[0][1]["jsonBody"]["schedules"]) == {"ana@contoso.com", "me@contoso.com"}  # never the candidate
    assert [e["status"] for e in out["ana"]["events"]] == ["busy", "tentative", "oof"]
    assert all("subject" not in e for e in out["ana"]["events"])
    assert out["ana"]["working_hours"] == {"days": ["Mon", "Tue"], "start": "09:00", "end": "17:00",
                                           "time_zone": "America/Los_Angeles"}
    assert out["me"]["status"] == "permission_denied"
    assert out["cand"]["status"] == "no_calendar"


def test_mcp_session_handshake_headers():
    cal, fake = calendar(lambda t, a: ok({"value": []}))
    cal.find_events(start="2026-12-01T00:00:00Z", end="2026-12-02T00:00:00Z")
    tool_call = fake.headers_seen[-1]
    assert tool_call["authorization"] == "Bearer tok"
    assert tool_call["mcp-session-id"] == "sess-1"
    assert "text/event-stream" in tool_call["accept"]


def test_find_events_by_window_and_by_idempotency_key_use_fetch():
    ev = {"id": "E1", "subject": "Interview", "start": {"dateTime": "2026-12-01T17:00:00"},
          "end": {"dateTime": "2026-12-01T18:00:00"}, "attendees": [{"emailAddress": {"address": "ana@contoso.com"}}],
          "singleValueExtendedProperties": [
              {"id": "String {00020329-0000-0000-C000-000000000046} Name x-scheduling-agent-idempotency-key",
               "value": "k1"}]}
    cal, fake = calendar(lambda t, a: ok({"value": [ev]}))
    assert cal.find_events(start="2026-12-01T00:00:00Z", end="2026-12-02T00:00:00Z")[0]["event_id"] == "E1"
    found = cal.find_events(idempotency_key="k1")
    assert found[0]["idempotency_key"] == "k1"

    window_url, key_url = fake.calls[0][1]["entityUrls"][0], fake.calls[1][1]["entityUrls"][0]
    assert fake.calls[0][0] == fake.calls[1][0] == "fetch"
    assert window_url.startswith("/me/calendarView?") and "startDateTime=2026-12-01T00:00:00" in window_url
    assert key_url.startswith("/me/events?") and "$filter=singleValueExtendedProperties" in key_url


def test_writes_route_to_entity_tools_and_keep_idempotency_stamp():
    def handler(tool, args):
        if tool == "create_entity":
            return ok({"id": "NEW", "start": {"dateTime": "2026-12-01T17:00:00"}, "end": {"dateTime": "2026-12-01T18:00:00"},
                       "onlineMeeting": {"joinUrl": "https://teams/x"}}, 201)
        return action_ok(None, 202) if tool == "do_action" else ok(None)

    cal, fake = calendar(handler)
    res = cal.create_event(session_id="s1", subject="Interview", start="2026-12-01T17:00:00Z",
                           end="2026-12-01T18:00:00Z", attendees=["ana"], idempotency_key="k1", online_meeting=True)
    assert res == {"status": "success", "event_id": "NEW", "invitations_sent_to": ["ana"], "join_url": "https://teams/x"}
    tool, args = fake.calls[0]
    assert (tool, args["parentUrl"]) == ("create_entity", "/me/events")
    assert args["jsonBody"]["transactionId"] == "k1"
    assert args["jsonBody"]["attendees"][0]["emailAddress"]["address"] == "ana@contoso.com"

    assert cal.update_event("NEW", {"subject": "Moved"})["status"] == "success"
    assert fake.calls[1][0] == "update_entity" and fake.calls[1][1]["entityUrl"] == "/me/events/NEW"
    assert cal.cancel_event("NEW", "sorry")["status"] == "success"
    assert fake.calls[2] == ("do_action", {"actionUrl": "/me/events/NEW/cancel", "jsonBody": {"comment": "sorry"}})
    assert cal.send_message(to=["ana"], subject="Hi", body="b")["status"] == "success"
    assert fake.calls[3][0] == "do_action" and fake.calls[3][1]["actionUrl"] == "/me/sendMail"


def test_tool_level_errors_map_to_provider_statuses():
    def handler(tool, args):
        return {"content": [], "structuredContent": {"results": [
            {"data": None, "statusCode": 403, "error": {"message": "Mutations are blocked by tenant policy"}}]}}

    cal, _ = calendar(handler)
    res = cal.create_event(subject="x", start="2026-12-01T17:00:00Z", end="2026-12-01T18:00:00Z", attendees=["ana"])
    assert res["status"] == "permission_denied" and "tenant policy" in res["detail"]


def test_http_errors_from_workiq_map_to_statuses():
    cal, _ = calendar(lambda t, a: httpx.Response(429, text="slow down", headers={"Retry-After": "7"}))
    res = cal.cancel_event("E1")
    assert res["status"] == "throttled" and res["retry_after_s"] == 7

    cal, _ = calendar(lambda t, a: httpx.Response(401, text="bad token"))
    assert cal.get_event("E1")["status"] == "permission_denied"


def test_unstructured_tool_error_is_not_success():
    cal, _ = calendar(lambda t, a: {"content": [{"type": "text", "text": "boom"}], "isError": True})
    assert cal.cancel_event("E1")["status"] == "error"


def test_lookup_people_uses_filter_not_search_and_skips_mailbox_settings():
    cal, fake = calendar(lambda t, a: ok({"value": [{"id": "u1", "displayName": "Ana Diaz", "mail": "ana@contoso.com"}]}))
    assert cal.lookup_people("Ana") == [{"id": "ana@contoso.com", "name": "Ana Diaz", "email": "ana@contoso.com",
                                         "time_zone": None, "location": None}]
    assert len(fake.calls) == 1
    url = fake.calls[0][1]["entityUrls"][0]
    assert "$filter=startswith(displayName,'Ana')" in url and "$search" not in url


# --- multiple accounts: never sc-*, ask when still ambiguous; resolve addresses found mid-turn -----------------

USERS = {"value": [
    {"id": "u1", "displayName": "Jordan Doe", "mail": "Jordan.Doe@contoso.com",
     "userPrincipalName": "jdoe@contoso.com"},
    {"id": "u2", "displayName": "Jordan Doe (NON EA SC ALT)", "mail": "sc-jdoe01@contoso.com",
     "userPrincipalName": "sc-jdoe01@contoso.com"}]}


def test_lookup_drops_sc_accounts_and_remembers_the_match():
    cal, _ = calendar(lambda t, a: ok(USERS))
    found = cal.lookup_people("Jordan")
    assert [m["email"] for m in found] == ["Jordan.Doe@contoso.com"]
    assert cal._address("Jordan.Doe@contoso.com") == "Jordan.Doe@contoso.com"


def test_get_schedule_accepts_an_email_found_mid_turn():
    """Regression: 'No email address for this person' for an address the agent had just looked up."""
    sched = {"value": [{"scheduleId": "Jordan.Doe@contoso.com", "scheduleItems": []}]}
    cal, fake = calendar(lambda t, a: action_ok(sched), people={})
    out = cal.get_schedule(["Jordan.Doe@contoso.com"], "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")
    assert out == [{"participant_id": "Jordan.Doe@contoso.com", "status": "ok", "events": []}]
    assert fake.calls[0][1]["jsonBody"]["schedules"] == ["jordan.doe@contoso.com"]


def test_sc_accounts_are_never_checked_or_invited():
    cal, fake = calendar(lambda t, a: ok({}), people={})
    out = cal.get_schedule(["sc-jdoe01@contoso.com"], "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")
    assert out[0]["status"] == "unknown" and "sc-*" in out[0]["detail"]
    res = cal.create_event(subject="x", start="2026-12-01T17:00:00Z", end="2026-12-01T18:00:00Z",
                           attendees=["ana@contoso.com", "SC-abc@contoso.com"])
    assert res["status"] == "invalid_request" and "SC-abc@contoso.com" in res["detail"]
    assert cal.update_event("E1", {"attendees": ["sc-x@contoso.com"]})["status"] == "invalid_request"
    assert fake.calls == []


def test_whoami_returns_primary_address():
    cal, fake = calendar(lambda t, a: ok({"displayName": "Jordan Doe", "mail": "Jordan.Doe@contoso.com"}))
    assert cal.whoami() == {"name": "Jordan Doe", "email": "Jordan.Doe@contoso.com"}
    assert fake.calls[0][1]["entityUrls"][0].startswith("/me?")


def test_each_call_is_logged_without_addresses_or_results(caplog):
    import logging

    def handler(tool, args):
        return {"content": [], "structuredContent": {"results": [
            {"data": None, "statusCode": 403, "error": {"message": "Access denied for jordan.doe@contoso.com"}}]}}

    cal, _ = calendar(handler)
    with caplog.at_level(logging.INFO, logger="scheduling_agent.m365.workiq"):
        cal.get_event("E1")
        cal._req("GET", "/users/jordan.doe@contoso.com/mailboxSettings")
    lines = [r.getMessage() for r in caplog.records]
    assert lines[0] == "workiq tool=fetch path=/me/events/E1 status=403 error=Access denied for <address>"
    assert "path=/users/<address>/mailboxSettings" in lines[1]
    assert not any("contoso.com" in line for line in lines)


def test_people_missing_from_get_schedule_response_are_reported_not_dropped():
    cal, _ = calendar(lambda t, a: action_ok({"value": []}))
    out = cal.get_schedule(["ana"], "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")
    assert out == [{"participant_id": "ana", "status": "unavailable",
                    "detail": "The calendar service returned no schedule for this person."}]


def test_unrecognized_result_logs_structure_not_values(caplog):
    import logging
    cal, _ = calendar(lambda t, a: {"content": [], "structuredContent": {"surprise": [{"x": "jordan.doe@contoso.com"}]}})
    with caplog.at_level(logging.WARNING, logger="scheduling_agent.m365.workiq"):
        out = cal.get_schedule(["ana"], "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")
    assert out[0]["status"] == "unavailable"
    line = next(r.getMessage() for r in caplog.records if "unrecognized" in r.getMessage())
    assert '"surprise": ["len=1", {"x": "str"}]' in line and "contoso" not in line
