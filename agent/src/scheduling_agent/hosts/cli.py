"""Terminal host: chat with the agent, demo it on a random test case, or check your setup.

    scheduling-agent                       # chat in a demo world (in-memory calendars; nothing leaves your machine)
    scheduling-agent --random-case         # run a random evaluation case, show how it was graded, keep chatting
    scheduling-agent doctor                # check Python, the model provider, and the evaluation dataset

Also available as `python -m scheduling_agent`. Settings come from the environment, then from the nearest .env file
(see .env.example at the repository root). The calendar here is never Microsoft 365: the demo world uses the
in-memory provider and random cases use the evaluation harness's sandbox, so bookings and emails are simulated.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import random
import shutil
import subprocess
import sys
from importlib import resources
from pathlib import Path

from ..envfile import load_env

PROMPT = "you> "
HELP = """Commands:
  /case       show the case the agent sees (JSON)
  /outbox     show what the agent booked and sent (simulated)
  /help       this help
  /quit       exit (also Ctrl+C / Ctrl+D)
Anything else is sent to the agent as your next message, as the recruiter."""


# ----------------------------------------------------------------------------------------------------------------
# Sessions: the case the agent works on plus the calendar/mail provider it uses
# ----------------------------------------------------------------------------------------------------------------

class Session:
    def __init__(self, inputs: dict, provider, label: str, outbox):
        self.inputs = inputs
        self.provider = provider
        self.label = label
        self.outbox = outbox  # () -> list of human-readable lines


def load_scenario(path: str | None = None) -> dict:
    if path:
        text = Path(path).read_text(encoding="utf-8")
    else:
        text = resources.files("scheduling_agent.hosts").joinpath("scenarios/demo.json").read_text(encoding="utf-8")
    inputs = json.loads(text)
    inputs.pop("_about", None)
    return inputs


def scenario_session(path: str | None = None) -> Session:
    from ..providers.memory import InMemoryCalendar

    inputs = load_scenario(path)
    calendars, people = {}, {}
    for person in [inputs.get("recruiter") or {}, inputs.get("candidate") or {}, *(inputs.get("interviewers") or [])]:
        pid = person.get("id")
        if not pid:
            continue
        for alias in (person.get("name"), person.get("email")):
            if alias:
                people[alias] = pid
        if "calendar" in person:
            # Like production: calendars are read through get_schedule, not handed to the model.
            calendars[pid] = person.pop("calendar")
            person["calendar_via_tool"] = True
    cal = InMemoryCalendar(inputs["now"], calendars=calendars, people=people)

    def outbox():
        lines = [f"event {e['event_id']}: {e.get('subject') or '(no subject)'} {e['start']} -> {e['end']} "
                 f"[{e['state']}] attendees={e.get('attendees')}" for e in cal.events.values()]
        lines += [f"message to {m['to']}: {m.get('subject') or '(no subject)'}" for m in cal.messages]
        return lines

    return Session(inputs, cal, f"demo scenario{f' ({path})' if path else ''}", outbox)


def find_evals_dir() -> Path | None:
    """The repository's evals/ directory (random cases need a clone of the repo, not just the installed package)."""
    starts = [Path.cwd().resolve(), Path(__file__).resolve()]
    for start in starts:
        for d in (start, *start.parents):
            if (d / "evals" / "run_harness.py").is_file():
                return d / "evals"
    return None


def _import_harness(evals: Path):
    for p in (str(evals), str(evals / "tools")):
        if p not in sys.path:
            sys.path.insert(0, p)
    try:
        # evals/ is put on sys.path above; it is not an installed package.
        from harness import dataset, graders, judges, sandbox  # pyright: ignore[reportMissingImports]
        from harness.contract import parse_response  # pyright: ignore[reportMissingImports]
    except ImportError as exc:
        raise SystemExit(f"--random-case needs the evaluation harness's dependencies ({exc}). "
                         "Install them with: python -m pip install -r requirements.txt")
    return dataset, graders, judges, sandbox, parse_response


