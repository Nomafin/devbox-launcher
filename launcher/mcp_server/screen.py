"""What an agent's pane shows right now: a prompt to type into, a dialog
waiting for someone, or neither. Read from `runtime.screen`, never typed into
unless it is a prompt.

Measured against Claude Code 2.1.353. The input box is a `❯` line between two
horizontal rules (the top one may carry the session's name); a permission or
other choice dialog replaces it with a numbered list whose selected option is
marked `❯ 1.`.
"""

import re

PROMPT, DIALOG, OTHER = "prompt", "dialog", "other"

_RULE = re.compile(r"^[\s─━]*─{8,}")
_CURSOR = re.compile(r"^[\s│]*❯")
_OPTION = re.compile(r"^[\s│]*❯\s*\d+\.")
_ASKING = re.compile(r"Do you want|Would you like|Allow .*\?|requires approval", re.I)
_BOX = re.compile(r"[│╭╮╰╯─━┃]+")
# The spinner line Claude shows while it works ("esc to interrupt").
_BUSY = re.compile(r"esc to interrupt", re.I)
DIALOG_CHARS = 600


def _lines(text: str) -> list[str]:
    return [l.replace("\u00a0", " ").rstrip() for l in (text or "").splitlines()]


def classify(text: str) -> str:
    """The input box is at the bottom, under at most a few status lines;
    earlier `❯` lines are the conversation's own history."""
    lines = _lines(text)
    while lines and not lines[-1].strip():
        lines.pop()
    tail = len(lines) - 10
    for i in range(len(lines) - 2, max(tail, 0), -1):
        if _CURSOR.match(lines[i]) and not _OPTION.match(lines[i]) \
                and _RULE.match(lines[i - 1]) and any(_RULE.match(l) for l in lines[i + 1:i + 4]):
            return PROMPT
    if any(_OPTION.match(l) for l in lines[-25:]) or any(_ASKING.search(l) for l in lines[-15:]):
        return DIALOG
    return OTHER


def busy(text: str) -> bool:
    return bool(_BUSY.search(text or ""))


def dialog_text(text: str) -> str:
    """The dialog, for reading aloud: from the last rule above its first
    option (or question) to the end, without box drawing."""
    lines = _lines(text)
    end = len(lines)
    first = next((i for i, l in enumerate(lines) if _OPTION.match(l)), None)
    if first is None:
        first = next((i for i in range(len(lines) - 1, -1, -1) if _ASKING.search(lines[i])), end)
    start = max(0, first - 12)
    for i in range(first - 1, start - 1, -1):
        if _RULE.match(lines[i]):
            start = i + 1
            break
    out = []
    for line in lines[start:end]:
        line = _BOX.sub(" ", line).replace("❯", " ").strip()
        if line:
            out.append(re.sub(r"\s{2,}", " ", line))
    joined = "\n".join(out)
    return joined if len(joined) <= DIALOG_CHARS else joined[:DIALOG_CHARS].rstrip() + " …"
