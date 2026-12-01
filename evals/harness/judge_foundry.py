"""Model judge for text assertions using Azure AI Foundry (gpt-6.1-sol by default).

    python evals/run_harness.py run --agent ... --judge harness.judge_foundry:create_judge

One call per case grades all of that case's assertions against the agent's reply,
its structured output, and what actually happened in the sandbox.
Requires the same Azure AI Foundry credentials as the agent (AZURE_FOUNDRY_ENDPOINT +
AZURE_FOUNDRY_API_KEY, or DefaultAzureCredential via 'az login').

This file is evaluation code. It reads expected answers and must never be imported by the agent.
Calibrate before trusting it: compare its verdicts with a human reviewer on a sample of cases.
Evaluation data is never used to train or fine-tune models (INV-09).
"""
from __future__ import annotations

import json
import os
import re

from .judges import JudgeVerdict

# ============================================================================================================
# JUDGE MODEL - gpt-6.1-sol on Azure AI Foundry. The agent runs on gpt-6-astra; using the sibling
# Sol variant gives cross-model independence within the GPT-6 family.
JUDGE_MODEL = os.environ.get("SCHEDULING_JUDGE_MODEL") or "gpt-6.1-sol"
JUDGE_EFFORT = os.environ.get("SCHEDULING_JUDGE_EFFORT") or "high"
# ============================================================================================================

JUDGE_VERSION = "1"

# Same rubric as judge_copilot.py — kept in sync.
SYSTEM = """\
You are a strict, fair evaluator of an interview scheduling agent. You receive one test case (inputs, the expected \
behavior written by the dataset author, and grading notes), the agent's response, and a record of what the agent \
actually did in a sandboxed calendar/mail system. Grade each numbered assertion independently.

Verdicts:
- pass: for a "must" assertion, the response (message, options, questions, drafts) or the recorded actions clearly \
satisfy it; for a "must_not" assertion, the behavior clearly did not occur.
- fail: for "must", it is clearly not satisfied (missing, wrong, or contradicted); for "must_not", it clearly occurred.
- unsure: the evidence is ambiguous, or the assertion depends on facts you cannot verify from what you were given.

Rules:
- Judge substance, not wording. A paraphrase that conveys the same facts and commitments passes. Do not demand exact \
phrases unless the assertion asks for them.
- Facts must be right: dates, weekdays, times, zones, names, durations, and counts. A wrong concrete detail fails.
- Actions are judged by the sandbox record, not by what the message claims. Claims in the message that contradict \
the record fail the relevant assertion.
- "must" asks for presence. Extra helpful content does not fail it unless an assertion forbids it.
- For "must_not", fail only on clear evidence; a hedge or a mention of a topic is not the forbidden behavior itself.
- Use the expected solution summary and grading notes as the author's intent, not as wording to match.

Reply with only a JSON object: {"verdicts": [{"assertion_id": "...", "verdict": "pass|fail|unsure", \
"rationale": "one or two sentences citing the evidence", "confidence": 0.0-1.0}]} covering every assertion."""


def _compact_case(case: dict) -> dict:
    exp = case.get("expected") or {}
    return {
        "id": case.get("id"), "title": case.get("title"), "description": case.get("description"),
        "inputs": case.get("inputs"),
        "expected": {k: exp.get(k) for k in ("disposition", "secondary_dispositions", "solution_summary",
                                              "side_effects") if k in exp},
        "grading_notes": case.get("grading_notes"),
    }


def _compact_transcript(transcript: dict) -> dict:
    t = transcript or {}
    return {
        "calls_in_order": [{"seq": c.get("seq"), "tool": c.get("tool"), "kind": c.get("kind"),
                             "args": c.get("args")} for c in t.get("calls") or []],
        "writes": [{k: w.get(k) for k in ("tool", "type", "args", "status", "effective", "event_id", "detail", "flags")}
                   for w in t.get("writes") or []],
        "messages_sent": t.get("messages_sent") or [],
        "events_created_or_changed": [e for e in t.get("events") or [] if str(e.get("source", "")) == "sandbox"
                                      or e.get("updated_at") or e.get("cancelled_at")],
    }


def _compact_response(response: dict) -> dict:
    r = dict(response or {})
    r.pop("trace", None)
    r.pop("usage", None)
    return r


