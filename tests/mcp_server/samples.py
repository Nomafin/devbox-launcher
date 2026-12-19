"""Screens and transcript entries as Claude Code 2.1.353 produces them."""

import json

RULE = "─" * 80
PROMPT = f"""● Done. The PR is up.

✻ Baked for 14s · done 3:37 PM

{"─" * 57} analyst/threat ─
❯\u00a0
{RULE}
  ⏵⏵ auto mode on (shift+tab to cycle)
"""

BUSY = f"""● Running 5 shell commands…
✻ Forging… (2m 19s · ↓ 9.0k tokens · thought for 7s)
  ⎿  Tip: Use /btw to ask a side question without interrupting Claude
{"─" * 57} analyst/threat ─
❯\u00a0
{RULE}
  ⏵⏵ auto mode on (shift+tab to cycle) · esc to interrupt
"""

# A user prompt in the history starts with ❯ too, even a numbered one.
HISTORY_THEN_PROMPT = f"""❯ 1. check the deploy
● Checked.
{RULE}
❯\u00a0
{RULE}
"""

DIALOG = f"""● Bash(rm -rf build)
{RULE}
 Bash command

   rm -rf build
   Delete the build output

 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and don't ask again for rm commands in /home/miika/projects/x
   3. No, and tell Claude what to do differently (esc)
"""

STARTING = """
 ▐▛███▜▌   Claude Code v2.1.353
▝▜█████▛▘  Opus 5.5 · Claude Max
"""


def line(**entry) -> str:
    return json.dumps(entry) + "\n"


def user(text):
    return line(type="user", message={"role": "user", "content": text})


def tool_result():
    return line(type="user", message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]})


def assistant(text=None, tool=False, stop="end_turn", error=False):
    content = []
    if text:
        content.append({"type": "text", "text": text})
    if tool:
        content.append({"type": "tool_use", "id": "t1", "name": "Bash", "input": {}})
    entry = dict(type="assistant", message={"role": "assistant", "content": content,
                                            "stop_reason": "tool_use" if tool else stop})
    if error:
        entry["isApiErrorMessage"] = True
    return line(**entry)


def turn_end():
    return line(type="system", subtype="turn_duration", durationMs=1234, isMeta=False)


def enqueue(text):
    return line(type="queue-operation", operation="enqueue", content=text)


def queued(text):
    return line(type="attachment", attachment={"type": "queued_command", "prompt": text})
