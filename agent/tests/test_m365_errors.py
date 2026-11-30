import logging
from types import SimpleNamespace

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import ClientResponseError, RequestInfo  # noqa: E402
from multidict import CIMultiDict, CIMultiDictProxy  # noqa: E402
from yarl import URL  # noqa: E402

from scheduling_agent.hosts.m365 import errors  # noqa: E402

TOKEN_URL = ("https://api.botframework.com/api/usertoken/GetTokenOrSignInResource"
             "?userId=29:secret-user&connectionName=graph&state=eyJuYW1lIjoiTWFyayJ9")


def http_error(url: str, status: int) -> ClientResponseError:
    info = RequestInfo(URL(url), "GET", CIMultiDictProxy(CIMultiDict()), URL(url))
    return ClientResponseError(info, (), status=status, message="Internal Server Error")


def test_missing_oauth_connection_is_reported_as_sign_in_setup_problem():
    kind, msg = errors.classify(http_error(TOKEN_URL, 500))
    assert kind == "sign_in_unavailable"
    assert "sign-in" in msg and "Nothing was booked or sent" in msg


@pytest.mark.parametrize("status,kind", [(401, "graph_denied"), (403, "graph_denied"), (429, "service_busy"),
                                         (503, "service_busy"), (400, "unexpected")])
def test_graph_errors(status, kind):
    assert errors.classify(http_error("https://graph.microsoft.com/v1.0/me/calendar/getSchedule", status))[0] == kind


def test_unknown_errors_are_generic():
    assert errors.classify(ValueError("boom")) == ("unexpected", errors.GENERIC)
    assert errors.classify(TimeoutError())[0] == "service_busy"


def test_user_message_never_contains_raw_error_details():
    err = http_error(TOKEN_URL, 500)
    text = errors.user_message(errors.classify(err), "abc12345")
    assert "abc12345" in text
    for leaked in ("botframework", "userId", "29:secret-user", "eyJ", "Internal Server Error", "500"):
        assert leaked not in text


def test_log_line_has_incident_and_context_but_no_query_string(caplog):
    activity = SimpleNamespace(type="message", id="act-1", channel_id="msteams",
                               conversation=SimpleNamespace(id="conv-1"),
                               from_property=SimpleNamespace(aad_object_id="aad-1"), text="private message text")
    with caplog.at_level(logging.ERROR, logger="scheduling_agent.m365"):
        errors.log_incident(http_error(TOKEN_URL, 500), "abc12345", "sign_in_unavailable", "turn", activity)
    line = caplog.records[0].getMessage()
    assert "incident=abc12345" in line and "kind=sign_in_unavailable" in line
    assert "http_status=500" in line and "api.botframework.com/api/usertoken/GetTokenOrSignInResource" in line
    assert "conversation=conv-1" in line and "channel=msteams" in line
    assert "userId=" not in line and "private message text" not in line
