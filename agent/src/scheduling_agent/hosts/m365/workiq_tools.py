"""CalendarProvider backed by Work IQ (Microsoft 365 data through the hosted Work IQ MCP server).

Same behavior as GraphCalendar: WorkIQCalendar subclasses it and only replaces the transport. Every Graph call
GraphCalendar makes is routed to the equivalent Work IQ structured tool on the same Graph-style path:

    GET    <path>?<query>                 -> fetch          {"entityUrls": [path?query]}
    POST   <collection>/events            -> create_entity  {"parentUrl": path, "jsonBody": body}
    PATCH  <entity>                       -> update_entity  {"entityUrl": path, "jsonBody": body}
    DELETE <entity>                       -> delete_entity  {"entityUrl": path}
    POST   <action> (getSchedule, cancel, sendMail) -> do_action {"actionUrl": path, "jsonBody": body}

Availability: get_schedule uses calendar/getSchedule, which returns free/tentative/busy/oof/workingElsewhere blocks
and working hours for anyone in the organization without access to their calendar contents. We never read other
people's calendars; subjects appear only where the owner shares them.

The natural-language `ask` tool is deliberately not used: the core needs exact per-person statuses, idempotent
writes, and confirmation gates, which a prose answer cannot guarantee.

Authentication: the signed-in recruiter's delegated token for api://workiq.svc.cloud.microsoft/WorkIQAgent.Ask
(Bot Service OAuth connection; see scripts/setup-graph-oauth.sh). Work IQ does not support app-only tokens.
Tenant policy blocks Work IQ mutations by default; writes fail with permission_denied until it is enabled.

Protocol: MCP streamable HTTP (JSON-RPC 2.0 over POST; responses are JSON or a single-message SSE stream). The
server is stateless, so this is a small synchronous client rather than the async MCP SDK; it suits the core's
worker thread. Tool argument names and result shapes match the Nexus WorkIQ client (structuredContent.results[0]).
"""
from __future__ import annotations

import itertools
import logging
import re
import json
from urllib.parse import urlencode

import httpx

from .graph_tools import GraphCalendar

log = logging.getLogger("scheduling_agent.m365.workiq")

WORKIQ_MCP_URL = "https://workiq.svc.cloud.microsoft/mcp"
WORKIQ_SCOPE = "api://workiq.svc.cloud.microsoft/WorkIQAgent.Ask"
PROTOCOL_VERSION = "2025-06-18"


