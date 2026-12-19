"""What the MCP tools do, without MCP: list, ask, get a reply, look at status.

Everything goes through the launcher's own agent code (registry, service,
runtime), as a person would through the web UI: the user is the one talking.
The server never answers a dialog or presses anything but the message's
characters and Enter; the agents' own permission checks stay as they are.

Methods block (tmux calls, polling a transcript); the server runs them in a
worker thread.
"""

import json
import os
import re
import secrets
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ..agents import briefs, places, registry, runtime, service
from ..agents.model import ARCHIVED, MAIN, SCRATCH, AgentError
from . import names, screen, transcript

MAX_MESSAGE = 4000
MAX_WAIT = 90
POLL = 1.0
# After Enter, how long to look for the message in the transcript before
# pressing Enter once more (Claude Code can take a fast burst of keys as a
# paste, and swallow the Enter that ends it as a newline).
CONFIRM_AFTER = 3.0
CONFIRM_FOR = 8.0
# Between typing the message and pressing Enter, for the same reason.
TYPE_PAUSE = 0.5
SECTION_CHARS = 800
# A message not in the transcript by then is taken as lost, so it does not
# block the next one for good.
LOST_AFTER = 120

DONE, WORKING, NEEDS_APPROVAL, ERROR = "done", "working", "needs_approval", "error"

PREFIX = ("[Voice message {id} from the user via claude.ai. Your reply will be read aloud "
          "in a car: lead with the answer in a few short sentences, no tables, lists or code.] ")


class VoiceError(Exception):
    """Told to the chat as is: it is the answer to the tool call."""

    def __init__(self, message: str, candidates: list[str] | None = None):
        super().__init__(message)
        self.candidates = candidates or []


@dataclass
class Sent:
    key: str
    marker: str
    sent_at: float
    preview: str
    offsets: dict[str, int] = field(default_factory=dict)


def clean(message: str) -> str:
    """One line of printable text: newlines would press Enter early, control
    characters could be read by the terminal as keys."""
    text = "".join(" " if unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" else c
                   for c in (message or ""))
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        raise VoiceError("The message is empty.")
    if len(text) > MAX_MESSAGE:
        raise VoiceError(f"The message is over {MAX_MESSAGE} characters; say it shorter.")
    return text


def first_sentence(text: str | None, limit: int = 160) -> str:
    text = re.sub(r"[*`_]+", "", text or "").strip()
    found = re.match(r"(.+?[.!?])(\s|$)", text)
    out = found.group(1) if found else text
    return out if len(out) <= limit else out[:limit].rstrip() + "…"


def ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return "just now" if seconds < 60 else "a minute ago"
    if seconds < 3600:
        return f"{seconds // 60} minutes ago"
    if seconds < 2 * 3600:
        return "an hour ago"
    if seconds < 86400:
        return f"{seconds // 3600} hours ago"
    days = seconds // 86400
    return "yesterday" if days == 1 else f"{days} days ago"


def unwrap(text: str) -> str:
    """Join hard-wrapped lines into paragraphs; list items stay on their own."""
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            if out and out[-1] != "":
                out.append("")
        elif out and out[-1] and not re.match(r"([-*+]|\d+[.)])\s", line):
            out[-1] += " " + line
        else:
            out.append(line)
    return "\n".join(out).strip()


def section(text: str, name: str) -> str | None:
    """A brief's `## <name>` section, whole, unwrapped."""
    found = re.search(rf"^## {re.escape(name)}\s*\n(.*?)(?=^## |\Z)", text or "", re.M | re.S)
    if not found or not found.group(1).strip():
        return None
    body = unwrap(found.group(1))
    return body if len(body) <= SECTION_CHARS else body[:SECTION_CHARS].rstrip() + " …"


