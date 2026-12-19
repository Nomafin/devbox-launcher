"""An agent's answer to one message, read from its Claude Code transcript.

The message carries a marker (its id), so it is found wherever it landed:
- a `user` entry: it started a turn of its own;
- a `queued_command` attachment: Claude Code fed it into a turn already
  running (typed while the agent was busy);
- a `queue-operation` enqueue: it is waiting for the current turn to end.
  Delivered, but not started, so the turn that ends next is not its answer.

The turn is over at the next `system` entry with subtype `turn_duration`,
which Claude Code writes when a turn ends (measured against 2.1.353). The
answer is the text after the turn's last tool call: what the agent says once
it is done, rather than its narration on the way.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path

MAX_REPLY = 3000
_INTERRUPTED = "[Request interrupted"


def directory(home, workdir: str) -> Path:
    """Claude Code keeps a directory's transcripts under its path with every
    character but letters and digits turned into `-`."""
    return Path(home) / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(workdir))


def candidates(home, workdir: str, session_id: str | None) -> list[Path]:
    dirs = {directory(home, workdir)}
    if session_id:
        dirs |= {p.parent for p in (Path(home) / ".claude" / "projects").glob(f"*/{session_id}.jsonl")}
    return sorted(f for d in dirs if d.is_dir() for f in d.glob("*.jsonl"))


def sizes(files: list[Path]) -> dict[str, int]:
    """Where each transcript ends now: what is before this is older than the message."""
    out = {}
    for f in files:
        try:
            out[str(f)] = f.stat().st_size
        except OSError:
            pass
    return out


@dataclass
class Reply:
    delivered: bool = False     # in the transcript at all
    started: bool = False       # in the conversation, not just queued
    done: bool = False
    text: str = ""
    error: str | None = None


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _is_tool_result(content) -> bool:
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


def _entries(path: Path, offset: int):
    try:
        with path.open("rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return
    for raw in data.splitlines():
        try:
            entry = json.loads(raw)
        except ValueError:
            continue        # a line still being written
        if isinstance(entry, dict):
            yield entry


def _anchor(entry: dict, marker: str) -> bool:
    kind = entry.get("type")
    if kind == "user":
        content = (entry.get("message") or {}).get("content")
        return not _is_tool_result(content) and marker in _text(content)
    if kind == "attachment":
        att = entry.get("attachment") or {}
        return att.get("type") == "queued_command" and marker in str(att.get("prompt", ""))
    return False


def read_one(path: Path, offset: int, marker: str) -> Reply:
    reply = Reply()
    segments: list[str] = []       # text since the last tool call
    everything: list[str] = []
    for entry in _entries(path, offset):
        kind = entry.get("type")
        if not reply.started:
            if kind == "queue-operation" and marker in str(entry.get("content", "")):
                reply.delivered = True
            elif _anchor(entry, marker):
                reply.delivered = reply.started = True
            continue
        message = entry.get("message") or {}
        if kind == "assistant":
            content = message.get("content")
            if entry.get("isApiErrorMessage"):
                reply.error = _text(content).strip() or "the API returned an error"
            blocks = content if isinstance(content, list) else [{"type": "text", "text": _text(content)}]
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    segments = []
                elif block.get("type") == "text" and block.get("text", "").strip():
                    segments.append(block["text"].strip())
                    everything.append(block["text"].strip())
        elif kind == "user" and _INTERRUPTED in _text(message.get("content")):
            reply.error = "the turn was interrupted"
        elif kind == "system" and entry.get("subtype") == "turn_duration":
            reply.done = True
            break
    text = "\n\n".join(segments or everything)
    if len(text) > MAX_REPLY:
        text = text[:MAX_REPLY].rstrip() + " … (cut short; the rest is in the agent's session)"
    reply.text = text
    return reply


def read(offsets: dict[str, int], files: list[Path], marker: str) -> Reply:
    """Look in every candidate transcript, from where each ended when the
    message was sent (a transcript that did not exist then: from its start)."""
    best = Reply()
    for f in files:
        r = read_one(f, offsets.get(str(f), 0), marker)
        if r.started:
            return r
        if r.delivered:
            best = r
    return best
