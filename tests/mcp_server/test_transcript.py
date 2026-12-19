from launcher.mcp_server import transcript

from . import samples

M = "v00abcd"


def _read(path, offset=0):
    return transcript.read({str(path): offset}, [path], M)


def write(tmp_path, *lines):
    p = tmp_path / "s.jsonl"
    p.write_text("".join(lines))
    return p


def test_the_answer_is_the_text_after_the_last_tool_call(tmp_path):
    p = write(tmp_path, samples.user(f"[Voice message {M}] how is the deploy?"),
              samples.assistant("Let me check.", tool=True), samples.tool_result(),
              samples.assistant("It is green."), samples.turn_end())
    r = _read(p)
    assert (r.delivered, r.started, r.done, r.text) == (True, True, True, "It is green.")


def test_no_turn_end_yet_is_not_done(tmp_path):
    p = write(tmp_path, samples.user(f"{M} hi"), samples.assistant("Looking…", tool=True))
    r = _read(p)
    assert r.started and not r.done and r.text == "Looking…"


def test_a_queued_message_is_not_answered_by_the_turn_before_it(tmp_path):
    # Typed while busy: the running turn ends first, then ours starts.
    p = write(tmp_path, samples.user("earlier task"), samples.enqueue(f"{M} and now?"),
              samples.assistant("Earlier task done."), samples.turn_end())
    r = _read(p)
    assert r.delivered and not r.started and not r.done
    with p.open("a") as f:
        f.write(samples.user(f"{M} and now?") + samples.assistant("Now this.") + samples.turn_end())
    r = _read(p)
    assert r.done and r.text == "Now this."


def test_a_message_fed_into_the_running_turn_counts_from_there(tmp_path):
    p = write(tmp_path, samples.user("earlier"), samples.assistant("working", tool=True),
              samples.queued(f"{M} also this"), samples.tool_result(),
              samples.assistant("Both done."), samples.turn_end())
    r = _read(p)
    assert r.done and r.text == "Both done."


def test_only_what_came_after_the_send_is_read(tmp_path):
    # An older message with the same marker text is before the offset.
    old = samples.user(f"{M} old") + samples.assistant("old") + samples.turn_end()
    p = write(tmp_path, old)
    assert not _read(p, offset=len(old.encode())).delivered


def test_api_errors_and_interruptions_are_errors(tmp_path):
    p = write(tmp_path, samples.user(f"{M} hi"), samples.assistant("Overloaded", error=True),
              samples.turn_end())
    assert _read(p).error == "Overloaded"
    p = write(tmp_path, samples.user(f"{M} hi"),
              samples.user("[Request interrupted by user]"), samples.turn_end())
    assert _read(p).error == "the turn was interrupted"


def test_long_answers_are_cut_short(tmp_path):
    p = write(tmp_path, samples.user(M), samples.assistant("x" * 5000), samples.turn_end())
    assert len(_read(p).text) < transcript.MAX_REPLY + 100


def test_a_half_written_last_line_is_skipped(tmp_path):
    p = write(tmp_path, samples.user(M), samples.assistant("ok"), '{"type": "sys')
    r = _read(p)
    assert r.started and not r.done


def test_transcripts_are_found_by_workdir_and_by_session(tmp_path):
    d = transcript.directory(tmp_path, "/home/u/projects/x/.claude/worktrees/y")
    assert d.name == "-home-u-projects-x--claude-worktrees-y"
    d.mkdir(parents=True)
    (d / "a.jsonl").write_text("")
    other = tmp_path / ".claude" / "projects" / "-moved"
    other.mkdir()
    (other / "sid.jsonl").write_text("")
    found = transcript.candidates(tmp_path, "/home/u/projects/x/.claude/worktrees/y", "sid")
    assert {f.name for f in found} == {"a.jsonl", "sid.jsonl"}