class Voice:
    def __init__(self, ctx: service.Ctx, state_dir: Path, *, clock=time.time,
                 sleep=time.sleep, new_marker=None):
        self.ctx = ctx
        self.state_path = Path(state_dir) / "sent.json"
        self.clock = clock
        self.sleep = sleep
        self.new_marker = new_marker or (lambda: "v" + secrets.token_hex(3))
        self._lock = threading.Lock()           # the state file and the locks below
        self._delivering: set[str] = set()

    # --- state ---------------------------------------------------------------

    def _load(self) -> dict[str, Sent]:
        try:
            data = json.loads(self.state_path.read_text())
            return {k: Sent(**v) for k, v in data.items()}
        except (OSError, ValueError, TypeError):
            return {}

    def _save(self, sent: Sent) -> None:
        with self._lock:
            data = self._load()
            data[sent.key] = sent
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({k: asdict(v) for k, v in data.items()}, indent=1))
            os.replace(tmp, self.state_path)

    # --- addressing ------------------------------------------------------------

    def _addressable(self) -> dict[str, tuple]:
        """key -> (place, name) for every agent the chat may talk to:
        registered agents that are not archived or scratch, and every
        project's main, registered or not."""
        agents = registry.load(self.ctx.root)
        out = {}
        for place in places.discovered(self.ctx.base_dir):
            out[f"{place.slug}/{MAIN}"] = (place, MAIN)
        for a in agents.values():
            if a.state == ARCHIVED or a.kind == SCRATCH:
                continue
            place = places.Place(a.project, Path(a.cwd).name, Path(a.cwd))
            out[a.key] = (place, a.name)
        return out

    def resolve(self, query: str):
        known = self._addressable()
        found = names.resolve(query, list(known))
        if found.key is None:
            if found.candidates:
                raise VoiceError(f"{query!r} could mean more than one agent, or none exactly. "
                                 "Ask the user which one.", found.candidates)
            raise VoiceError(f"There is no agent called {query!r}. Use list_agents to see them.")
        place, name = known[found.key]
        return service.lookup(self.ctx, place, name), place

    # --- looking ---------------------------------------------------------------

    def _live(self, agent):
        return runtime.sessions(self.ctx.home, self.ctx.run).get(agent.display)

    def _screen(self, agent) -> str:
        return runtime.screen(self.ctx.home, agent.display, self.ctx.run)

    @staticmethod
    def _state(view) -> str:
        if view.broken:
            return "broken"
        if view.running:
            return "running"
        if view.dead:
            return "crashed"
        if view.agent.last_error:
            return "failed"
        return "stopped" if view.agent.state == "active" else view.agent.state

    def list_agents(self, project: str | None = None) -> list[dict]:
        if project:
            slugs = {k.partition("/")[0] for k in self._addressable()}
            match = [s for s in slugs if names.squash(s) == names.squash(project)]
            if not match:
                raise VoiceError(f"There is no project called {project!r}.")
            project = match[0]
        now = self.ctx.now()
        views = [v for v in service.views(self.ctx, project=project)
                 if v.agent.kind != SCRATCH]
        views.sort(key=lambda v: (not v.running, -v.last_active))
        return [{"agent": v.agent.display, "state": self._state(v),
                 "last_active": ago(now - v.last_active),
                 "mission": first_sentence(self._mission(v.agent))} for v in views]

    def _mission(self, agent) -> str | None:
        p = briefs.path(self.ctx.root, agent)
        try:
            return section(p.read_text(), "Mission")
        except OSError:
            return None

    def status(self, query: str) -> dict:
        agent, place = self.resolve(query)
        view = next((v for v in service.views(self.ctx, project=agent.project, places=(place,))
                     if v.agent.key == agent.key), None)
        p = briefs.path(self.ctx.root, agent)
        text = p.read_text() if p.exists() else ""
        out = {"agent": agent.display,
               "state": self._state(view) if view else agent.state,
               "last_active": ago(self.ctx.now() - view.last_active) if view else None,
               "mission": section(text, "Mission"),
               "next_steps": section(text, "Next steps"),
               "needs_approval": False}
        if view and view.running:
            shown = self._screen(agent)
            out["busy"] = screen.busy(shown)
            if screen.classify(shown) == screen.DIALOG:
                out["needs_approval"] = True
                out["dialog"] = screen.dialog_text(shown)
        sent = self._load().get(agent.key)
        if sent is not None:
            r = self._check(agent, sent)
            out["last_voice_message"] = {"status": r["status"], "since": r["since"],
                                         "message": sent.preview}
        return out

    # --- asking ----------------------------------------------------------------

    def _result(self, agent, sent: Sent, status: str, reply: str = "", **extra) -> dict:
        out = {"status": status, "agent": agent.display, "reply": reply,
               "since": datetime.fromtimestamp(sent.sent_at, timezone.utc).isoformat(timespec="seconds"),
               "elapsed_seconds": int(self.clock() - sent.sent_at)}
        out.update({k: v for k, v in extra.items() if v})
        return out

    def _check(self, agent, sent: Sent) -> dict:
        """Where the message is now, without waiting."""
        files = transcript.candidates(self.ctx.home, agent.workdir, agent.session_id)
        r = transcript.read(sent.offsets, files, sent.marker)
        if r.done:
            if r.error:
                return self._result(agent, sent, ERROR, r.text, error=r.error)
            return self._result(agent, sent, DONE, r.text or "(The agent finished without saying anything.)")
        live = self._live(agent)
        if live is None or live.dead:
            why = "crashed" if live is not None else "stopped"
            return self._result(agent, sent, ERROR, r.text,
                                error=f"The agent {why} before it finished answering.")
        shown = self._screen(agent)
        if screen.classify(shown) == screen.DIALOG:
            return self._result(agent, sent, NEEDS_APPROVAL, r.text,
                                dialog=screen.dialog_text(shown),
                                note="The agent is waiting for someone to answer this dialog "
                                     "in its session; this server cannot answer it.")
        note = None
        if not r.delivered:
            if self.clock() - sent.sent_at > LOST_AFTER:
                return self._result(agent, sent, ERROR, error="The message never reached the "
                                    "agent's conversation; it may still be in its input box.")
            note = "The message has not shown up in the agent's conversation yet."
        elif not r.started:
            note = "The agent is finishing something else first; the message is queued."
        return self._result(agent, sent, WORKING, r.text, note=note)

    def _wait(self, agent, sent: Sent, seconds: float) -> dict:
        deadline = self.clock() + max(0.0, min(float(seconds), MAX_WAIT))
        while True:
            result = self._check(agent, sent)
            if result["status"] != WORKING or self.clock() >= deadline:
                return result
            self.sleep(POLL)

    def _type(self, agent, text: str) -> None:
        target = f"={agent.display}:"
        for keys in (["-l", text], ["Enter"]):
            result = self.ctx.run(runtime.tmux(self.ctx.home, "send-keys", "-t", target, *keys))
            if result.returncode != 0:
                raise VoiceError("Could not type into the agent's session: "
                                 + ((result.stderr or "").strip() or "tmux failed"))
            if keys[0] == "-l":
                self.sleep(TYPE_PAUSE)

    def _confirm(self, agent, sent: Sent) -> None:
        """Wait for the message to show up in the transcript; if it is still
        sitting in the input box, press Enter once more."""
        start = self.clock()
        pressed_again = False
        while self.clock() - start < CONFIRM_FOR:
            files = transcript.candidates(self.ctx.home, agent.workdir, agent.session_id)
            if transcript.read(sent.offsets, files, sent.marker).delivered:
                return
            if not pressed_again and self.clock() - start >= CONFIRM_AFTER:
                shown = self._screen(agent)
                if sent.marker in shown and screen.classify(shown) == screen.PROMPT:
                    self.ctx.run(runtime.tmux(self.ctx.home, "send-keys", "-t",
                                              f"={agent.display}:", "Enter"))
                    pressed_again = True
            self.sleep(POLL / 2)

    def _deliver(self, agent, place, text: str) -> Sent:
        marker = self.new_marker()
        body = PREFIX.format(id=marker) + text
        files = transcript.candidates(self.ctx.home, agent.workdir, agent.session_id)
        sent = Sent(key=agent.key, marker=marker, sent_at=self.clock(),
                    preview=text[:200], offsets=transcript.sizes(files))
        live = self._live(agent)
        if live is not None and not live.dead:
            shown = self._screen(agent)
            kind = screen.classify(shown)
            if kind == screen.DIALOG:
                raise _NeedsApproval(screen.dialog_text(shown))
            if kind != screen.PROMPT:
                raise VoiceError("The agent's session is not showing a prompt to type into "
                                 "(it may still be starting). Try again in a moment.")
            self._save(sent)
            self._type(agent, body)
            self._confirm(agent, sent)
            return sent
        # Parked, stopped or crashed: resume it with the message as its
        # first input. The launcher's own start, so its limits apply.
        try:
            started = service.start(self.ctx, place, agent.name, prompt=body)
        except AgentError as exc:
            raise VoiceError(f"Could not start {agent.display}: {exc}") from exc
        self._save(sent)
        if started.session_id != agent.session_id:
            agent.session_id = started.session_id
        return sent

    def ask(self, query: str, message: str, wait_seconds: float = 60) -> dict:
        text = clean(message)
        agent, place = self.resolve(query)
        with self._lock:
            if agent.key in self._delivering:
                return {"status": WORKING, "agent": agent.display, "reply": "",
                        "note": "Another message to this agent is being delivered right now; "
                                "this one was not sent."}
            self._delivering.add(agent.key)
        try:
            previous = self._load().get(agent.key)
            if previous is not None:
                r = self._check(agent, previous)
                if r["status"] in (WORKING, NEEDS_APPROVAL):
                    r["note"] = ("The agent is still on the previous voice message, so this one "
                                 "was not sent. Use get_reply to follow it. " + r.get("note", "")).strip()
                    return r
            try:
                sent = self._deliver(agent, place, text)
            except _NeedsApproval as exc:
                return {"status": NEEDS_APPROVAL, "agent": agent.display, "reply": "",
                        "dialog": exc.dialog,
                        "note": "Not sent: the agent is waiting for someone to answer this "
                                "dialog in its session, and this server cannot answer it."}
        finally:
            with self._lock:
                self._delivering.discard(agent.key)
        return self._wait(agent, sent, wait_seconds)

    def get_reply(self, query: str, wait_seconds: float = 30) -> dict:
        agent, _ = self.resolve(query)
        sent = self._load().get(agent.key)
        if sent is None:
            raise VoiceError(f"No voice message has been sent to {agent.display} yet.")
        return self._wait(agent, sent, wait_seconds)


class _NeedsApproval(Exception):
    def __init__(self, dialog: str):
        super().__init__(dialog)
        self.dialog = dialog
