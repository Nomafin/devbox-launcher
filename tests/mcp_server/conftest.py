from types import SimpleNamespace

import pytest

from agents.conftest import FakeTmux, make_repo
from launcher.agents import registry, service
from launcher.agents.model import ACTIVE, PARKED, Agent
from launcher.mcp_server import transcript, voice

from . import samples


class Box(FakeTmux):
    """The agents' tmux, plus what Claude Code does when a message is typed
    into a pane: `on_enter(session, text)` gets what was typed since the last
    Enter."""

    def __init__(self, clock):
        super().__init__(clock)
        self.typed = {}
        self.on_enter = None

    def __call__(self, cmd, timeout=None):
        args = cmd[6:]
        if args and args[0] == "send-keys":
            name = self.resolve(args[args.index("-t") + 1])
            if "-l" in args:
                self.typed[name] = self.typed.get(name, "") + args[args.index("-l") + 1]
            elif args[-1] == "Enter" and self.on_enter:
                self.on_enter(name, self.typed.pop(name, ""))
        return super().__call__(cmd, timeout)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_NAME", raising=False)
    monkeypatch.delenv("LAUNCHER_NTFY_URL", raising=False)
    clock = {"t": 1_000_000.0}
    tmux = Box(clock)
    base = tmp_path / "projects"
    repo = make_repo(base / "notes")
    make_repo(base / "analyst")
    home = tmp_path / "home"
    ids = iter(f"00000000-0000-0000-0000-{i:012d}" for i in range(1, 1000))

    def sleep(seconds):
        clock["t"] += seconds

    ctx = service.Ctx(root=home / ".config" / "agents", base_dir=base, home=home,
                      run=tmux, now=lambda: clock["t"], sleep=sleep,
                      trust=lambda d: None, new_id=lambda: next(ids),
                      available_kb=lambda: 8 * 1024 * 1024, notify=lambda h, m: None)
    markers = iter(f"v{i:06x}" for i in range(1, 1000))
    v = voice.Voice(ctx, tmp_path / "state", clock=lambda: clock["t"], sleep=sleep,
                    new_marker=lambda: next(markers))

    def add(key, state=PARKED, running=False, session="sess-1", screen=samples.PROMPT):
        project, name = key.split("/")
        cwd = base / project
        workdir = cwd if name == "main" else cwd / ".claude" / "worktrees" / name
        workdir.mkdir(parents=True, exist_ok=True)
        agent = Agent(project=project, name=name, cwd=str(cwd), workdir=str(workdir),
                      branch=None if name == "main" else f"agent/{name}",
                      state=ACTIVE if running else state, session_id=session,
                      created=clock["t"] - 3600)
        with registry.transaction(ctx.root) as agents:
            agents[agent.key] = agent
        log = transcript.directory(home, str(workdir)) / f"{session}.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(samples.user("earlier") + samples.assistant("earlier answer")
                       + samples.turn_end())
        if running:
            tmux.sessions[agent.display] = dict(
                created=int(clock["t"]) - 600, activity=int(clock["t"]) - 600, attached=False,
                dead=False, cwd=str(workdir), env={}, command="claude", pane=screen)
        return SimpleNamespace(agent=agent, log=log)

    return SimpleNamespace(ctx=ctx, tmux=tmux, clock=clock, base=base, home=home,
                           voice=v, add=add, repo=repo)
