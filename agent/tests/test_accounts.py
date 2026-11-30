from scheduling_agent.core.accounts import is_secondary_account, usable_matches
from scheduling_agent.core.toolbox import Toolbox


def test_is_secondary_account():
    assert is_secondary_account("sc-jdoe01@contoso.com")
    assert is_secondary_account("SC-abc@contoso.com")
    assert is_secondary_account("sc-abc")
    assert not is_secondary_account("Jordan.Doe@contoso.com")
    assert not is_secondary_account("scott@contoso.com")
    assert not is_secondary_account(None)


def test_usable_matches_checks_email_upn_and_id_and_keeps_errors():
    m = [{"email": "a@x.com"}, {"email": None, "upn": "sc-1@x.com"}, {"id": "sc-2@x.com"}, {"error": "boom"}]
    assert usable_matches(m) == [{"email": "a@x.com"}, {"error": "boom"}]


class Directory:
    def __init__(self, matches):
        self.matches = matches

    def lookup_people(self, query):
        return self.matches


def lookup(matches):
    return Toolbox({"now": "2026-12-01T00:00:00Z"}, Directory(matches)).t_lookup_people("Jordan")


def test_single_remaining_account_after_dropping_sc_is_not_ambiguous():
    out = lookup([{"id": "Jordan.Doe@contoso.com", "email": "Jordan.Doe@contoso.com"},
                  {"id": "sc-jdoe01@contoso.com", "email": "sc-jdoe01@contoso.com"}])
    assert out == {"matches": [{"id": "Jordan.Doe@contoso.com", "email": "Jordan.Doe@contoso.com"}]}


def test_multiple_remaining_accounts_require_clarification():
    out = lookup([{"id": "a@x.com", "email": "a@x.com"}, {"id": "b@x.com", "email": "b@x.com"},
                  {"id": "sc-a@x.com", "email": "sc-a@x.com"}])
    assert out["ambiguous"] is True and "Ask the user" in out["instruction"]
    assert [m["email"] for m in out["matches"]] == ["a@x.com", "b@x.com"]
