"""Agents' processes: interactive Claude sessions in tmux, socket `agents`.

One session per agent, named by its display name. remain-on-exit keeps a
session that died on start, so its error can be read; everything that starts
one clears such a corpse first.
"""

import json
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .model import Agent, AgentError

SOCKET = "agents"
# A first prompt travels on the tmux command line, whose message size is limited.
MAX_PROMPT = 8000
TIMEOUT = 10.0
Runner = Callable[[list[str]], subprocess.CompletedProcess]

# Measured against Claude Code 2.1.301.
CONNECTED_SAMPLE = "/remote-control is active · Continue here, on your phone, or at"
CONNECTED = re.compile(r"/remote-control is active")
# Folder trust prompt. ensure_trusted() should prevent it; if it shows anyway,
# its default is "No, exit", so it is answered rather than left to kill the
# session. "Up Enter" selects "Yes, I trust this folder".
TRUST_PROMPT = "Is this a project you created or one you trust"
# What Claude Code says when the claude.ai organization has turned Remote
# Control off (measured against 2.1.312). It shows only once /remote-control is
# typed; at start the session just never connects.
# Claude wraps the rest of the message onto the next line, so only the first
# sentence is taken, and the advice is ours.
BLOCKED = re.compile(r"Remote Control is disabled[^.\n]*\.?")
RESUME_MISSING = re.compile(r"No conversation found", re.IGNORECASE)
URL = re.compile(r"https://claude\.ai/code[/?]\S+")


def default_run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, stdout="", stderr="tmux timed out")


def conf(home) -> Path:
    return Path(home) / ".config" / "agents" / "tmux.conf"


def tmux(home, *args: str) -> list[str]:
    # -f only matters when this call starts the server; passing it every time
    # means whichever call comes first starts it configured.
    # -u: the box's shells run with LANG=C; names are ASCII now, but agents'
    # panes print UTF-8, which tmux would otherwise mangle.
    return ["tmux", "-u", "-L", SOCKET, "-f", str(conf(home)), *args]


@dataclass(frozen=True)
class Session:
    name: str
    created: int
    activity: int       # session_activity: the last client input
    attached: bool
    dead: bool
    output: int = 0     # window_activity: the last pane output, e.g. app-only use
    exit_status: int | None = None   # a dead pane's: 0 is /exit, else a crash


# stderr of tmux when the server is simply not running. Any other failure is
# not "nothing running": callers act on an empty answer, so it must not be one.
NO_SERVER = ("no server running", "error connecting to", "No such file or directory")


def _failed(result: subprocess.CompletedProcess) -> AgentError:
    detail = (result.stderr or "").strip() or f"rc {result.returncode}"
    return AgentError(AgentError.START_FAILED,
                      f"tmux on the agents socket did not answer: {detail}")


def sessions(home, run: Runner) -> dict[str, Session]:
    listed = run(tmux(home, "list-sessions", "-F",
                      "#{session_name}\t#{session_created}\t#{session_activity}\t#{session_attached}"
                      "\t#{window_activity}"))
    if listed.returncode != 0:
        if any(s in (listed.stderr or "") for s in NO_SERVER):
            return {}   # genuinely no server: nothing running
        raise _failed(listed)
    if not (listed.stdout or "").strip():
        # A server with no sessions: agents-tmux.service keeps one up
        # (exit-empty off), and `list-panes -a` fails on it with "no current
        # target" rather than listing nothing.
        return {}
    dead: dict[str, int | None] = {}
    panes = run(tmux(home, "list-panes", "-a", "-F",
                     "#{session_name}\t#{pane_dead}\t#{pane_dead_status}"))
    if panes.returncode != 0:
        raise _failed(panes)    # never report a dead session as alive
    for line in (panes.stdout or "").splitlines():
        name, _, rest = line.partition("\t")
        flag, _, status = rest.partition("\t")
        if flag.strip() == "1":
            status = status.strip()
            # No status (killed by a signal, say) is no clean exit either.
            dead[name] = int(status) if status.lstrip("-").isdigit() else None
    out = {}
    for line in (listed.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) != 5 or not parts[1].isdigit() or not parts[2].isdigit():
            continue
        name = parts[0]
        output = parts[4].strip()
        out[name] = Session(name, int(parts[1]), int(parts[2]),
                            parts[3].strip() not in ("", "0"), name in dead,
                            int(output) if output.isdigit() else 0, dead.get(name))
    return out


def start(home, name: str, workdir, command: str, env: dict, run: Runner) -> None:
    args = ["set-option", "-g", "remain-on-exit", "on", ";",
            "new-session", "-d", "-s", name, "-c", str(workdir)]
    for key, value in env.items():
        args += ["-e", f"{key}={value}"]
    args += ["bash", "-lc", command]
    result = run(tmux(home, *args))
    if result.returncode != 0:
        raise AgentError(AgentError.START_FAILED,
                         (result.stderr or "").strip() or "tmux could not create the session")


def kill(home, name: str, run: Runner) -> None:
    run(tmux(home, "kill-session", "-t", f"={name}"))


