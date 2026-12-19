# Devbox agents from a claude.ai chat (voice in the car)

Date: 2026-12-19. Agreed with the user in homelab/main.

## Goal

The user drives and talks to Claude through CarPlay. CarPlay works only with
regular claude.ai chats, not Claude Code, but custom connectors do work there
(tested: Holvi and Ilves Analytics answer by voice in CarPlay). So: an MCP
server on the devbox, added to claude.ai as a custom connector, that lets a
chat list the named agents, send one a message and read its reply.

## Pieces and owners

- **MCP server code**: devbox-launcher repo (it owns `agentctl` and the agent
  registry), delivered as a PR by `devbox-launcher/main` (or a child agent it
  creates). Reuse `launcher.agents` (registry, runtime, cli) instead of
  shelling out where that is simpler and safe.
- **Deployment, Funnel, secrets**: homelab repo,
  `ansible/playbooks/configure-devbox-agents.yml`, plus a runbook section in
  `docs/runbooks/devbox.md`. Done by homelab/main after the PR is merged.
- **User steps**: create the GitHub OAuth app, allow Funnel in the tailnet
  policy if needed, add the connector in claude.ai, test in the car.

## Server

- Python, FastMCP (Streamable HTTP transport), a systemd **user** service
  (`devbox-mcp.service`), listening on `127.0.0.1:8770` only. Runs as miika,
  inside the same user session as the agents so tmux and agentctl work.
- Public reach: `tailscale funnel --bg --https=8443 http://127.0.0.1:8770`.
  claude.ai calls connectors from Anthropic's cloud, so tailnet-only is not
  enough. The launcher (443, `tailscale serve`) stays tailnet-only and is never
  funnelled.
- Auth: OAuth through GitHub (FastMCP's GitHub provider / OAuth proxy, with
  dynamic client registration as claude.ai expects). After login, allow only
  the user's GitHub account (by numeric user id, configured, not a login
  name); everyone else gets 403. No authless mode, no fixed-token fallback.
  Client id/secret come from `~/.config/devbox-mcp/env` (0600), never from the
  repo.
- Every tool call is logged (journal): time, GitHub user, tool, target agent,
  first ~200 chars of the message.

## Tools (first version)

Descriptions are written for a voice chat: say what to do and keep replies
short enough to read aloud.

1. `list_agents(project?: str)` — name, state (running/parked/crashed), age of
   last activity, the mission's first sentence. From the registry, like
   `agentctl ls --json`. Archived agents left out.
2. `ask_agent(agent: str, message: str, wait_seconds: int = 60)` — deliver the
   message, then wait up to `wait_seconds` (max ~90; claude.ai tool calls time
   out) for the agent to finish its turn. Returns `{status: "done"|"working"|
   "needs_approval"|"error", reply, since}`.
   - Agent names: accept `project/name`, and forgive voice sloppiness: case,
     spaces for `/` or `-`, a bare project meaning `<project>/main`. If
     ambiguous or unknown, return the candidates instead of guessing.
   - Prefix the delivered text so the agent knows the channel, e.g.
     `[Voice, from the user via claude.ai] <message>` and that its reply will
     be read aloud, so lead with the answer in a few sentences.
   - Running agent: type it into its pane in `tmux -L agents` with
     `send-keys -l` and then `Enter` (Claude Code queues input while busy).
     Refuse if the pane is not a Claude Code prompt (e.g. a permission dialog
     is showing — report `needs_approval` with the dialog's text instead).
   - Parked agent: `agentctl start <agent> --prompt-file <tmp>` (no
     `--fresh`). Crashed: same, resume.
   - Reply: read the agent's transcript JSONL (session_id in the registry,
     under `~/.claude/projects/<encoded cwd>/`): the assistant text after the
     delivered user message, up to the end of the turn. Detect turn end
     robustly (e.g. the Stop hook `agentctl hook` already runs, or the
     transcript's end-of-turn markers); don't rely on pane scraping for the
     text.
3. `get_reply(agent: str, wait_seconds: int = 30)` — the same status/reply for
   the latest message sent by this server to that agent, for long tasks.
4. `agent_status(agent: str)` — state, last activity, the brief's Mission and
   Next steps (from `$AGENT_BRIEF` file), whether a permission prompt is
   waiting. Lets "what is analyst/threat doing?" work without disturbing it.

Not in v1: creating, parking, archiving agents, modes, schedules, the
launcher's Run command, scratch sessions. (Possible v2: `new_agent`, `park`.)

## Limits and safety

- The agent's own permission checks are unchanged; the server never answers a
  permission dialog, presses keys other than the message and Enter, or sends
  Escape/C-c.
- Message length cap (e.g. 4,000 chars); strip control characters before
  send-keys.
- Only agents in the registry; no arbitrary tmux targets or paths.
- One in-flight `ask_agent` per agent; a second returns `working`.
- Respect agentctl's running-agent limit: if `start` refuses, return its
  message.

## Testing

- Unit tests in the launcher's style (fake tmux/registry, like
  `tests/agents/conftest.py`): name resolution, delivery to running/parked,
  turn-end detection from sample transcripts, needs_approval, allowlist 403.
- Live on the devbox: MCP Inspector or `curl` against 127.0.0.1:8770 with a
  scratch agent (not a real project agent); then through Funnel with the real
  OAuth flow from claude.ai on the web; then by voice in CarPlay.

## Open

- Whether the tailnet policy already allows Funnel for the devbox (nodeAttrs
  `funnel`). If not, the user adds it in the Tailscale admin console.
- Whether to post an ntfy notification when an `ask_agent` reply arrives after
  the chat gave up waiting (nice for the car; the launcher already has ntfy).
