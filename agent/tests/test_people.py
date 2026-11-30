"""Resolving how the user refers to someone, against their working circle (generic test identities only)."""
import httpx

from scheduling_agent.core.people import match_related
from scheduling_agent.core.toolbox import Toolbox
from scheduling_agent.hosts.m365.workiq_tools import WorkIQCalendar, WorkIQClient

CIRCLE = [
    {"id": "mary.jones@contoso.com", "name": "Mary Jones", "email": "mary.jones@contoso.com", "relationship": "manager"},
    {"id": "pat.lee@contoso.com", "name": "Pat Lee", "email": "pat.lee@contoso.com", "relationship": "manager's manager"},
    {"id": "sam.ortiz@contoso.com", "name": "Sam Ortiz", "email": "sam.ortiz@contoso.com",
     "relationship": "peer (same manager)"},
    {"id": "sam.patel@contoso.com", "name": "Samantha Patel", "email": "sam.patel@contoso.com",
     "relationship": "works with often"},
    {"id": "ana.diaz@contoso.com", "name": "Ana Diaz (she/her)", "email": "ana.diaz@contoso.com",
     "relationship": "direct report"},
]


def names(found):
    return [p["name"] for p in found]


def test_initials_resolve_to_the_circle():
    assert names(match_related("MJ", CIRCLE)) == ["Mary Jones"]
    assert names(match_related("m.j.", CIRCLE)) == ["Mary Jones"]
    assert names(match_related("AD", CIRCLE)) == ["Ana Diaz (she/her)"]   # pronoun suffix ignored


def test_relationship_words():
    assert names(match_related("my boss", CIRCLE)) == ["Mary Jones"]
    assert names(match_related("my manager MJ", CIRCLE)) == ["Mary Jones"]
    assert names(match_related("my skip", CIRCLE)) == ["Pat Lee"]
    assert names(match_related("one of my reports", CIRCLE)) == ["Ana Diaz (she/her)"]


def test_first_names_and_prefixes():
    assert names(match_related("Sam", CIRCLE)) == ["Sam Ortiz", "Samantha Patel"]   # ambiguous -> ask
    assert names(match_related("sam o", CIRCLE)) == ["Sam Ortiz"]
    assert names(match_related("Jones", CIRCLE)) == ["Mary Jones"]


def test_email_query_matches_only_that_address():
    assert names(match_related("sam.patel@contoso.com", CIRCLE)) == ["Samantha Patel"]
    assert match_related("sam.other@contoso.com", CIRCLE) == []


class Provider:
    def __init__(self, related, directory):
        self._related_list, self.directory, self.directory_calls = related, directory, 0

    def related_people(self):
        return self._related_list

    def lookup_people(self, query):
        self.directory_calls += 1
        return self.directory


def lookup(provider, query):
    return Toolbox({"now": "2026-12-01T00:00:00Z"}, provider).t_lookup_people(query)


def test_tool_prefers_circle_and_asks_model_to_state_the_assumption():
    prov = Provider(CIRCLE, [{"id": "mj@contoso.com", "email": "mj@contoso.com"}])
    out = lookup(prov, "MJ")
    assert names(out["matches"]) == ["Mary Jones"] and out["source"] == "working_circle"
    assert "tell the user who you took them to mean" in out["instruction"]
    assert "ambiguous" not in out and prov.directory_calls == 0


def test_tool_flags_ambiguous_circle_matches():
    out = lookup(Provider(CIRCLE, []), "Sam")
    assert out["ambiguous"] is True and "Ask the user" in out["instruction"]


def test_tool_falls_back_to_directory_when_circle_has_nobody():
    prov = Provider(CIRCLE, [{"id": "zoe@contoso.com", "email": "zoe@contoso.com", "name": "Zoe Kim"}])
    out = lookup(prov, "Zoe")
    assert names(out["matches"]) == ["Zoe Kim"] and "source" not in out and prov.directory_calls == 1


def test_tool_works_with_providers_that_have_no_circle():
    class DirectoryOnly:
        def lookup_people(self, query):
            return [{"id": "a@contoso.com", "email": "a@contoso.com"}]
    assert lookup(DirectoryOnly(), "a")["matches"] == [{"id": "a@contoso.com", "email": "a@contoso.com"}]


def test_circle_never_includes_sc_accounts():
    circle = CIRCLE + [{"id": "sc-mj@contoso.com", "name": "Mary Jones (SC ALT)", "email": "sc-mj@contoso.com",
                        "relationship": "works with often"}]
    assert names(lookup(Provider(circle, []), "MJ")["matches"]) == ["Mary Jones"]


# --- provider: building the circle through Work IQ --------------------------------------------------------------

def _workiq(routes):
    import json

    def handler(request):
        msg = json.loads(request.content)
        if "id" not in msg:
            return httpx.Response(202)
        if msg["method"] == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        url = msg["params"]["arguments"]["entityUrls"][0].split("?")[0]
        data = routes.get(url)
        item = {"data": data, "statusCode": 200} if data is not None else {"statusCode": 403, "error": "denied"}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"],
                                         "result": {"structuredContent": {"results": [item]}}})

    client = WorkIQClient("tok", client=httpx.Client(transport=httpx.MockTransport(handler)))
    return WorkIQCalendar("tok", None, {}, client=client)


def test_related_people_labels_relationships_and_skips_denied_parts():
    me = {"displayName": "Jordan Doe", "mail": "jordan.doe@contoso.com"}
    mgr = {"id": "m1", "displayName": "Mary Jones", "mail": "mary.jones@contoso.com"}
    cal = _workiq({
        "/me": me,
        "/me/manager": mgr,
        "/users/m1/manager": {"id": "m0", "displayName": "Pat Lee", "mail": "pat.lee@contoso.com"},
        "/users/m1/directReports": {"value": [{"displayName": "Jordan Doe", "mail": "jordan.doe@contoso.com"},
                                              {"displayName": "Sam Ortiz", "mail": "sam.ortiz@contoso.com"}]},
        # /me/directReports denied (403) -> skipped
        "/me/people": {"value": [
            {"displayName": "Mary Jones", "scoredEmailAddresses": [{"address": "mary.jones@contoso.com"}],
             "personType": {"subclass": "OrganizationUser"}},
            {"displayName": "Vendor Rep", "scoredEmailAddresses": [{"address": "rep@vendor.example"}],
             "personType": {"subclass": "PersonalContact"}},
            {"displayName": "Alt Account", "scoredEmailAddresses": [{"address": "sc-jdoe01@contoso.com"}],
             "personType": {"subclass": "OrganizationUser"}},
            {"displayName": "Lee Chen", "scoredEmailAddresses": [{"address": "lee.chen@contoso.com"}],
             "personType": {"subclass": "OrganizationUser"}}]},
    })
    circle = {p["name"]: p["relationship"] for p in cal.related_people()}
    assert circle == {"Mary Jones": "manager", "Pat Lee": "manager's manager", "Sam Ortiz": "peer (same manager)",
                      "Lee Chen": "works with often"}
    assert cal._address("lee.chen@contoso.com") == "lee.chen@contoso.com"
    assert cal.related_people() is cal.related_people()  # cached