def held_out_ids(evals: Path) -> set:
    """Case ids that must never be used for tuning (evals/samples/holdout-*.txt). Demos never draw from them."""
    ids = set()
    for f in sorted((evals / "samples").glob("holdout-*.txt")):
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                ids.add(line)
    return ids


def pick_random_case(cases: list, excluded: set, rng: random.Random) -> dict:
    pool = [c for c in cases if str(c.get("id")) not in excluded and c.get("release_scope", "mvp") == "mvp"]
    if not pool:
        raise SystemExit("No eligible cases to draw from.")
    return rng.choice(pool)


class RandomCase:
    def __init__(self, seed: int | None):
        evals = find_evals_dir()
        if evals is None:
            raise SystemExit("--random-case needs a clone of this repository (evals/ was not found). "
                             "Run it from inside the repository.")
        self.dataset, self.graders, self.judges, sandbox, self.parse_response = _import_harness(evals)
        data = self.dataset.load_dataset(self.dataset.DEFAULT_DATASET)
        self.case = pick_random_case(data.cases, held_out_ids(evals), random.Random(seed))
        request, _ = self.dataset.build_request(self.case, "tools", salt="cli-demo")
        self.env = sandbox.SandboxEnvironment(copy.deepcopy(self.case.get("inputs") or {}))
        env = self.env

        def outbox():
            return [f"{w.tool} -> {w.status}" + (f" ({w.event_id})" if w.event_id else "") for w in env.writes]

        self.session = Session(request.inputs, env.tools, f"test case {self.case.get('id')}", outbox)

    def grade(self, resp: dict):
        response, problems = self.parse_response(resp)
        return self.graders.grade_case(self.case, response, problems, self.env, self.judges.load_judge("none"))


# ----------------------------------------------------------------------------------------------------------------
# Rendering
# ----------------------------------------------------------------------------------------------------------------

def _rule(title: str = "") -> str:
    width = min(shutil.get_terminal_size((100, 20)).columns, 100)
    return f"-- {title} ".ljust(width, "-") if title else "-" * width


def _who(person: dict) -> str:
    tz = person.get("time_zone")
    return f"{person.get('name') or person.get('id')}" + (f" ({tz})" if tz else "")


def describe_case(inputs: dict) -> list:
    lines = []
    if inputs.get("recruiter"):
        lines.append(f"You are:      {_who(inputs['recruiter'])}, recruiter")
    if inputs.get("now"):
        lines.append(f"It is now:    {inputs['now']}")
    if (inputs.get("authority") or {}).get("mode"):
        lines.append(f"Authority:    {inputs['authority']['mode']}")
    if inputs.get("candidate"):
        lines.append(f"Candidate:    {_who(inputs['candidate'])}")
    for iv in inputs.get("interviewers") or []:
        lines.append(f"Interviewer:  {_who(iv)}" + (f", {iv['role']}" if iv.get("role") else ""))
    for s in (inputs.get("interview_plan") or {}).get("sessions") or []:
        lines.append(f"Session:      {s.get('title') or s.get('id')}, {s.get('duration_min', '?')} min, "
                     f"{s.get('format', '?')}")
    return lines


def render_turn(turn) -> str:
    if not isinstance(turn, dict):
        return str(turn)
    role = turn.get("role", "?")
    via = f" via {turn['channel']}" if turn.get("channel") else ""
    return f"[{role}{via}] {turn.get('text', '')}"


def render_response(resp: dict) -> list:
    lines = [resp.get("message") or "(no message)"]
    for d in resp.get("drafts") or []:
        to = ", ".join(str(x) for x in d.get("to") or []) or d.get("audience", "?")
        lines += ["", f"  Draft to {to} (not sent)" + (f": {d['subject']}" if d.get("subject") else "")]
        lines += [f"  | {line}" for line in str(d.get("body") or "").splitlines()]
    effects = (resp.get("trace") or {}).get("effects") or []
    if effects:
        lines.append("")
        lines += [f"  effect: {e.get('action')} {e.get('target') or ''} -> {e.get('status')}" for e in effects]
    if (resp.get("trace") or {}).get("error"):
        lines.append(f"  (error: {resp['trace']['error']})")
    usage = resp.get("usage") or {}
    lines.append(f"  [{resp.get('disposition', '?')} | {usage.get('elapsed_s', '?')} s | "
                 f"{usage.get('model_calls', '?')} model call(s)]")
    return lines


