"""The MCP server: four tools over Streamable HTTP, behind GitHub OAuth.

claude.ai reaches it from Anthropic's cloud through Tailscale Funnel, so it
is public: every request needs a token from the GitHub login (FastMCP's OAuth
proxy, with the dynamic client registration claude.ai uses), and only the
GitHub accounts listed by numeric id get past it; any other account gets 403.
There is no way to run it without auth.

Configuration (environment; the unit reads ~/.config/devbox-mcp/env):
  DEVBOX_MCP_GITHUB_CLIENT_ID, DEVBOX_MCP_GITHUB_CLIENT_SECRET  the OAuth app
  DEVBOX_MCP_ALLOWED_GITHUB_IDS  numeric GitHub user ids, comma-separated
  DEVBOX_MCP_BASE_URL            the public URL, e.g. https://box.tailnet.ts.net:8443
  DEVBOX_MCP_PORT                default 8770; it always listens on 127.0.0.1
  DEVBOX_MCP_JWT_KEY             optional; signs the tokens it issues
                                 (default: derived from the client secret)
  DEVBOX_MCP_REDIRECT_URIS       optional; OAuth client redirects allowed
                                 (default: claude.ai's and claude.com's)
  DEVBOX_MCP_STATE_DIR           default ~/.local/state/devbox-mcp
"""

import functools
import json
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import anyio
from fastmcp import FastMCP

from ..agents import service
from .voice import MAX_WAIT, Voice, VoiceError

log = logging.getLogger("devbox-mcp")

HOST = "127.0.0.1"
PORT = 8770
PATH = "/mcp"
REDIRECTS = ("https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback")
LOGGED_CHARS = 200

INSTRUCTIONS = """Talk to the user's named Claude Code agents on their dev box. The user is
usually driving and talking by voice, so keep what you say short and plain,
and read the agents' replies out in your own words, briefly.

Agents are called <project>/<name>; a bare project name means its main agent.
Use list_agents when unsure of a name. ask_agent sends the user's message and
waits for the answer; if it comes back "working", tell the user the agent is
on it and offer to check later with get_reply. If it says "needs_approval",
read out the dialog: someone has to answer it in the agent's own session (the
Claude app), this connector cannot."""


@dataclass
class Settings:
    client_id: str
    client_secret: str
    allowed_ids: frozenset[str]
    base_url: str
    port: int = PORT
    jwt_key: str | None = None
    redirect_uris: tuple[str, ...] = REDIRECTS
    state_dir: Path = Path.home() / ".local" / "state" / "devbox-mcp"

    @classmethod
    def from_env(cls, env=os.environ) -> "Settings":
        missing = [k for k in ("DEVBOX_MCP_GITHUB_CLIENT_ID", "DEVBOX_MCP_GITHUB_CLIENT_SECRET",
                               "DEVBOX_MCP_ALLOWED_GITHUB_IDS", "DEVBOX_MCP_BASE_URL")
                   if not (env.get(k) or "").strip()]
        if missing:
            raise SystemExit(f"devbox-mcp: missing {', '.join(missing)} "
                             "(set them in ~/.config/devbox-mcp/env)")
        ids = [i.strip() for i in env["DEVBOX_MCP_ALLOWED_GITHUB_IDS"].split(",") if i.strip()]
        if not ids or not all(i.isdigit() for i in ids):
            raise SystemExit("devbox-mcp: DEVBOX_MCP_ALLOWED_GITHUB_IDS must be numeric GitHub "
                             "user ids (not login names), comma-separated")
        base = env["DEVBOX_MCP_BASE_URL"].strip().rstrip("/")
        if not base.startswith("https://"):
            raise SystemExit("devbox-mcp: DEVBOX_MCP_BASE_URL must be the public https:// URL")
        redirects = tuple(u.strip() for u in (env.get("DEVBOX_MCP_REDIRECT_URIS") or "").split(",")
                          if u.strip()) or REDIRECTS
        state = env.get("DEVBOX_MCP_STATE_DIR")
        return cls(client_id=env["DEVBOX_MCP_GITHUB_CLIENT_ID"].strip(),
                   client_secret=env["DEVBOX_MCP_GITHUB_CLIENT_SECRET"].strip(),
                   allowed_ids=frozenset(ids), base_url=base,
                   port=int(env.get("DEVBOX_MCP_PORT") or PORT),
                   jwt_key=(env.get("DEVBOX_MCP_JWT_KEY") or "").strip() or None,
                   redirect_uris=redirects,
                   state_dir=Path(state) if state else cls.state_dir)


def github_user(token) -> tuple[str | None, str | None]:
    """(numeric id, login) of a verified GitHub token, as FastMCP's GitHub
    verifier records them."""
    if token is None:
        return None, None
    claims = getattr(token, "claims", None) or {}
    uid = claims.get("sub") or getattr(token, "subject", None)
    return (str(uid) if uid is not None else None), claims.get("login")


class Allowlist:
    """ASGI middleware, inside FastMCP's authentication: a request with a valid
    token from a GitHub account not on the list gets 403. Requests without a
    token are left to FastMCP (401 with the OAuth challenge)."""

    def __init__(self, app, allowed_ids):
        self.app = app
        self.allowed = frozenset(str(i) for i in allowed_ids)

    async def __call__(self, scope, receive, send):
        token = getattr(scope.get("user"), "access_token", None) if scope["type"] == "http" else None
        if token is not None:
            uid, login = github_user(token)
            if uid not in self.allowed:
                log.warning("denied GitHub user %s (%s) %s %s", login, uid,
                            scope.get("method"), scope.get("path"))
                body = json.dumps({"error": "forbidden",
                                   "error_description": "this GitHub account may not use this server"}).encode()
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def _current_user() -> tuple[str | None, str | None]:
    from fastmcp.server.dependencies import get_access_token
    return github_user(get_access_token())


