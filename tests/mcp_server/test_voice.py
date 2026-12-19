import shlex

import pytest

from launcher.agents import registry
from launcher.agents.model import ARCHIVED, PARKED, SCRATCH
from launcher.mcp_server import voice
from launcher.mcp_server.voice import VoiceError

from . import samples


def answers(world, log, *replies, delay=0.0):
    """Claude Code in the pane: whatever is typed and entered lands in the
    transcript as a user message, followed by these replies and a turn end."""
    def on_enter(name, text):
        with log.open("a") as f:
            f.write(samples.user(text))
            for r in replies:
                f.write(samples.assistant(r))
            f.write(samples.turn_end())
    world.tmux.on_enter = on_enter


def sent_keys(world):
    return [k for k in world.tmux.keys]


# --- running agents -----------------------------------------------------------

def test_a_running_agent_gets_the_message_typed_and_answers(world):
    a = world.add("analyst/threat", running=True)
    answers(world, a.log, "The threat share is live on Team Stats.")
    r = world.voice.ask("analyst threat", "is the threat share live?", wait_seconds=30)
    assert r["status"] == "done"
    assert r["reply"] == "The threat share is live on Team Stats."
    assert r["agent"] == "analyst/threat"
    typed, enter = world.tmux.keys
    assert typed[:3] == ["send-keys", "-t", "=analyst/threat:"]
    assert typed[3] == "-l"
    assert typed[4].startswith("[Voice message v000001 from the user via claude.ai.")
    assert typed[4].endswith("] is the threat share live?")
    assert enter == ["send-keys", "-t", "=analyst/threat:", "Enter"]


def test_only_the_message_and_enter_are_ever_sent(world):
    a = world.add("analyst/threat", running=True)
    answers(world, a.log, "ok")
    world.voice.ask("analyst/threat", "line one\nline two\x1b[A\x03\ttab", wait_seconds=5)
    typed, enter = world.tmux.keys
    assert typed[4].endswith("] line one line two [A tab")
    assert enter[-1] == "Enter"


def test_a_slow_answer_is_working_then_get_reply_has_it(world):
    a = world.add("analyst/threat", running=True, screen=samples.BUSY)
    world.tmux.on_enter = lambda name, text: a.log.open("a").write(samples.user(text))
    r = world.voice.ask("analyst/threat", "run the big job", wait_seconds=10)
    assert r["status"] == "working"
    assert r["elapsed_seconds"] >= 10
    with a.log.open("a") as f:
        f.write(samples.assistant("Started.", tool=True) + samples.tool_result()
                + samples.assistant("All 40 games reprocessed.") + samples.turn_end())
    r = world.voice.get_reply("analyst threat", wait_seconds=0)
    assert (r["status"], r["reply"]) == ("done", "All 40 games reprocessed.")


def test_a_second_message_while_the_first_runs_is_not_sent(world):
    a = world.add("analyst/threat", running=True)
    world.tmux.on_enter = lambda name, text: a.log.open("a").write(samples.user(text))
    world.voice.ask("analyst/threat", "first", wait_seconds=0)
    keys = len(world.tmux.keys)
    r = world.voice.ask("analyst/threat", "second", wait_seconds=0)
    assert r["status"] == "working"
    assert "was not sent" in r["note"]
    assert len(world.tmux.keys) == keys


def test_after_the_answer_the_next_message_goes_through(world):
    a = world.add("analyst/threat", running=True)
    answers(world, a.log, "one")
    assert world.voice.ask("analyst/threat", "first", wait_seconds=5)["reply"] == "one"
    answers(world, a.log, "two")
    assert world.voice.ask("analyst/threat", "second", wait_seconds=5)["reply"] == "two"


def test_a_dialog_on_screen_is_reported_and_nothing_typed(world):
    world.add("analyst/threat", running=True, screen=samples.DIALOG)
    r = world.voice.ask("analyst/threat", "hello", wait_seconds=5)
    assert r["status"] == "needs_approval"
    assert "Do you want to proceed?" in r["dialog"]
    assert world.tmux.keys == []


