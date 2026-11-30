"""Turn bookkeeping shared by interactive hosts (Microsoft 365, terminal chat).

The core is stateless: each turn gets the whole case. Hosts append the recruiter's message, call the core, then fold
the response back into the case so the next turn sees what was said, proposed, done, and remembered.
"""
from __future__ import annotations


def add_recruiter_turn(inputs: dict, text: str, at: str) -> None:
    inputs.setdefault("conversation", []).append({"role": "recruiter", "at": at, "text": text})


def apply_response(inputs: dict, resp: dict, at: str) -> None:
    if "recruiter_settings" in resp:
        inputs.setdefault("recruiter", {})["settings"] = resp["recruiter_settings"]
    for k, v in (resp.get("case_facts") or {}).items():
        inputs[k] = v
    inputs.setdefault("conversation", []).append({"role": "agent", "at": at, "text": resp.get("message", "")})
    state = inputs.setdefault("case_state", {})
    if resp.get("options"):
        state.setdefault("prior_proposals", []).append({"at": at, "options": resp["options"]})
    for e in (resp.get("trace") or {}).get("effects") or []:
        state.setdefault("action_log", []).append(e)
    for m in resp.get("memory_updates") or []:
        memory = state.setdefault("memory", {})
        memory[str(m.get("key") or len(memory))] = m
