"""The agent loop: one scheduling case in, one response out. Host-agnostic.

Hosts call `SchedulingAgentCore.handle(inputs, provider)` with the case (same shape as the harness's
AgentRequest.inputs) and a CalendarProvider. The result is a plain dict in the response contract's shape.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time

from .. import AGENT_NAME, __version__
from .disposition import compute_hint
from .fallbacks import DEFAULT_POLICY, FallbackPolicy
from .llm import ModelClient, default_model
from .pipeline_toolbox import PipelineToolbox
from .prompts import PIPELINE_SYSTEM_PROMPT, SYSTEM_PROMPT
from .toolbox import Toolbox

MAX_STEPS = 40
NUDGE = "You have been working on this for a while. Finish by calling submit_response."
_USE_PIPELINE = (
    False  # Non-pipeline: LLM picks disposition from full context; Decision-1 used as review_message sidecar only
)

# ---------------------------------------------------------------------------
# Step-by-step logging.  Set SCHEDULING_LOG_STEPS=1 to enable.
# Output goes to stderr so it doesn't interfere with harness stdout capture.
# Format is grep-friendly: every line starts with [<case-label>].
# ---------------------------------------------------------------------------
_VERBOSE: bool = bool(os.environ.get("SCHEDULING_LOG_STEPS"))
_log: logging.Logger = logging.getLogger("scheduling_agent")

if _VERBOSE and not _log.handlers and not logging.root.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(message)s"))
    _log.addHandler(_h)
    _log.setLevel(logging.DEBUG)


def _case_label(inputs: dict) -> str:
    """Short human-readable label used as the prefix on every log line."""
    cid = inputs.get("_case_id") or ""
    if cid:
        return str(cid)
    rec = (inputs.get("recruiter") or {}).get("id") or "?"
    cand_name = (inputs.get("candidate") or {}).get("name") or ""
    return f"{rec}/{cand_name[:10]}" if cand_name else rec


def _summarize_args(name: str, args: dict) -> str:
    """Condensed tool-argument summary for log lines — no large payloads."""
    if not args:
        return ""
    if name == "submit_response":
        return f"disposition={args.get('disposition')}"
    if name in ("check_availability", "get_schedule", "check_schedule"):
        pid = args.get("participant_id") or args.get("participant") or ""
        start = str(args.get("start") or args.get("window_start") or "")[:10]
        end = str(args.get("end") or args.get("window_end") or "")[:10]
        return f"{pid}  {start}→{end}" if end else f"{pid}  {start}"
    if name == "search_schedules":
        sess = args.get("sessions") or []
        return f"{len(sess)} session(s)"
    if name in ("create_event", "update_event", "cancel_event"):
        return str(args.get("session_id") or args.get("event_id") or "")
    if name == "send_message":
        return f"to={args.get('to', [])[:2]}"
    if name == "find_events":
        return str(args.get("start") or "")[:10]
    if name == "convert_times":
        v = args.get("instants") or args.get("instant") or ""
        return str(v)[:40]
    if name == "record_case_facts":
        return f"fields={list(args.keys())[:4]}"
    if name == "interpret_availability":
        return f"turns={len(args.get('conversation') or [])}"
    if name == "lookup_people":
        return str(args.get("names") or "")[:40]
    if name == "wait":
        return f"seconds={args.get('seconds')}"
    keys = list(args.keys())[:3]
    return "  ".join(f"{k}={str(args[k])[:20]}" for k in keys)


def _summarize_result(name: str, text: str, is_err: bool) -> str:
    """Key metrics extracted from a tool result for log lines."""
    if is_err:
        snippet = text[:100].replace("\n", " ")
        return f"ERROR  {snippet}"
    if name == "search_schedules":
        try:
            json_part = text.split("\n--- REPLY CHECKLIST")[0]
            d = json.loads(json_part)
            opts = len(d.get("options") or [])
            fits = len(d.get("near_fits") or [])
            cond = len(d.get("conditional_outside_working_hours") or [])
            checklist = "  CHECKLIST" if "\n--- REPLY CHECKLIST" in text else ""
            extra = f"  {cond}cond-hours" if cond else ""
            return f"{opts}opt  {fits}near-fit{extra}{checklist}"
        except Exception:  # noqa: BLE001
            return f"{len(text)}ch"
    if name == "submit_response":
        try:
            d = json.loads(text)
            if "error" in d:
                return f"REJECTED  {str(d['error'])[:80]}"
            return "ACCEPTED  final"
        except Exception:  # noqa: BLE001
            return "ACCEPTED  final"
    return f"{len(text)}ch"


def render_case(inputs: dict) -> str:
    case = dict(inputs)
    conv = []
    for i, t in enumerate(inputs.get("conversation") or []):
        conv.append(
            {"turn_index": i, **t}
            if isinstance(t, dict)
            else {"turn_index": i, "text": str(t)}
        )
    case["conversation"] = conv
    return (
        "Scheduling case (JSON). Reply after the last conversation turn.\n\n"
        + json.dumps(case, indent=1, default=str, ensure_ascii=False)
    )


class SchedulingAgentCore:
    name = AGENT_NAME
    version = __version__

    def __init__(
        self,
        model: ModelClient | None = None,
        policy: FallbackPolicy | None = None,
        max_steps: int = MAX_STEPS,
        raise_on_failure: bool = False,
    ):
        """raise_on_failure: re-raise model/service failures instead of answering "I couldn't finish". Evaluation
        hosts set it so outages (e.g. throttling) are recorded as evaluation errors, not as agent mistakes; product
        hosts leave it off so the recruiter always gets a truthful answer."""
        self.raise_on_failure = raise_on_failure
        self._model = model
        self.policy = policy or DEFAULT_POLICY
        self.max_steps = max_steps

    @property
    def model(self) -> ModelClient:
        if self._model is None:
            self._model = default_model()
        return self._model

    def handle(self, inputs: dict, provider) -> dict:
        started = time.monotonic()
        inputs = dict(inputs)
        label = _case_label(inputs)

        # Pipeline mode: enabled for real models (Copilot, Anthropic).
        # ScriptedModel (name == "scripted") uses the legacy tool sequence in tests.
        use_pipeline = _USE_PIPELINE and getattr(self.model, "name", "") != "scripted"
        if use_pipeline:
            box: Toolbox = PipelineToolbox(inputs, provider, self.policy)
            system_prompt = PIPELINE_SYSTEM_PROMPT
            hint = None
        else:
            hint = compute_hint(inputs)
            if hint is not None:
                inputs["_disposition_hint"] = hint
            box = Toolbox(inputs, provider, self.policy)
            system_prompt = SYSTEM_PROMPT

        model_name = getattr(self.model, "name", "?")
        hint_disp = (hint or {}).get("disposition") if hint else None
        if _VERBOSE:
            _log.info(
                "[%s] start  model=%s  hint=%s  pipeline=%s",
                label, model_name, hint_disp or "none", use_pipeline,
            )

        tools = box.tool_definitions()
        messages = [{"role": "user", "content": render_case(inputs)}]
        usage = {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "model_calls": 0,
        }
        trace = []
        nudged = False
        error = None
        step = 0

        def dispatch(name, args):
            if _VERBOSE:
                _log.info("[%s]   → %-24s  %s", label, name, _summarize_args(name, args))
            text, is_err = box.call(name, args)
            trace.append(
                {"tool": name, "input": args, "error": is_err, "result": text[:2000]}
            )
            if _VERBOSE:
                _log.info("[%s]   ← %-24s  %s", label, name, _summarize_result(name, text, is_err))
            return text, is_err

        try:
            if getattr(self.model, "loop_owner", False):
                # The model runtime (e.g. GitHub Copilot) runs the loop and calls our tools through dispatch.
                loop_usage = self.model.run_loop(
                    system_prompt,
                    tools,
                    messages[0]["content"],
                    dispatch,
                    lambda: box.final is not None,
                    NUDGE,
                )
                for k, v in loop_usage.items():
                    usage[k] = usage.get(k, 0) + v if isinstance(v, (int, float)) else v
            for _ in range(
                0 if getattr(self.model, "loop_owner", False) else self.max_steps
            ):
                turn = self.model.complete(system_prompt, tools, messages)
                step += 1
                usage["model_calls"] += 1
                for k, v in (turn.usage or {}).items():
                    usage[k] = usage.get(k, 0) + (v or 0)
                messages.append({"role": "assistant", "content": turn.raw_content})
                calls = [b for b in turn.blocks if b["type"] == "tool_use"]
                if _VERBOSE:
                    tok_in = (turn.usage or {}).get("input_tokens", 0)
                    tok_out = (turn.usage or {}).get("output_tokens", 0)
                    call_names = [c["name"] for c in calls] or ["(no tool calls)"]
                    _log.info(
                        "[%s] step%d  in=%d out=%d  calls=[%s]",
                        label, step, tok_in, tok_out, ", ".join(call_names),
                    )
                if turn.stop_reason == "refusal":
                    error = "the model declined this request"
                    if _VERBOSE:
                        _log.info("[%s] step%d  REFUSAL", label, step)
                    break
                if not calls:
                    if box.final is not None or nudged:
                        break
                    nudged = True
                    if _VERBOSE:
                        _log.info("[%s] step%d  no tool calls — sending nudge", label, step)
                    messages.append({"role": "user", "content": NUDGE})
                    continue
                results = []
                for c in calls:
                    text, is_err = dispatch(c["name"], c["input"])
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": c["id"],
                            "content": text,
                            **({"is_error": True} if is_err else {}),
                        }
                    )
                messages.append({"role": "user", "content": results})
                if box.final is not None:
                    break
        except Exception as exc:  # model/provider outage: report truthfully, never hide effects already caused
            if self.raise_on_failure:
                raise
            error = f"{type(exc).__name__}: {exc}"
            if _VERBOSE:
                _log.info("[%s] EXCEPTION  %s", label, error)

        elapsed = time.monotonic() - started
        usage["elapsed_s"] = round(elapsed, 2)
        if box.final is not None:
            resp = dict(box.final)
        else:
            resp = self._incomplete(box, error)

        if _VERBOSE:
            _log.info(
                "[%s] done  disposition=%s  steps=%d  model_calls=%d  "
                "in=%d/out=%d tokens  %.1fs",
                label, resp.get("disposition", "?"), step, usage["model_calls"],
                usage.get("input_tokens", 0), usage.get("output_tokens", 0), elapsed,
            )
        resp["usage"] = usage
        if box.settings_changed:
            resp["recruiter_settings"] = dict(box.saved_settings)
        if box.case_changed:
            resp["case_facts"] = {
                k: box.inputs.get(k)
                for k in ("candidate", "interviewers", "interview_plan", "policies")
                if box.inputs.get(k) is not None
            }
        resp["trace"] = {
            "agent": f"{self.name} {self.version}",
            "model": getattr(self.model, "name", "?"),
            "effects": box.effects,
            "assumptions": box.assumptions,
            "tool_calls": trace,
            **({"error": error} if error else {}),
        }
        return resp

    @staticmethod
    def _incomplete(box: Toolbox, error: str | None) -> dict:
        done = [
            e
            for e in box.effects
            if e["status"] in ("success", "deduplicated", "already_exists")
        ]
        lines = ["I couldn't finish this request" + (f" ({error})." if error else ".")]
        if done:
            lines.append(
                "These actions did complete: "
                + "; ".join(
                    f"{e['action']} {e.get('target')} ({e['status']})" for e in done
                )
                + "."
            )
        else:
            lines.append("Nothing was booked, changed, or sent.")
        lines.append("Please retry, or take this case over manually.")
        return {
            "disposition": "recover_partial" if done else "report_incomplete",
            "message": " ".join(lines),
            "secondary_dispositions": [],
            "options": [],
            "clarifying_questions": [],
            "stated_times": [],
            "drafts": [],
            "memory_updates": [],
        }