def test_a_dialog_that_comes_up_while_working_is_needs_approval(world):
    a = world.add("analyst/threat", running=True)

    def on_enter(name, text):
        a.log.open("a").write(samples.user(text) + samples.assistant("Deleting.", tool=True))
        world.tmux.sessions[name]["pane"] = samples.DIALOG
    world.tmux.on_enter = on_enter
    r = world.voice.ask("analyst/threat", "clean the build", wait_seconds=30)
    assert r["status"] == "needs_approval"
    assert "rm -rf build" in r["dialog"]
    assert r["elapsed_seconds"] < 5          # did not wait it out


def test_a_screen_that_is_no_prompt_is_refused(world):
    world.add("analyst/threat", running=True, screen=samples.STARTING)
    r = pytest.raises(VoiceError, world.voice.ask, "analyst/threat", "hi")
    assert "not showing a prompt" in str(r.value)
    assert world.tmux.keys == []


def test_enter_is_pressed_again_if_the_message_stays_in_the_box(world):
    a = world.add("analyst/threat", running=True)
    calls = []

    def on_enter(name, text):
        calls.append(text)
        if len(calls) == 1:     # swallowed as part of a paste
            world.tmux.sessions[name]["pane"] = samples.PROMPT.replace("❯\u00a0", "❯ " + text)
        else:
            a.log.open("a").write(samples.user(world.tmux.sessions[name]["pane"])
                                  + samples.assistant("got it") + samples.turn_end())
    world.tmux.on_enter = on_enter
    r = world.voice.ask("analyst/threat", "hi", wait_seconds=5)
    assert r["status"] == "done"
    assert [k[-1] for k in world.tmux.keys].count("Enter") == 2


def test_an_agent_that_dies_before_answering_is_an_error(world):
    a = world.add("analyst/threat", running=True)

    def on_enter(name, text):
        a.log.open("a").write(samples.user(text))
        world.tmux.sessions[name]["dead"] = True
    world.tmux.on_enter = on_enter
    r = world.voice.ask("analyst/threat", "hi", wait_seconds=5)
    assert r["status"] == "error"
    assert "crashed" in r["error"]


# --- not running ------------------------------------------------------------

def test_a_parked_agent_is_resumed_with_the_message_as_its_prompt(world):
    a = world.add("analyst/threat", state=PARKED)

    def on_start(session):
        prompt = shlex.split(session["command"])[-1]
        a.log.open("a").write(samples.user(prompt) + samples.assistant("Back, and done.")
                              + samples.turn_end())
    world.tmux.on_start = on_start
    r = world.voice.ask("analyst/threat", "pick up where you left off", wait_seconds=10)
    assert r["status"] == "done" and r["reply"] == "Back, and done."
    argv = shlex.split(world.tmux.sessions["analyst/threat"]["command"])
    assert "--resume" in argv and "sess-1" in argv and "--session-id" not in argv
    assert argv[-1].endswith("] pick up where you left off")
    assert registry.load(world.ctx.root)["analyst/threat"].state == "active"


def test_a_crashed_agent_is_resumed_too(world):
    a = world.add("analyst/threat", running=True)
    world.tmux.sessions["analyst/threat"]["dead"] = True
    world.tmux.on_start = lambda s: a.log.open("a").write(
        samples.user(shlex.split(s["command"])[-1]) + samples.assistant("ok") + samples.turn_end())
    assert world.voice.ask("analyst/threat", "hi", wait_seconds=5)["status"] == "done"


def test_a_failed_start_says_why(world):
    world.add("analyst/threat", state=PARKED)
    world.tmux.die_with = "Error: No conversation found with session ID: sess-1"
    with pytest.raises(VoiceError, match="Could not start analyst/threat"):
        world.voice.ask("analyst/threat", "hi")


# --- names and limits ------------------------------------------------------------

def test_ambiguous_names_come_back_as_candidates(world):
    world.add("analyst/threat")
    world.add("notes/threat")
    with pytest.raises(VoiceError) as exc:
        world.voice.ask("threat", "hi")
    assert exc.value.candidates == ["analyst/threat", "notes/threat"]


