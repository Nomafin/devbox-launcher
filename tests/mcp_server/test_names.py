import pytest

from launcher.mcp_server.names import resolve

KEYS = ["analyst/main", "analyst/threat", "analyst/question", "devbox-launcher/main",
        "devbox-launcher/delegation", "liiga/main", "liiga/titu", "homelab/main",
        "ftyc-beacon/main", "ftyc-beacon/multi-beacon", "notes/threat"]


@pytest.mark.parametrize("spoken, key", [
    ("analyst/threat", "analyst/threat"),
    ("Analyst threat", "analyst/threat"),
    ("analyst slash question", "analyst/question"),
    ("ANALYST / QUESTION", "analyst/question"),
    ("analyst", "analyst/main"),
    ("Devbox launcher", "devbox-launcher/main"),
    ("dev box launcher delegation", "devbox-launcher/delegation"),
    ("ftyc beacon multi beacon", "ftyc-beacon/multi-beacon"),
    ("titu", "liiga/titu"),
    ("liiga/", "liiga/main"),
])
def test_voice_forms_resolve(spoken, key):
    assert resolve(spoken, KEYS).key == key


def test_a_name_two_projects_share_is_not_guessed():
    r = resolve("threat", KEYS)
    assert r.key is None
    assert r.candidates == ["analyst/threat", "notes/threat"]


def test_an_unknown_name_offers_lookalikes():
    r = resolve("analyst thread", KEYS)
    assert r.key is None
    assert "analyst/threat" in r.candidates


def test_nothing_like_it_offers_nothing():
    assert resolve("zebra", KEYS).candidates == []
    assert resolve("  ", KEYS).key is None
