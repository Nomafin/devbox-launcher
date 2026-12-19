"""Which agent a spoken name means.

Voice input is sloppy: "Analyst threat", "analyst slash threat", "devbox
launcher". Names are compared with case and everything but letters and digits
removed, so spaces can stand for `/` or `-`. A bare project means its main
agent, and a bare agent name is enough when only one project has it. Anything
else is not guessed at: the caller gets the candidates.
"""

import difflib
import re
from dataclasses import dataclass, field

from ..agents.model import MAIN


def squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


@dataclass
class Resolution:
    key: str | None
    candidates: list[str] = field(default_factory=list)


def _split(query: str) -> tuple[str, str] | None:
    q = re.sub(r"\s+slash\s+", "/", query.strip().lower())
    if "/" not in q:
        return None
    project, _, name = q.partition("/")
    return project, name


def resolve(query: str, keys: list[str]) -> Resolution:
    """keys: <project>/<name> of every agent that may be addressed."""
    q = squash(query)
    if not q:
        return Resolution(None, [])
    parts = {k: k.partition("/")[::2] for k in keys}

    split = _split(query)
    if split:
        p, n = squash(split[0]), squash(split[1]) or squash(MAIN)
        hits = [k for k, (kp, kn) in parts.items() if squash(kp) == p and squash(kn) == n]
        if len(hits) == 1:
            return Resolution(hits[0], hits)
        if hits:
            return Resolution(None, sorted(hits))

    whole = [k for k, (kp, kn) in parts.items() if squash(kp + kn) == q]
    project = [k for k, (kp, kn) in parts.items() if kn == MAIN and squash(kp) == q]
    exact = sorted(set(whole + project))
    if len(exact) == 1:
        return Resolution(exact[0], exact)
    if exact:
        return Resolution(None, exact)

    named = sorted(k for k, (kp, kn) in parts.items() if squash(kn) == q)
    if len(named) == 1:
        return Resolution(named[0], named)
    if named:
        return Resolution(None, named)

    # Not found: offer what it might have been, never pick one.
    contains = [k for k in keys if q in squash(k)]
    close = difflib.get_close_matches(q, [squash(k) for k in keys], n=5, cutoff=0.6)
    by_squash = {squash(k): k for k in keys}
    out = list(dict.fromkeys(sorted(contains) + [by_squash[c] for c in close]))
    return Resolution(None, out[:8])
