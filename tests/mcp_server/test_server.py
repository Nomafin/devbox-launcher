import asyncio
import json
import logging

import pytest

pytest.importorskip("fastmcp")

from fastmcp import Client  # noqa: E402
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier  # noqa: E402
from starlette.middleware import Middleware  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from launcher.mcp_server import server  # noqa: E402
from launcher.mcp_server.voice import VoiceError  # noqa: E402

from . import samples  # noqa: E402

ME, OTHER = "1234567", "7654321"


class FakeVoice:
    def __init__(self):
        self.calls = []

    def list_agents(self, project=None):
        self.calls.append(("list_agents", project))
        return [{"agent": "analyst/main", "state": "running"}]

    def ask(self, agent, message, wait):
        self.calls.append(("ask", agent, message, wait))
        if agent == "threat":
            raise VoiceError("ambiguous", ["analyst/threat", "notes/threat"])
        return {"status": "done", "agent": agent, "reply": "ok"}

    def get_reply(self, agent, wait):
        self.calls.append(("get_reply", agent, wait))
        return {"status": "working", "agent": agent, "reply": ""}

    def status(self, agent):
        self.calls.append(("status", agent))
        return {"agent": agent, "state": "parked"}


def call(mcp, tool, **args):
    async def go():
        async with Client(mcp) as c:
            result = await c.call_tool(tool, args)
            return result.structured_content
    return asyncio.run(go())


# --- tools -------------------------------------------------------------------------

def test_the_four_tools_and_nothing_else():
    mcp = server.build(FakeVoice(), [ME], identify=lambda: (ME, "me"))

    async def go():
        async with Client(mcp) as c:
            return sorted(t.name for t in await c.list_tools())
    assert asyncio.run(go()) == ["agent_status", "ask_agent", "get_reply", "list_agents"]


def test_tools_reach_the_agents_and_cap_the_wait():
    v = FakeVoice()
    mcp = server.build(v, [ME], identify=lambda: (ME, "me"))
    assert call(mcp, "ask_agent", agent="analyst", message="hi", wait_seconds=500)["status"] == "done"
    assert call(mcp, "get_reply", agent="analyst", wait_seconds=-3)["status"] == "working"
    assert call(mcp, "list_agents")["agents"][0]["agent"] == "analyst/main"
    assert call(mcp, "agent_status", agent="analyst")["state"] == "parked"
    assert v.calls == [("ask", "analyst", "hi", 90), ("get_reply", "analyst", 0),
                       ("list_agents", None), ("status", "analyst")]


def test_unclear_names_come_back_as_candidates():
    mcp = server.build(FakeVoice(), [ME], identify=lambda: (ME, "me"))
    out = call(mcp, "ask_agent", agent="threat", message="hi")
    assert out == {"status": "error", "error": "ambiguous",
                   "candidates": ["analyst/threat", "notes/threat"]}


def test_a_tool_refuses_anyone_not_allowed_even_past_the_middleware():
    v = FakeVoice()
    for who in [(OTHER, "someone"), (None, None)]:
        mcp = server.build(v, [ME], identify=lambda who=who: who)
        out = call(mcp, "ask_agent", agent="analyst", message="hi")
        assert out["status"] == "error" and "may not use" in out["error"]
    assert v.calls == []


def test_every_call_is_logged_with_user_agent_and_message_start(caplog):
    mcp = server.build(FakeVoice(), [ME], identify=lambda: (ME, "miika"))
    with caplog.at_level(logging.INFO, logger="devbox-mcp"):
        call(mcp, "ask_agent", agent="analyst", message="x" * 500)
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("ask_agent user="))
    assert f"user=miika({ME})" in line and "agent=analyst" in line
    assert "x" * 200 in line and "x" * 201 not in line


# --- HTTP: tokens and the allowlist -------------------------------------------------

TOKENS = {"mine": {"client_id": "c", "sub": ME, "login": "miika", "scopes": []},
          "theirs": {"client_id": "c", "sub": OTHER, "login": "mallory", "scopes": []}}
HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "t", "version": "1"}}}


def _http(voice=None):
    mcp = server.build(voice or FakeVoice(), [ME], auth=StaticTokenVerifier(TOKENS))
    return mcp.http_app(path=server.PATH,
                        middleware=[Middleware(server.Allowlist, allowed_ids=[ME])])


