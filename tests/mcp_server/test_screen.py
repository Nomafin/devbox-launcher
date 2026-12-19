from launcher.mcp_server import screen

from . import samples


def test_an_empty_input_box_is_a_prompt():
    assert screen.classify(samples.PROMPT) == screen.PROMPT


def test_a_busy_agent_still_takes_input():
    assert screen.classify(samples.BUSY) == screen.PROMPT
    assert screen.busy(samples.BUSY)
    assert not screen.busy(samples.PROMPT)


def test_a_numbered_prompt_in_the_history_is_not_a_dialog():
    assert screen.classify(samples.HISTORY_THEN_PROMPT) == screen.PROMPT


def test_a_permission_dialog_is_not_a_prompt():
    assert screen.classify(samples.DIALOG) == screen.DIALOG


def test_the_dialog_text_reads_aloud_without_box_drawing():
    text = screen.dialog_text(samples.DIALOG)
    assert text.startswith("Bash command")
    assert "rm -rf build" in text and "Do you want to proceed?" in text
    assert "1. Yes" in text and "─" not in text and "❯" not in text


def test_a_starting_session_is_neither():
    assert screen.classify(samples.STARTING) == screen.OTHER
    assert screen.classify("") == screen.OTHER