class WorkIQTransportError(Exception):
    def __init__(self, message: str, status_code: int | None = None, retry_after: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class WorkIQClient:
    """Minimal synchronous MCP client for the Work IQ hosted server."""

    def __init__(self, token: str, client: httpx.Client | None = None, url: str = WORKIQ_MCP_URL,
                 timeout: float = 30.0):
        self.token = token
        self.url = url
        self.http = client or httpx.Client(timeout=timeout)
        self._ids = itertools.count(1)
        self._session_id: str | None = None
        self._initialized = False
        self.server_info: dict = {}

    def _headers(self) -> dict:
        h = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
        if self._initialized:
            h["MCP-Protocol-Version"] = PROTOCOL_VERSION
        if self._session_id:
            h["Mcp-Session-Id"] = self._session_id
        return h

    @staticmethod
    def _parse(resp: httpx.Response, want_id) -> dict:
        ctype = resp.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            data_lines: list[str] = []
            for line in resp.text.splitlines() + [""]:
                if line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
                elif not line.strip() and data_lines:
                    msg = json.loads("\n".join(data_lines))
                    data_lines = []
                    if isinstance(msg, dict) and msg.get("id") == want_id:
                        return msg
            raise WorkIQTransportError("Work IQ stream ended without a response", resp.status_code)
        return resp.json()

    def _post(self, payload: dict) -> httpx.Response:
        resp = self.http.post(self.url, headers=self._headers(), json=payload)
        if resp.status_code >= 400:
            raise WorkIQTransportError(f"Work IQ HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code,
                                       resp.headers.get("Retry-After"))
        return resp

    def _rpc(self, method: str, params: dict) -> dict:
        rid = next(self._ids)
        resp = self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        msg = self._parse(resp, rid)
        if msg.get("error"):
            err = msg["error"]
            raise WorkIQTransportError(f"Work IQ JSON-RPC error {err.get('code')}: {err.get('message')}")
        return msg.get("result") or {}

    def initialize(self) -> dict:
        if self._initialized:
            return self.server_info
        rid = next(self._ids)
        resp = self._post({"jsonrpc": "2.0", "id": rid, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "interview-scheduling-agent", "version": "0.2"}}})
        self._session_id = resp.headers.get("Mcp-Session-Id") or None
        result = (self._parse(resp, rid).get("result") or {})
        self.server_info = result.get("serverInfo") or {}
        self._initialized = True
        try:  # notification; servers answer 202 with no body
            self.http.post(self.url, headers=self._headers(), json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        except httpx.HTTPError:
            pass
        return self.server_info

    def call_tool(self, name: str, arguments: dict) -> dict:
        """Returns the raw MCP tool result: {"content": [...], "structuredContent": {...}, "isError": bool}."""
        self.initialize()
        return self._rpc("tools/call", {"name": name, "arguments": arguments})


class _Response:
    """The slice of httpx.Response that GraphCalendar reads."""

    def __init__(self, status_code: int, data=None, headers: dict | None = None):
        self.status_code = status_code
        self._data = data
        self.headers = headers or {}
        self.text = json.dumps(data) if data is not None else ""

    def json(self):
        if self._data is None:
            raise ValueError("no body")
        return self._data


def _shape(obj, depth: int = 9):
    """Structure only (keys, types, list lengths), never values: safe to log."""
    if depth <= 0:
        return "..."
    if isinstance(obj, dict):
        return {k: _shape(v, depth - 1) for k, v in list(obj.items())[:20]}
    if isinstance(obj, list):
        return [f"len={len(obj)}"] + ([_shape(obj[0], depth - 1)] if obj else [])
    return type(obj).__name__


def _entity_response(item: dict) -> _Response:
    """One Work IQ entity result: {"data", "statusCode", "error"} -> Graph-like response."""
    code = item.get("statusCode")
    try:
        code = int(code) if code is not None else None
    except (TypeError, ValueError):
        code = None
    if item.get("error"):
        err = item["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        return _Response(code if code and code >= 400 else 502, {"error": {"message": msg}})
    data = item.get("data")
    return _Response(code or 200, data if isinstance(data, dict) else ({} if data is None else {"value": data}))


def _tool_result_to_response(result: dict) -> _Response:
    """Work IQ returns structured data in structuredContent, in two observed forms:
         fetch / entity tools: {"results": [{"data", "statusCode", "error"}]}
         do_action:            {"data", "statusCode"[, "error"]}
    Anything else falls back to the text content and logs its structure (never values)."""
    sc = result.get("structuredContent")
    if isinstance(sc, dict):
        if isinstance(sc.get("results"), list) and sc["results"]:
            return _entity_response(sc["results"][0] or {})
        if any(k in sc for k in ("data", "statusCode", "error")):
            return _entity_response(sc)
    text = "\n".join(c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict))
    if result.get("isError"):
        return _Response(502, {"error": {"message": text[:300] or "Work IQ tool error"}})
    if not text:
        log.warning("workiq unrecognized result shape=%s", json.dumps(_shape(
            {k: v for k, v in result.items() if k != "content"} | {"content": [
                c.get("type") for c in result.get("content") or [] if isinstance(c, dict)]})))
    try:
        parsed = json.loads(text) if text else {}
    except ValueError:
        parsed = {"result": text}
    return _Response(200, parsed if isinstance(parsed, dict) else {"value": parsed})


_EMAIL = re.compile(r"[^/\s'\"]+@[^/\s'\"]+")


def _log_call(tool: str, path: str, resp, err) -> None:
    """One line per Work IQ call: tool, path (addresses masked, no query), outcome. Never bodies or results."""
    safe_path = _EMAIL.sub("<address>", path)
    if err:
        log.warning("workiq tool=%s path=%s outcome=%s detail=%s", tool, safe_path, err.get("status"),
                    _EMAIL.sub("<address>", str(err.get("detail")))[:300])
    elif resp.status_code >= 300:
        try:
            msg = (resp.json().get("error") or {}).get("message", "")
        except ValueError:
            msg = ""
        log.warning("workiq tool=%s path=%s status=%s error=%s", tool, safe_path, resp.status_code,
                    _EMAIL.sub("<address>", str(msg))[:300])
    else:
        log.info("workiq tool=%s path=%s status=%s", tool, safe_path, resp.status_code)


def _route(method: str, path: str) -> str:
    method = method.upper()
    if method == "GET":
        return "fetch"
    if method == "PATCH":
        return "update_entity"
    if method == "DELETE":
        return "delete_entity"
    return "create_entity" if path.rstrip("/").endswith("/events") else "do_action"


class WorkIQCalendar(GraphCalendar):
    def __init__(self, token: str, organizer: str | None, people: dict, candidate_ids: set | None = None,
                 client: WorkIQClient | None = None):
        super().__init__(token, organizer, people, candidate_ids, client=httpx.Client(timeout=30))
        self.workiq = client or WorkIQClient(token)

    def _req(self, method, path, **kw):
        params, body = kw.get("params"), kw.get("json")
        tool = _route(method, path)
        if tool == "fetch":
            args = {"entityUrls": [path + ("?" + urlencode(params, safe="$(),'/: ") if params else "")]}
        elif tool == "create_entity":
            args = {"parentUrl": path, "jsonBody": body or {}}
        elif tool == "update_entity":
            args = {"entityUrl": path, "jsonBody": body or {}}
        elif tool == "delete_entity":
            args = {"entityUrl": path}
        else:
            args = {"actionUrl": path, "jsonBody": body or {}}
        resp, err = self._call(tool, args)
        _log_call(tool, path, resp, err)
        return resp, err

    def _call(self, tool, args):
        try:
            return _tool_result_to_response(self.workiq.call_tool(tool, args)), None
        except WorkIQTransportError as exc:
            if exc.status_code:
                headers = {"Retry-After": exc.retry_after} if exc.retry_after else {}
                return _Response(exc.status_code, {"error": {"message": str(exc)}}, headers), None
            return None, {"status": "error", "detail": f"Work IQ request failed: {exc}"}
        except httpx.TimeoutException:
            return None, {"status": "error", "detail": "Work IQ request timed out; outcome unknown"}
        except (httpx.HTTPError, ValueError) as exc:
            return None, {"status": "error", "detail": f"Work IQ request failed: {exc}"}

    def lookup_people(self, query):
        # $search needs the ConsistencyLevel header, which Work IQ can't forward; use $filter instead. Time zones
        # come from getSchedule working hours, not other people's mailboxSettings (not readable with delegated access).
        q = str(query).replace("'", "''").strip()
        resp, err = self._req("GET", "/users", params={
            "$filter": f"startswith(displayName,'{q}') or startswith(mail,'{q}') or startswith(userPrincipalName,'{q}')",
            "$select": "id,displayName,mail,userPrincipalName,officeLocation", "$top": "10"})
        if err or resp.status_code >= 300:
            return [{"error": (err or self._failure(resp))["detail"]}]
        out = []
        for u in self._primary_accounts(resp.json().get("value") or []):
            out.append({"id": u.get("mail") or u.get("id"), "name": u.get("displayName"), "email": u.get("mail"),
                        "time_zone": None, "location": u.get("officeLocation")})
            self._remember(u.get("mail") or u.get("id"), u.get("mail"))
        return out


__all__ = ["WorkIQCalendar", "WorkIQClient", "WorkIQTransportError", "WORKIQ_SCOPE", "WORKIQ_MCP_URL"]