def pane(home, name: str, run: Runner) -> str:
    """The pane with all its scrollback. Only for what has to look back: why a
    session died on start (its pane is short then) and the output tail. A
    resumed conversation redraws its old history, so anything that decides on
    the agent's current state reads screen() instead."""
    # "=name:" is the exact session's current pane; a bare name would fall back
    # to prefix matching, so `notes/drafts` could read `notes/drafts2`.
    return run(tmux(home, "capture-pane", "-J", "-p", "-S", "-", "-t", f"={name}:")).stdout or ""


def screen(home, name: str, run: Runner) -> str:
    """What the pane shows right now, without scrollback."""
    return run(tmux(home, "capture-pane", "-J", "-p", "-t", f"={name}:")).stdout or ""


def tail(home, name: str, run: Runner, lines: int = 20) -> list[str]:
    return [l.rstrip() for l in pane(home, name, run).splitlines() if l.strip()][-lines:]


def connected(text: str) -> bool:
    return bool(CONNECTED.search(text or ""))


def blocked(text: str) -> str | None:
    found = BLOCKED.search(text or "")
    return f"{found.group(0).strip()} A Claude organization admin must allow it." if found else None


def url(text: str) -> str | None:
    found = URL.findall(text or "")
    return found[-1] if found else None


# What tmux writes into a remain-on-exit pane when its process ends. It says
# only that the pane died, never why, so it is not a reason.
DEAD_BANNER = re.compile(r"^Pane is dead\b")


def reason(text: str) -> str | None:
    lines = [l.strip() for l in (text or "").splitlines()
             if l.strip() and not DEAD_BANNER.match(l.strip())]
    if not lines:
        return None
    return next((l for l in lines if l.lower().startswith("error")), lines[-1])


def answer_trust_prompt(home, name: str, run: Runner) -> None:
    run(tmux(home, "send-keys", "-t", f"={name}:", "Up", "Enter"))


def claude_command(agent: Agent, *, fresh: bool, seed: Path | None, extra=(),
                   brief_dir: Path | None = None, settings: Path | None = None,
                   prompt: str | None = None) -> str:
    # --no-chrome: on a machine with the Claude in Chrome extension, Claude can
    # otherwise stop at a question before Remote Control connects, and nobody
    # at a phone can answer it.
    parts = ["claude", "--remote-control", agent.display, "-n", agent.display, "--no-chrome"]
    # The brief is outside the workdir, and the agent is told to keep it current.
    # Without this it stops at a permission question nobody may be there to
    # answer. Never last: --add-dir takes every word after it, a prompt included.
    if brief_dir is not None:
        parts += ["--add-dir", str(brief_dir)]
    # Hooks for this agent only (the /clear handoff), on top of the user's own.
    if settings is not None:
        parts += ["--settings", str(settings)]
    if fresh:
        parts += ["--session-id", agent.session_id]
        if seed is not None:
            parts += ["--append-system-prompt-file", str(seed)]
    else:
        parts += ["--resume", agent.session_id]
    if agent.mode:
        parts += ["--permission-mode", agent.mode]
    if fresh:
        parts += list(extra)
    # The first message, fresh or resumed. After "--", so no option before it
    # (--add-dir, --allowedTools in extra) can take it as a value.
    if prompt is not None:
        parts += ["--", prompt]
    return shlex.join(parts)


def _titled(path: Path, name: str, lines: int = 20) -> bool:
    """Whether a transcript is named after the agent. Claude writes the -n name
    (custom-title, agent-name) at the top of every conversation, /clear's too."""
    try:
        with path.open(errors="replace") as f:
            for _, line in zip(range(lines), f):
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and name in (entry.get("customTitle"),
                                                        entry.get("agentName")):
                    return True
    except OSError:
        pass
    return False


def current_session(home, session_id: str | None, name: str) -> str | None:
    """The conversation the agent is in now. /clear starts a new one in the
    same project directory without telling the launcher, so resuming the
    recorded id would go back to the conversation before it: follow the newest
    transcript named after the agent that is newer than the recorded one."""
    if not session_id:
        return session_id
    for recorded in (Path(home) / ".claude" / "projects").glob(f"*/{session_id}.jsonl"):
        try:
            since = recorded.stat().st_mtime
        except OSError:
            continue
        found = newest_titled(recorded.parent, name, after=since)
        if found is not None:
            return found[1]
    return session_id


def newest_titled(directory: Path, name: str, *, after: float = 0.0,
                  exclude: str | None = None) -> tuple[float, str] | None:
    """(mtime, session id) of the newest transcript named after the agent."""
    best = None
    for f in Path(directory).glob("*.jsonl"):
        if f.stem == exclude:
            continue
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        if mtime > after and (best is None or mtime > best[0]) and _titled(f, name):
            best = (mtime, f.stem)
    return best


def transcript_mtime(home, session_id: str | None) -> float:
    if not session_id:
        return 0.0
    best = 0.0
    for f in (Path(home) / ".claude" / "projects").glob(f"*/{session_id}.jsonl"):
        try:
            best = max(best, f.stat().st_mtime)
        except OSError:
            pass
    return best