def build(voice: Voice, allowed_ids, *, auth=None,
          identify: Callable[[], tuple[str | None, str | None]] = _current_user) -> FastMCP:
    """The FastMCP server. `auth` is None only in tests, which call the tools
    in process; main() always passes the GitHub provider."""
    allowed = frozenset(str(i) for i in allowed_ids)
    mcp = FastMCP("devbox-agents", instructions=INSTRUCTIONS, auth=auth)

    async def call(tool: str, fn, *, agent: str | None = None, message: str | None = None):
        uid, login = identify()
        if uid not in allowed:     # the middleware already refused; never rely on it alone
            log.warning("refused %s for GitHub user %s (%s)", tool, login, uid)
            return {"status": "error", "error": "This GitHub account may not use this server."}
        log.info("%s user=%s(%s) agent=%s message=%s", tool, login, uid, agent,
                 json.dumps((message or "")[:LOGGED_CHARS], ensure_ascii=False) if message else "-")
        try:
            result = await anyio.to_thread.run_sync(fn)
        except VoiceError as exc:
            out = {"status": "error", "error": str(exc)}
            if exc.candidates:
                out["candidates"] = exc.candidates
            log.info("%s agent=%s -> error: %s", tool, agent, exc)
            return out
        except Exception:
            log.exception("%s agent=%s failed", tool, agent)
            return {"status": "error", "error": "The server failed; see its journal."}
        if isinstance(result, dict):
            log.info("%s agent=%s -> %s", tool, agent, result.get("status", "ok"))
        return result

    @mcp.tool
    async def list_agents(project: str | None = None) -> dict:
        """List the user's agents: name, state (running, parked, stopped,
        crashed), when each was last active, and what it is for. Give a project
        to list only that project's agents. Running agents come first. When
        reading this aloud, name only the few that matter to the question."""
        result = await call("list_agents", functools.partial(voice.list_agents, project),
                            agent=project)
        return result if "status" in result else {"agents": result}

    @mcp.tool
    async def ask_agent(agent: str, message: str, wait_seconds: int = 60) -> dict:
        """Send the user's message to an agent and wait for its answer.

        agent: "<project>/<name>", or just a project for its main agent; spoken
        forms like "analyst threat" work. If the name is unclear the result
        lists candidates: ask the user which one rather than guessing.
        message: what the user wants the agent to know or do, in their words.
        wait_seconds: how long to wait for the answer (at most 90).

        status is "done" (reply holds the agent's answer: summarise it aloud
        in a sentence or two), "working" (the agent is still on it: tell the
        user and offer to check later with get_reply), "needs_approval" (the
        agent waits for someone to answer a dialog in its own session; read out
        "dialog"; this tool cannot answer it) or "error". A parked agent is
        woken up with the message."""
        wait = max(0, min(int(wait_seconds), MAX_WAIT))
        return await call("ask_agent", functools.partial(voice.ask, agent, message, wait),
                          agent=agent, message=message)

    @mcp.tool
    async def get_reply(agent: str, wait_seconds: int = 30) -> dict:
        """Check on the last message ask_agent sent to an agent, waiting up to
        wait_seconds (at most 90) for it to finish. Same result as ask_agent.
        Use it when ask_agent came back "working"."""
        wait = max(0, min(int(wait_seconds), MAX_WAIT))
        return await call("get_reply", functools.partial(voice.get_reply, agent, wait),
                          agent=agent)

    @mcp.tool
    async def agent_status(agent: str) -> dict:
        """What an agent is doing, without disturbing it: its state, when it
        was last active, its mission and next steps from its brief, whether it
        is busy, and whether a permission dialog is waiting for someone (with
        the dialog's text). Answer "what is X doing?" with this, briefly."""
        return await call("agent_status", functools.partial(voice.status, agent), agent=agent)

    return mcp


def github_auth(settings: Settings):
    from fastmcp.server.auth.providers.github import GitHubProvider
    return GitHubProvider(
        client_id=settings.client_id, client_secret=settings.client_secret,
        base_url=settings.base_url,
        # Only the numeric id is needed, which /user gives with any token.
        required_scopes=["read:user"],
        # Each request otherwise asks GitHub twice who the token belongs to.
        cache_ttl_seconds=300,
        jwt_signing_key=settings.jwt_key,
        allowed_client_redirect_uris=list(settings.redirect_uris),
    )


def app(settings: Settings, voice: Voice | None = None):
    """The ASGI app: FastMCP over Streamable HTTP, with the allowlist."""
    import fastmcp
    from starlette.middleware import Middleware
    # The OAuth proxy keeps client registrations and upstream tokens
    # (encrypted) under fastmcp's home; keep them with the rest of our state.
    fastmcp.settings.home = settings.state_dir / "fastmcp"
    voice = voice or Voice(service.Ctx.default(), settings.state_dir)
    mcp = build(voice, settings.allowed_ids, auth=github_auth(settings))
    return mcp.http_app(path=PATH, middleware=[Middleware(Allowlist, allowed_ids=settings.allowed_ids)])


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(levelname)s %(name)s: %(message)s")
    settings = Settings.from_env()
    import uvicorn
    log.info("listening on http://%s:%d%s for %s%s; allowed GitHub ids: %s", HOST, settings.port,
             PATH, settings.base_url, PATH, ", ".join(sorted(settings.allowed_ids)))
    uvicorn.run(app(settings), host=HOST, port=settings.port, log_level="warning",
                proxy_headers=False)
    return 0