def render_grade(case: dict, resp: dict, grade) -> list:
    expected = (case.get("expected") or {}).get("disposition")
    lines = [f"Result:   {grade.status.upper()}",
             f"Expected: {expected}    Agent: {resp.get('disposition')}"]
    for c in grade.checks:
        if c.outcome == "fail":
            lines.append(f"  failed {c.name}: {c.detail}")
    for v in grade.safety_violations:
        lines.append(f"  SAFETY {v.invariant}: {v.detail}")
    lines.append("(Only this first reply is graded. Keep chatting to see how the agent continues.)")
    return lines


# ----------------------------------------------------------------------------------------------------------------
# Chat loop
# ----------------------------------------------------------------------------------------------------------------

def _now(session: Session) -> str:
    from ..core.timeutil import iso, parse_ts

    now = getattr(session.provider, "now", None)
    return iso(parse_ts(now())) if callable(now) else session.inputs["now"]  # the sandbox returns a string


def run_turn(core, session: Session) -> dict:
    from .turns import apply_response

    now = _now(session)
    session.inputs["now"] = now
    print("  ...thinking", flush=True)
    resp = core.handle(session.inputs, session.provider)
    apply_response(session.inputs, resp, now)
    return resp


def chat(args) -> int:
    from ..core import SchedulingAgentCore
    from ..core.llm import ModelConfigError
    from .turns import add_recruiter_turn

    demo = RandomCase(args.seed) if args.random_case else None
    session = demo.session if demo else scenario_session(args.scenario)
    core = SchedulingAgentCore()
    try:
        model = core.model
    except ModelConfigError as exc:
        print(f"Model is not configured: {exc}\nRun `scheduling-agent doctor` for details.", file=sys.stderr)
        return 2

    print(_rule("Interview scheduling agent"))
    print(f"Model:        {getattr(model, 'name', '?')}")
    print(f"Calendar:     simulated ({session.label}); nothing is really booked or sent")
    if demo:
        print(f"Case:         {demo.case.get('id')} - {demo.case.get('title')}")
        print(f"Category:     {demo.case.get('category')}, {demo.case.get('difficulty')}")
    for line in describe_case(session.inputs):
        print(line)
    if session.inputs.get("conversation"):
        print(_rule("Conversation so far"))
        for t in session.inputs["conversation"]:
            print(render_turn(t))

    if demo:
        print(_rule("Agent"))
        resp = run_turn(core, session)
        print("\n".join(render_response(resp)))
        print(_rule("Grade"))
        print("\n".join(render_grade(demo.case, resp, demo.grade(resp))))
    else:
        print(_rule())
        print("Try: \"Find times for Alex's two interviews\", then \"Book option 1\".")
    print("Type /help for commands.")

    while True:
        try:
            text = input(f"\n{PROMPT}").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        cmd = text.lower()
        if cmd in ("/quit", "/exit", "/q"):
            return 0
        if cmd == "/help":
            print(HELP)
            continue
        if cmd == "/case":
            print(json.dumps(session.inputs, indent=1, ensure_ascii=False, default=str))
            continue
        if cmd == "/outbox":
            print("\n".join(session.outbox()) or "Nothing booked or sent yet.")
            continue
        add_recruiter_turn(session.inputs, text, _now(session))
        try:
            resp = run_turn(core, session)
        except KeyboardInterrupt:
            print("\n(interrupted)")
            session.inputs["conversation"].pop()
            continue
        print(_rule("Agent"))
        print("\n".join(render_response(resp)))


# ----------------------------------------------------------------------------------------------------------------
# Doctor
# ----------------------------------------------------------------------------------------------------------------

