"""Resolve how a user refers to someone ("MJ", "my boss", "Sam", "skip") against their working circle.

The working circle comes from the provider's related_people(): manager, manager's manager, peers, direct reports,
and frequent collaborators, each labeled with a relationship. The circle is preferred over a bare directory search
because that is who the user means almost every time; the agent must still say which person it assumed.
"""
from __future__ import annotations

import re

RELATIONSHIP_WORDS = [
    (re.compile(r"\b(skip|skip[- ]level|boss'?s boss|manager'?s manager)\b"), "manager's manager"),
    (re.compile(r"\b(boss|manager|mgr|supervisor|lead)\b"), "manager"),
    (re.compile(r"\b(reports?|directs?|team members?|my team)\b"), "direct report"),
    (re.compile(r"\b(peers?|teammates?|colleagues?)\b"), "peer (same manager)"),
]

ASSUMPTION_INSTRUCTION = ("These matches come from the user's own working circle (manager, peers, reports, frequent "
                          "collaborators). If you use one, tell the user who you took them to mean and how they're "
                          "related (e.g. 'I took MJ to be Mary Jones, your manager') so they can correct you.")


def _words(name: str) -> list[str]:
    name = re.sub(r"\(.*?\)", " ", name or "")          # drop "(NON EA SC ALT)", "(she/her)", etc.
    return [w for w in re.split(r"[\s,.\-_/]+", name) if w]


def _initials(name: str) -> str:
    return "".join(w[0] for w in _words(name)).lower()


def _matches(query: str, person: dict) -> bool:
    q = query.strip().lower()
    if not q:
        return False
    if "@" in q:                                          # an address means exactly that person
        return q == (person.get("email") or "").lower()
    name = person.get("name") or ""
    words = [w.lower() for w in _words(name)]
    local = (person.get("email") or "").split("@", 1)[0].lower()
    compact = q.replace(".", "").replace(" ", "")
    if " " not in q and 2 <= len(compact) <= 4 and compact.isalpha():
        inits = _initials(name)
        if compact == inits or (len(inits) > len(compact) and compact == inits[0] + inits[-1]):
            return True                                       # "MJ" -> Mary Jones / Mary Ann Jones
    if q == name.lower() or any(w.startswith(q) for w in words):
        return True                                       # "sam", "jones", full name
    if " " in q and all(any(w.startswith(part) for w in words) for part in q.split()):
        return True                                       # "mary j"
    return bool(local) and (local.startswith(compact) or local == q)


def match_related(query: str, related: list) -> list:
    """People in the working circle the query plausibly refers to, closest relationship first."""
    q = (query or "").lower()
    for pattern, relationship in RELATIONSHIP_WORDS:
        if pattern.search(q):
            hits = [p for p in related if p.get("relationship") == relationship]
            if hits:
                return hits
    return [p for p in related if _matches(query, p)]