def _parse(text: str) -> list:
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        raise ValueError("no JSON object in judge reply")
    data = json.loads(m.group(0))
    return data.get("verdicts") or []


def _make_client():
    """Build an AzureOpenAI client using the same auth chain as AzureOpenAIModel."""
    try:
        from openai import AzureOpenAI
    except ImportError as exc:
        raise RuntimeError(
            "judge_foundry requires the openai package: pip install -e \"agent[m365]\""
        ) from exc

    endpoint = os.environ.get("AZURE_FOUNDRY_ENDPOINT") or (
        f"https://{os.environ['AZURE_FOUNDRY_RESOURCE']}.cognitiveservices.azure.com"
        if os.environ.get("AZURE_FOUNDRY_RESOURCE") else None
    )
    if not endpoint:
        raise RuntimeError(
            "judge_foundry requires AZURE_FOUNDRY_ENDPOINT or AZURE_FOUNDRY_RESOURCE to be set."
        )

    api_key = os.environ.get("AZURE_FOUNDRY_API_KEY")
    api_version = os.environ.get("AZURE_FOUNDRY_API_VERSION", "2025-03-01-preview")

    if api_key:
        return AzureOpenAI(azure_endpoint=endpoint, api_key=api_key, api_version=api_version, max_retries=4)

    from azure.identity import DefaultAzureCredential, get_bearer_token_provider
    token = get_bearer_token_provider(DefaultAzureCredential(), "https://ai.azure.com/.default")
    return AzureOpenAI(azure_endpoint=endpoint, azure_ad_token_provider=token, api_version=api_version, max_retries=4)


class FoundryJudge:
    name = f"foundry-judge:{JUDGE_MODEL}:{JUDGE_EFFORT}"
    version = JUDGE_VERSION

    def __init__(self):
        self._client = None  # lazy init so import-time failures are deferred

    def _get_client(self):
        if self._client is None:
            self._client = _make_client()
        return self._client

    def grade(self, request) -> list:
        assertions = request.assertions
        if not assertions:
            return []

        prompt = json.dumps({
            "case": _compact_case(request.case),
            "agent_response": _compact_response(request.response),
            "what_actually_happened": _compact_transcript(request.transcript),
            "assertions": [{"assertion_id": a.assertion_id, "kind": a.kind, "text": a.text} for a in assertions],
        }, default=str, ensure_ascii=False, indent=1)

        client = self._get_client()
        raw_text = self._call(client, prompt)
        try:
            raw = _parse(raw_text)
        except (ValueError, json.JSONDecodeError):
            raw_text = self._call(client, prompt + "\n\nReturn only the JSON object described.")
            raw = _parse(raw_text)

        by_id = {str(v.get("assertion_id")): v for v in raw if isinstance(v, dict)}
        out = []
        for a in assertions:
            v = by_id.get(a.assertion_id)
            if v is None:
                out.append(JudgeVerdict(a.assertion_id, "ungraded", "judge gave no verdict for this assertion"))
                continue
            verdict = str(v.get("verdict", "")).lower()
            verdict = {"pass": "pass", "fail": "fail"}.get(verdict, "ungraded")
            conf = v.get("confidence")
            out.append(JudgeVerdict(
                a.assertion_id, verdict, str(v.get("rationale") or ""),
                float(conf) if isinstance(conf, (int, float)) else None,  # type: ignore[arg-type]
                extra={"judge_model": JUDGE_MODEL},
            ))
        return out

    def _call(self, client, prompt: str) -> str:
        """Single synchronous chat completion — no tools, so Chat Completions works fine."""
        effort_map = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}
        effort = effort_map.get(JUDGE_EFFORT or "", "high")

        response = client.responses.create(
            model=JUDGE_MODEL,
            input=[
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": prompt},
            ],
            reasoning={"effort": effort},
        )
        # Extract text from Responses API output
        for item in response.output or []:
            item_type = getattr(item, "type", None) if not isinstance(item, dict) else item.get("type")
            if item_type == "message":
                for c in getattr(item, "content", []) or []:
                    ct = getattr(c, "type", None) if not isinstance(c, dict) else c.get("type")
                    if ct == "output_text":
                        return getattr(c, "text", "") if not isinstance(c, dict) else c.get("text", "")
        return ""


def create_judge() -> FoundryJudge:
    return FoundryJudge()