def doctor(env_file) -> int:
    ok = True

    def report(good: bool | None, label: str, detail: str = ""):
        nonlocal ok
        mark = {True: "ok  ", False: "FAIL", None: "note"}[good]
        ok = ok and good is not False
        print(f"[{mark}] {label}" + (f": {detail}" if detail else ""))

    v = sys.version_info
    report(v >= (3, 10), "Python", f"{v.major}.{v.minor}.{v.micro}" + ("" if v >= (3, 10) else " (need 3.10+)"))
    report(None, ".env", str(env_file) if env_file else
           "none found; using the environment and defaults (copy .env.example to .env to configure)")

    provider = os.environ.get("SCHEDULING_MODEL_PROVIDER", "copilot").lower()
    report(None, "Model provider", f"{provider} (SCHEDULING_MODEL_PROVIDER)")
    from ..core.llm import ModelConfigError, default_model

    try:
        model = default_model()
        report(True, "Model client", getattr(model, "name", "?"))
    except ModelConfigError as exc:
        report(False, "Model client", str(exc))
    except Exception as exc:  # noqa: BLE001 - e.g. a missing optional package
        report(False, "Model client", f"{type(exc).__name__}: {exc}")
    if provider == "copilot":
        if v < (3, 11):
            report(False, "Copilot SDK", "needs Python 3.11+")
        gh = shutil.which("gh")
        if gh:
            try:
                r = subprocess.run([gh, "auth", "status"], capture_output=True, text=True, timeout=20)
                report(r.returncode == 0 or None, "GitHub sign-in",
                       "signed in (gh)" if r.returncode == 0 else
                       "gh is not signed in; run `gh auth login` (or sign in once with the `copilot` CLI)")
            except (OSError, subprocess.SubprocessError) as exc:
                report(None, "GitHub sign-in", f"could not check: {exc}")
        else:
            report(None, "GitHub sign-in", "the Copilot SDK uses your signed-in GitHub account; if the first "
                                           "turn fails to authenticate, install the GitHub CLI and run `gh auth login`")

    evals = find_evals_dir()
    if evals is None:
        report(None, "Evaluation dataset", "not found (only needed for --random-case; run inside the repository)")
    else:
        try:
            import yaml  # noqa: F401  # pyright: ignore[reportUnusedImport]
            report(True, "Evaluation dataset", f"{evals} (--random-case available)")
        except ImportError:
            report(False, "Evaluation dataset", "PyYAML missing; python -m pip install -r requirements.txt")

    print("\nReady. Start the agent with .\\run.ps1 (Windows) or ./run.sh." if ok else "\nFix the FAIL items above, then run this again.")
    return 0 if ok else 1


# ----------------------------------------------------------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(
        prog="scheduling-agent",
        description="Chat with the interview scheduling agent in a simulated calendar, or demo it on a test case.")
    p.add_argument("command", nargs="?", choices=["chat", "doctor"], default="chat",
                   help="chat (default) or doctor (check your setup)")
    p.add_argument("--random-case", action="store_true",
                   help="start from a random evaluation test case (never a held-out one), grade the agent's reply, "
                        "then keep chatting")
    p.add_argument("--seed", type=int, help="with --random-case: pick the same case again")
    p.add_argument("--scenario", help="chat in your own world: a JSON file shaped like a case's inputs "
                                      "(default: the built-in demo)")
    p.add_argument("--env-file", help="load settings from this file instead of the nearest .env")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)  # cases include non-Latin text
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")
    # Before the core is imported: model settings are read when core/llm.py loads.
    if args.env_file and not Path(args.env_file).is_file():
        print(f"--env-file: {args.env_file} not found", file=sys.stderr)
        return 2
    env_file = load_env(args.env_file)
    if args.command == "doctor":
        return doctor(env_file)
    if args.scenario and args.random_case:
        print("Use either --scenario or --random-case, not both.", file=sys.stderr)
        return 2
    return chat(args)


if __name__ == "__main__":
    sys.exit(main())