def test_archived_and_scratch_agents_cannot_be_addressed(world):
    a = world.add("analyst/old")
    s = world.add("analyst/scratch-1219-1", running=True)
    with registry.transaction(world.ctx.root) as agents:
        agents[a.agent.key].state = ARCHIVED
        agents[s.agent.key].kind = SCRATCH
    for name in ("analyst/old", "analyst/scratch-1219-1"):
        with pytest.raises(VoiceError):
            world.voice.ask(name, "hi")
    assert world.tmux.keys == []


def test_a_project_main_that_was_never_registered_can_be_woken(world):
    def on_start(session):
        from launcher.mcp_server import transcript
        log = transcript.directory(world.home, session["cwd"]) / "new.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(samples.user(shlex.split(session["command"])[-1])
                       + samples.assistant("hello") + samples.turn_end())
    world.tmux.on_start = on_start
    r = world.voice.ask("notes", "hi", wait_seconds=5)
    assert (r["status"], r["reply"], r["agent"]) == ("done", "hello", "notes/main")


def test_messages_are_capped(world):
    world.add("analyst/threat", running=True)
    with pytest.raises(VoiceError, match="over 4000"):
        world.voice.ask("analyst/threat", "x" * 4001)
    with pytest.raises(VoiceError, match="empty"):
        world.voice.ask("analyst/threat", " \n\x00 ")


def test_waiting_is_capped(world):
    a = world.add("analyst/threat", running=True)
    world.tmux.on_enter = lambda name, text: a.log.open("a").write(samples.user(text))
    r = world.voice.ask("analyst/threat", "hi", wait_seconds=10_000)
    assert r["status"] == "working"
    assert r["elapsed_seconds"] <= voice.MAX_WAIT + 10


def test_get_reply_before_any_message(world):
    world.add("analyst/threat", running=True)
    with pytest.raises(VoiceError, match="No voice message"):
        world.voice.get_reply("analyst/threat")


def test_a_message_that_never_arrives_stops_blocking(world):
    world.add("analyst/threat", running=True)
    first = world.voice.ask("analyst/threat", "lost", wait_seconds=0)
    assert first["status"] == "working"
    world.clock["t"] += voice.LOST_AFTER + 1
    assert world.voice.get_reply("analyst/threat", wait_seconds=0)["status"] == "error"


# --- listing and status ----------------------------------------------------------

def test_list_agents_puts_running_first_and_reads_well(world):
    world.add("analyst/threat", running=True)
    world.add("analyst/question")
    b = world.ctx.root / "briefs" / "analyst" / "question.md"
    b.parent.mkdir(parents=True, exist_ok=True)
    b.write_text("# analyst/question\n\n## Mission\n\nOpen **questions**\nfrom Miika. "
                 "And the spikes.\n\n## State\n")
    out = world.voice.list_agents()
    assert [a["agent"] for a in out][:2] == ["analyst/threat", "analyst/question"]
    assert out[0]["state"] == "running"
    q = next(a for a in out if a["agent"] == "analyst/question")
    assert q["state"] == "parked" and q["mission"] == "Open questions from Miika."
    assert world.voice.list_agents("ANALYST") and all(
        a["agent"].startswith("analyst/") for a in world.voice.list_agents("analyst"))
    with pytest.raises(VoiceError):
        world.voice.list_agents("nope")


def test_status_reads_the_brief_and_the_screen_without_typing(world):
    world.add("analyst/threat", running=True, screen=samples.DIALOG)
    b = world.ctx.root / "briefs" / "analyst" / "threat.md"
    b.parent.mkdir(parents=True, exist_ok=True)
    b.write_text("# analyst/threat\n\n## Mission\n\nShip threat share.\n\n## State\n\nx\n\n"
                 "## Next steps\n\n1. Deploy\n   to prod.\n2. Tell Miika.\n\n## Gotchas\n")
    s = world.voice.status("analyst threat")
    assert s["state"] == "running" and s["mission"] == "Ship threat share."
    assert s["next_steps"] == "1. Deploy to prod.\n2. Tell Miika."
    assert s["needs_approval"] and "rm -rf build" in s["dialog"]
    assert world.tmux.keys == []


def test_ago_reads_aloud():
    assert voice.ago(30) == "just now"
    assert voice.ago(600) == "10 minutes ago"
    assert voice.ago(3 * 3600) == "3 hours ago"
    assert voice.ago(86400 + 5) == "yesterday"