def _rpc(response):
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        data = [l[5:].strip() for l in response.text.splitlines() if l.startswith("data:")]
        return json.loads(data[-1])
    return response.json()


def test_no_token_is_401_with_the_oauth_challenge():
    with TestClient(_http()) as c:
        r = c.post("/mcp", json=INIT, headers=HEADERS)
    assert r.status_code == 401
    assert "Bearer" in r.headers["www-authenticate"]


def test_a_valid_token_of_another_github_account_is_403():
    v = FakeVoice()
    with TestClient(_http(v)) as c:
        r = c.post("/mcp", json=INIT, headers={**HEADERS, "authorization": "Bearer theirs"})
    assert r.status_code == 403
    assert r.json()["error"] == "forbidden"


def test_the_allowed_account_gets_through_and_its_id_reaches_the_tools():
    v = FakeVoice()
    auth = {**HEADERS, "authorization": "Bearer mine"}
    with TestClient(_http(v)) as c:
        r = c.post("/mcp", json=INIT, headers=auth)
        assert r.status_code == 200, r.text
        session = {"mcp-session-id": r.headers["mcp-session-id"]}
        c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
               headers={**auth, **session})
        r = c.post("/mcp", headers={**auth, **session}, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "agent_status", "arguments": {"agent": "analyst"}}})
    assert r.status_code == 200
    assert _rpc(r)["result"]["structuredContent"]["state"] == "parked"
    assert v.calls == [("status", "analyst")]


# --- settings and the real GitHub provider ----------------------------------------

ENV = {"DEVBOX_MCP_GITHUB_CLIENT_ID": "Ov23liTEST", "DEVBOX_MCP_GITHUB_CLIENT_SECRET": "s3cret",
       "DEVBOX_MCP_ALLOWED_GITHUB_IDS": f"{ME}, 42",
       "DEVBOX_MCP_BASE_URL": "https://box.example.ts.net:8443/"}


def test_settings_come_from_the_environment():
    s = server.Settings.from_env(ENV)
    assert s.allowed_ids == {ME, "42"} and s.base_url == "https://box.example.ts.net:8443"
    assert s.port == 8770 and s.redirect_uris == server.REDIRECTS


@pytest.mark.parametrize("change, why", [
    ({"DEVBOX_MCP_GITHUB_CLIENT_SECRET": ""}, "missing DEVBOX_MCP_GITHUB_CLIENT_SECRET"),
    ({"DEVBOX_MCP_ALLOWED_GITHUB_IDS": "miika"}, "numeric"),
    ({"DEVBOX_MCP_ALLOWED_GITHUB_IDS": " , "}, "numeric"),
    ({"DEVBOX_MCP_BASE_URL": "http://box:8443"}, "https"),
])
def test_there_is_no_way_to_start_without_auth(change, why):
    with pytest.raises(SystemExit, match=why):
        server.Settings.from_env({**ENV, **change})


def test_it_only_ever_listens_on_loopback():
    assert server.HOST == "127.0.0.1"


@pytest.fixture
def github_app(tmp_path, monkeypatch):
    import fastmcp
    monkeypatch.setattr(fastmcp.settings, "home", fastmcp.settings.home)  # restored after
    settings = server.Settings.from_env({**ENV, "DEVBOX_MCP_STATE_DIR": str(tmp_path / "s")})
    yield server.app(settings, voice=FakeVoice())
    assert (tmp_path / "s" / "fastmcp" / "oauth-proxy").is_dir()


def test_the_github_app_advertises_oauth_for_claude_ai(github_app):
    with TestClient(github_app) as c:
        r = c.post("/mcp", json=INIT, headers=HEADERS)
        assert r.status_code == 401
        meta = c.get("/.well-known/oauth-authorization-server").json()
        assert meta["issuer"].startswith("https://box.example.ts.net:8443")
        assert meta["registration_endpoint"].endswith("/register")
        ok = c.post("/register", json={"redirect_uris": [server.REDIRECTS[0]],
                                       "client_name": "claude.ai",
                                       "token_endpoint_auth_method": "none"})
        evil = c.post("/register", json={"redirect_uris": ["https://evil.example/cb"],
                                         "client_name": "x", "token_endpoint_auth_method": "none"})
    assert ok.status_code in (200, 201), ok.text
    assert evil.status_code >= 400
