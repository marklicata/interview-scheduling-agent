"""Terminal host: .env loading, the demo world, random-case selection, and a full turn with a scripted model."""
from __future__ import annotations

import io
import json
import os
import random
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from scheduling_agent.core import SchedulingAgentCore
from scheduling_agent.core.llm import ScriptedModel
from scheduling_agent.envfile import load_env, parse_env
from scheduling_agent.hosts import cli
from scheduling_agent.hosts.turns import add_recruiter_turn


def propose_first_option(system, tools, messages):
    last = messages[-1]["content"]
    if isinstance(last, str):
        return [{"type": "tool_use", "id": "a", "name": "search_schedules", "input": {}}]
    res = json.loads(last[0]["content"])
    if res.get("options"):
        return [{"type": "tool_use", "id": "b", "name": "submit_response", "input": {
            "disposition": "propose_options", "message": "Here is a time that works.",
            "options": [{"from_search": res["options"][0]["option_id"]}]}}]
    return [{"type": "tool_use", "id": "c", "name": "submit_response", "input": {
        "disposition": "report_infeasible", "message": "Nothing fits."}}]


class EnvFileTests(unittest.TestCase):
    def test_parse(self):
        env = parse_env('# comment\n\nA=1\nexport B = two \nC="quoted # not a comment"\nD=x # inline\nE=\nnoequals\n')
        self.assertEqual(env, {"A": "1", "B": "two", "C": "quoted # not a comment", "D": "x", "E": ""})

    def test_real_environment_wins(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text("SA_TEST_KEEP=file\nSA_TEST_NEW=file\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"SA_TEST_KEEP": "real"}):
                self.assertEqual(load_env(p), p)
                self.assertEqual(os.environ["SA_TEST_KEEP"], "real")
                self.assertEqual(os.environ["SA_TEST_NEW"], "file")
                os.environ.pop("SA_TEST_NEW")

    def test_missing_file_is_not_an_error(self):
        self.assertIsNone(load_env(Path(tempfile.gettempdir()) / "no-such-dir" / ".env"))


class DemoWorldTests(unittest.TestCase):
    def test_calendars_are_served_by_the_provider_not_the_case(self):
        s = cli.scenario_session()
        for iv in s.inputs["interviewers"]:
            self.assertNotIn("calendar", iv)
            self.assertTrue(iv["calendar_via_tool"])
        sched = s.provider.get_schedule(["Priya Shah", "sam.okafor@contoso.com"],
                                        "2026-12-08T00:00:00-08:00", "2026-12-10T00:00:00-08:00")
        self.assertEqual([x["status"] for x in sched], ["ok", "ok"])
        self.assertTrue(all(x["events"] for x in sched))

    def test_staff_identities_are_generic(self):
        s = cli.scenario_session()
        staff = [s.inputs["recruiter"], *s.inputs["interviewers"]]
        self.assertTrue(all(p["email"].endswith("@contoso.com") for p in staff))

    def test_a_turn_finds_valid_times_and_updates_the_case(self):
        s = cli.scenario_session()
        core = SchedulingAgentCore(model=ScriptedModel(propose_first_option))
        add_recruiter_turn(s.inputs, "Find times for Alex's two interviews", s.inputs["now"])
        with redirect_stdout(io.StringIO()):
            resp = cli.run_turn(core, s)
        self.assertEqual(resp["disposition"], "propose_options")
        self.assertEqual(s.inputs["conversation"][-1]["role"], "agent")
        self.assertEqual(len(s.inputs["case_state"]["prior_proposals"]), 1)
        self.assertEqual(s.outbox(), [])


class RandomCaseTests(unittest.TestCase):
    def test_never_draws_held_out_or_non_mvp_cases(self):
        cases = [{"id": "A-1"}, {"id": "A-2"}, {"id": "A-3", "release_scope": "later"}]
        for seed in range(20):
            self.assertEqual(cli.pick_random_case(cases, {"A-2"}, random.Random(seed))["id"], "A-1")

    def test_random_case_runs_and_is_graded(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML not installed")
        evals = cli.find_evals_dir()
        if evals is None:
            self.skipTest("not running inside the repository")
        demo = cli.RandomCase(seed=7)
        self.assertNotIn(demo.case["id"], cli.held_out_ids(evals))
        self.assertNotIn("expected", demo.session.inputs)
        core = SchedulingAgentCore(model=ScriptedModel(propose_first_option))
        with redirect_stdout(io.StringIO()):
            resp = cli.run_turn(core, demo.session)
        self.assertIn(demo.grade(resp).status, ("pass", "fail", "ungraded"))
        self.assertTrue(cli.render_grade(demo.case, resp, demo.grade(resp)))

    def test_held_out_list_is_read(self):
        evals = cli.find_evals_dir()
        if evals is None:
            self.skipTest("not running inside the repository")
        self.assertGreater(len(cli.held_out_ids(evals)), 100)


if __name__ == "__main__":
    unittest.main()
