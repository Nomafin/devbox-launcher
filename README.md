# devbox-launcher

A small web UI and command line for running **named, long-lived
[Claude Code](https://claude.com/claude-code) agents** on a headless
development box — so you can start, resume and retire them from your phone
without SSHing in.

Each agent is an interactive `claude --remote-control` session in tmux. You
drive it in the Claude mobile app or at claude.ai/code, or attach to it from a
terminal; the launcher starts, stops, parks and monitors it.

<p align="center">
  <img src="docs/images/launcher-sessions.png" width="380"
       alt="The launcher on a phone: five projects with their agents. Acme has a live main agent and a live agent 'billing' in Accept edits mode with its mission underneath; blog's main has been live for 8 days and its last Run command finished with exit 0; demo has a stopped main and a scratch session starting; notes has a stopped main to resume; webapp's main failed to start with the CLI's login error and its agent 'search' crashed with exit 1.">
</p>

Every project row lists its agents. The coloured rail is a health signal, not
just "process alive" — green means the agent is live and reachable from the
app, amber that it is starting or not connected, red that it failed or crashed,
with Claude's own error underneath.

When the box's Claude login expires every agent fails the same way, so the
launcher lets you fix that from the phone too, without a shell:

<p align="center">
  <img src="docs/images/launcher-signed-out.png" width="380"
       alt="A red banner reading 'This box is signed out of Claude — No agent can start until it is signed in again', with a Sign in button above the project list.">
</p>

Claude sometimes needs *you* to run a command — a production deploy, an
interactive login — and over Remote Control you cannot type `! <cmd>` from the
app. **Run command** runs it on the box, in the project's directory, with the
output, any prompt and the exit code right there in the modal:

<p align="center">
  <img src="docs/images/launcher-run.png" width="380"
       alt="The Run command modal over the blog row: the command 'git pull origin main', its directory, the command's output, 'Finished — exit code 0', and Copy output and Done buttons.">
</p>

<sub>Screenshots are rendered from fabricated data by
<a href="docs/demo_server.py">docs/demo_server.py</a>, which stubs tmux and the
Claude CLI and lets the real UI and agent code draw the page.</sub>

> **Read [SECURITY.md](SECURITY.md) before installing.** This service starts AI
> agent sessions that can read and write your code, and it has **no
> authentication of its own**. It is designed to sit behind Tailscale.

## Requirements

- Linux with **systemd** (user services + lingering), developed on Ubuntu 24.04
  in an LXC container; or **macOS** with launchd — see
  [docs/macos.md](docs/macos.md).
- **Python 3.12+** with `venv`
- **tmux** — the process supervisor for agents
- **git**
- **Claude Code CLI** on `PATH`, signed in to a claude.ai subscription that
  includes Remote Control
- **Tailscale** — the intended and only recommended way to reach the UI

## Install

```bash
git clone https://github.com/<you>/devbox-launcher.git
cd devbox-launcher
./install.sh
```

Run it as the user whose agents you want to manage — not as root. It:

- creates a venv and installs the package;
- links `agentctl` into `~/.local/bin`;
- installs the agents' tmux config (`~/.config/agents/tmux.conf`) and the
  `/handoff` command (`~/.claude/commands/handoff.md`);
- on a Mac, writes the launchd agents described in
  [docs/macos.md](docs/macos.md) instead of the next two steps;
- writes three systemd `--user` units: the web app, `agents-reap.timer`
  (enabled and started), and `agents-restore.service` (enabled, so it runs at
  boot — never started by the install, which would start every agent that was
  last marked running);
- enables lingering (the one step that needs `sudo`), starts the service and
  waits for it to answer.

Then publish it to your tailnet:

```bash
tailscale serve --bg 8765
```

The UI is now at `https://<host>.<your-tailnet>.ts.net`. This needs tailnet
HTTPS certificates enabled once, in the Tailscale admin console under DNS.

Re-run `./install.sh` to update after a `git pull`; it force-reinstalls and
restarts. Running agents survive the restart (the unit sets
`KillMode=process`).

**`agentctl` over ssh.** Many distributions put `~/.local/bin` on `PATH` only
for login shells, so `ssh box agentctl ls` (a non-interactive command) does not
find it. Either link it somewhere on the system `PATH`,

```bash
sudo ln -sf ~/.local/share/devbox-launcher/venv/bin/agentctl /usr/local/bin/agentctl
```

or call it by its full path (`ssh box '~/.local/bin/agentctl ls'`).

## Configuration

All optional, read from the environment by the systemd units:

| Variable | Default | Meaning |
|---|---|---|
| `LAUNCHER_BASE_DIR` | `~/projects` | Directory scanned for projects |
| `LAUNCHER_HOST` | `127.0.0.1` | Bind address — see SECURITY.md before changing |
| `LAUNCHER_PORT` | `8765` | Bind port |
| `LAUNCHER_VENV` | `~/.local/share/devbox-launcher/venv` | Install location (install-time only) |
| `LAUNCHER_RUN_USER` | *(empty)* | Tailnet login allowed to use **Run command**; empty hides the feature — see below |
| `LAUNCHER_GITHUB` | *(empty)* | `1` turns on the **Clone** and **New project** pages — see below |
| `LAUNCHER_GITHUB_INVITES_FROM` | *(empty)* | GitHub account whose repo invitations the Clone page accepts; empty leaves invitations alone |
| `LAUNCHER_NTFY_URL` | *(empty)* | ntfy topic URL (e.g. `https://ntfy.sh/<topic>`) pushed to when an agent creates or wakes another; empty means no pushes. `install.sh` records it for `agentctl`; re-running without it keeps the recorded one |
| `LAUNCHER_MCP` | *(empty)* | `1` installs the MCP server for claude.ai chats, `0` removes it; empty keeps an earlier install — see below (Linux only) |
| `LAUNCHER_MCP_PORT` | `8770` | Its port, on 127.0.0.1 |
| `AGENTS_HOME` | `~/.config/agents` | Agent registry and briefs (rarely worth changing) |

## How projects are discovered

Everything under `LAUNCHER_BASE_DIR` that is either:

- a **git repo** — a directory containing `.git`; or
- a **group** — a directory containing a `claude-project/` subdirectory
  alongside several code repos. Agents launch in `claude-project/`, which acts
  as the config and history anchor, and reach the sibling repos normally.

A directory that is both is treated as a repo.

## Agents

An **agent** is one long-lived Claude conversation with a name. It shows up
in the Claude app, on the page and in tmux as `<project>/<name>`, and the
launcher and `agentctl` are two front ends to the same registry
(`~/.config/agents/registry.json`) — anything done in one shows in the other.

There are three kinds:

- **main** — every project's default agent. Works in the project checkout
  itself. Can be stopped and parked, never archived.
- **named agent** — created with **+ New agent on its own branch** at the
  foot of a project's card (or
  `agentctl new <project>/<name>`). Works in its own git worktree,
  `<launch dir>/.claude/worktrees/<name>`, on branch `agent/<name>`, so several
  agents can edit the same repo at once.
- **scratch** — **Quick question**, a throwaway session for a one-off question.
  No brief, branch or worktree; deleted when stopped, and by the reaper after
  12 idle hours.

Each project is a card with its agents under *Claude agents*. An agent is
titled by the branch its directory has checked out (*Agent on `main`*) and is
collapsed to one line: its state, **Copy terminal command** while it runs, and
its main button. Tap the line to open it for Fresh, Park, Archive, the
permission mode and **Screen now**; the browser remembers which are open.

An agent's main button is **Start** (**Resume** when it has a conversation to come
back to), **Stop** when running, or **Recreate worktree** when the worktree has
been deleted from disk. Start takes a few seconds while it waits for Claude to
say `/remote-control is active`; then tap **Open in the Claude app**, or pick
`<project>/<name>` in the app.

| Rail | Means |
|---|---|
| green — *Live* | connected; reachable from the app |
| amber — *Starting…* / *Not connected* | running, Remote Control not up (yet) |
| red — *Start failed* | Claude exited on start; its error is shown |
| red — *Crashed (exit N)* | Claude died after it had started; *Screen now* has its last lines |
| red — *Worktree missing* | the agent's worktree is gone; **Recreate worktree** rebuilds it from the branch |
| none | stopped |

A live row shows how long it has been up; a stopped one when it was last
active. **Screen now** expands the last 20 lines of the pane.

### Briefs, `/handoff` and Fresh

Every agent except scratch has a **brief** — a short Markdown file at
`~/.config/agents/briefs/<project>/<name>.md` with four sections: Mission,
State, Next steps, Gotchas. The agent's process has its path in
`AGENT_BRIEF`, and is told to keep it current. The Mission line is shown on
the row.

**Fresh conversation** starts a new conversation for the agent, seeded from its
brief. Before going fresh, run **`/handoff`** in the agent: it rewrites the
brief so the new conversation knows what the old one did. If the brief has not
been updated since the agent's last activity, Fresh refuses (*the brief is
stale*) and the button becomes **Fresh anyway** for one tap.

**`/clear`** inside the agent works too, from the terminal or the Claude app.
A hook the launcher registers for its agents runs `/handoff` on the old
conversation in the background if the brief is stale (about a minute before
the new conversation is ready), then loads the brief into the new one. Resume
and restore follow the agent to its newest conversation.

### Parking and archiving

- **Park** stops an idle agent and hides it behind the page's **Parked (N)**
  button; Start wakes it with its conversation. The reaper
  (`agents-reap.timer`, every 30 minutes) parks agents idle for six hours.
  Idle means no transcript writes, no typing and no output, and a session
  with a terminal attached is never touched.
- **At most 16 agents run.** Starting a 17th parks the one idle the longest,
  and the reaper and boot-time restore keep to the same number (restore brings
  back the most recently used). Attached agents are never parked for it.
  Scratch sessions don't count.
- **Archive** (named agents, when stopped) removes the worktree and files the
  brief away. It **refuses**, and says why, when the worktree has uncommitted
  changes, commits on no remote, or a gitignored file at its top level (a
  `.env`, a scratch note — `git status` is silent about those but removing the
  worktree deletes them). There is no force button on purpose: this is driven
  from a phone. Commit and push, then archive. The branch is left behind.

### Reboots and crashes

tmux does not survive a reboot. `agents-restore.service` runs at boot and
resumes every agent that was running when the box went down; stopped and
parked agents stay down. An agent closed from inside with `/exit` counts as
stopped. One that **crashed** (non-zero exit) stays red with its output until
you tap Resume, and a reboot resumes it too.

### Permission mode

Every agent row has a `▸ Permission mode` disclosure with four chips:
**Default (settings)**, **Accept edits**, **Auto**, **Plan** — that is
`claude --permission-mode`, which is fixed when the process starts. On a
stopped row it sets what the next Start uses; on a running row it restarts the
agent (a few seconds) and resumes the same conversation. **Default (settings)**
passes no flag, so `defaultMode` in `~/.claude/settings.json`, or else the
CLI's own default, applies. `bypassPermissions` and `dontAsk` are deliberately
not offered; see [docs/how-it-works.md](docs/how-it-works.md).

Agents cost roughly 165 MB each while running (more with their builds and
tests); stopped and parked agents cost nothing.

### Memory fence

With `LAUNCHER_AGENTS_MEMORY_MAX=9G ./install.sh` (systemd only) the agents'
tmux server runs in `agents.slice`, so every agent and everything it starts
(builds, test suites, dev servers) shares that limit, plus
`LAUNCHER_AGENTS_SWAP_MAX` of swap (default `1G`). At the limit the kernel
kills the largest process *inside* the slice, normally a build, and the rest of
the machine (sshd, the launcher) stays reachable. Size it to leave a few GB for
the system. Without the option nothing changes; re-running `install.sh`
without it removes the fence. See [docs/how-it-works.md](docs/how-it-works.md)
for moving an already-running server into the slice.

## agentctl

The same operations from a shell on the box:

```bash
agentctl ls [--project P] [--dir D] [--all]   # agents and their state (--all: archived too)
agentctl new <project>/<name> [--mode M] [--brief-file F]   # worktree, branch agent/<name>, brief
agentctl start <target> [--fresh [--force]] [--create [--brief-file F]] [--repair]
               [--prompt TEXT | --prompt-file F] [-- <claude args>]
agentctl stop|park|archive <target>
agentctl mode <target> --set default|acceptEdits|auto|plan
agentctl scratch [--dir D | --project P]      # a Quick chat
agentctl brief-status <target>                # is the brief stale?
agentctl resolve <target>                     # which agent a target means
agentctl reap | restore                       # what the timer and the boot unit run
agentctl import [--dry-run]                   # one-time migration from instances, below
```

A target is `<project>/<name>`, or `--dir <path>` with just a name (default
`main`); any directory inside the project works, and typing the project's own
name means `main`. `--json` prints one JSON object. To work in an agent from a
terminal, attach to its tmux session:

```bash
agentctl start notes/drafts
tmux -u -L agents attach -t '=notes/drafts'
```

`agentctl` exits non-zero with a reason on stderr, and the exit code says what
kind, so scripts can act on it:

| Code | Meaning |
|---|---|
| 2 | invalid arguments or name |
| 3 | unknown project or agent |
| 4 | stale brief (Fresh without `--force`) |
| 5 | start failed |
| 6 | refused (e.g. archive with unsaved work) |
| 7 | agent already exists |
| 8 | worktree missing (use `--repair`) |
| 9 | `--prompt` given but the agent is running (send it a message instead) |
| 10–17 | refused to an agent caller; see [Agents managing agents](#agents-managing-agents) |

`start --prompt` (or `--prompt-file`) starts a stopped or parked agent with
that text as its first message: in its current conversation, or a new one with
`--fresh`. A running agent is refused (exit 9), since it would never see it.

### Agents managing agents

An agent can run `agentctl` too: every agent's session has
`AGENT_NAME=<project>/<name>` in its environment, and when that is set
`agentctl` acts for that agent and holds it to these limits (people are never
limited):

| Code | Rule |
|---|---|
| 10 | nothing is started or created while less than 1.5 GB of memory is available |
| 11 | …or while 10 or more agents run |
| 12 | an agent has at most 3 live (not archived) agents of its own |
| 13 | an agent that another agent created may not create agents |
| 14 | agents create agents only in their own project (waking any agent is fine) |
| 15 | agents park, stop or restart only themselves and agents they created |
| 16 | a new agent is never more permissive than its parent (plan < default < acceptEdits < auto); without `--mode` it gets the parent's |
| 17 | `archive`, `mode`, `scratch`, `import` and `schedule add/rm/pause/resume` are for people; after `--` only `--model` may be passed on |

The three numbers can be changed in `~/.config/agents/limits.json`:
`{"min_available_mb": 1536, "max_running": 10, "max_children": 3}`. The agent
that created another is recorded (`created_by` in the registry) and shown on
its row. Creating an agent, and waking one with a task, each push
"`<parent> created <child>: <mission>`" or "`<caller> woke <target>`" to
`LAUNCHER_NTFY_URL`, if set.

A typical delegation from inside an agent:

```bash
agentctl new notes/drafts --brief-file /tmp/drafts-brief.md
agentctl start notes/drafts --prompt-file /tmp/drafts-task.md
```

These are guardrails for agents that mean well, not a security boundary: an
agent's shell could unset `AGENT_NAME`. The settings every agent starts with
(`~/.config/agents/claude-settings.json`, passed with `--settings`) add the
permission half: `agentctl ls|resolve|brief-status|new|start|park|stop` run
without asking, `agentctl archive|mode|schedule` are denied, and so are Edit
and Write of `limits.json` and `registry.json`. Claude Code merges these with
your own settings, and a deny always wins.

**Copy terminal command.** A running agent's row has a button that copies
`ssh -t <user>@<this host> tmux -u -L agents attach -t "'=<project>/<name>'"`,
with the host the page was opened at (the box's tailnet name), for pasting
into any terminal. It needs ssh access to the box: Tailscale SSH
(`tailscale up --ssh`) or your key in `authorized_keys`. Ctrl-b d detaches
and leaves the agent running.

**Terminals.** Because `agentctl` speaks in exit codes and `--json`, a small
wrapper on your laptop can turn "the project of this directory" into an agent
over SSH: map the local directory to the box's, run
`ssh box agentctl resolve --json --dir <dir> <name>` (exit 3 means "would
create" — ask first, then `start --create`), and then
`ssh -t box tmux -u -L agents attach -t "'=<project>/<name>'"` (or mosh). This
repo does not ship such a wrapper; the reaper never parks a session with a
terminal attached.

### Migrating from listeners and instances

Earlier versions ran `claude remote-control` listeners and *instances*.
`agentctl import --dry-run` shows, and `agentctl import` registers, each
recorded instance whose worktree still exists as a named agent (stopped, with
an empty brief). Nothing old is stopped: in each old session run
`/handoff <brief path>` so the brief carries what it knew, then stop it
(`tmux -L devbox-launcher kill-session -t '=devbox-<slug>--<name>'`) and start
the agent with Fresh.

## Run a command (from the phone)

Claude sometimes needs **you** to run a command: one its permission check
refuses (it changes production) or one that waits for input (a login). Over
Remote Control `! <command>` cannot be typed, so each project card can carry a
**Run a command** button. It opens a modal: paste the command, tap **Run**, and
it runs in the project's launch dir with the output shown live. A prompt? Type
the answer and **Send**. **Ctrl-C** interrupts. When it exits, **Copy output**
copies command, output and exit code for pasting back to Claude.

Closing the modal does not stop the command; the row says *Command running* /
*Command finished · exit N* until you tap **Done**. One command per project at
a time. Each runs as the launcher's user in `bash -lc` inside tmux session
`launcher-run-<slug>` on the launcher's socket, so
`tmux -L devbox-launcher attach -t launcher-run-<slug>` takes it over from a
shell. Every run is logged to the journal; what you type at a prompt is not.

**This is a shell on the box, so it is off until you opt in** by setting
`LAUNCHER_RUN_USER` to your tailnet login (the `Tailscale-User-Login` header
that Tailscale Serve adds to every request it proxies, e.g.
`LAUNCHER_RUN_USER=you@example.com ./install.sh`). Anyone else gets 403, and
POSTs must be same-origin. Read the *Run command* section of
[SECURITY.md](SECURITY.md) before enabling it — in particular, tell your Claude
sessions to hand you commands rather than call the endpoint themselves; a
ready-made `CLAUDE.md` block (which also tells agents about their briefs) is in
[docs/claude-md-snippet.md](docs/claude-md-snippet.md).

## GitHub: clone and new projects

Off by default. With `LAUNCHER_GITHUB=1 ./install.sh` the main page gets **Clone**
and **New project** links; without it they are not there and the pages answer
404. They use the box's `gh` login, so the launcher stores no token. A clone goes
the way `gh` is set to talk to git: over SSH with the box's key when
`gh config get git_protocol` says `ssh`, otherwise over HTTPS, which needs
`gh auth setup-git` once for private repos.

**Clone** lists what that account can reach, most recently pushed first, with a
search box. A repo is cloned in the background into
`<LAUNCHER_BASE_DIR>/.cloning/<name>` and moved into place only when complete, so
a half-done or failed clone never shows up as a project. Then pick an existing
branch or make a new one, and the project is on the main page. Directories are named after the repo, so a second repo of the same name
under another owner says *Cloned*.

**New project** starts a git repository on `main` with an empty first commit, and by
default a private GitHub repo on the same account as its `origin`, pushed. If the repo cannot be
made, the project stays and its card says why.

With `LAUNCHER_GITHUB_INVITES_FROM=<account>`, opening Clone also accepts that
account's invitations to its own repos, so a repo shared with the box a moment ago
is simply on the list. An invitation to anyone else's repo, an organization's
included, is left alone whoever sent it.

## Schedules

With `LAUNCHER_SCHEDULES=1 ./install.sh` the main page gets a **Schedules** link,
and a job checks every five minutes what is due: `agents-schedule.timer` on Linux,
the `devbox.agents-schedule` launchd job on a Mac. Off, there is no link and no
job.

A schedule is a project, an agent name, times of day and a prompt. At each time the
agent starts a new conversation with that prompt, on a branch of its own
(`agent/<name>`, in a worktree), and is told to push that branch and open a pull
request, never to push to the default branch. That is an instruction to the agent,
not something enforced: protect the branch on GitHub if it has to hold. The run is an
ordinary agent, so you can watch it or take it over in the Claude app.

A run does not interrupt: if a terminal is attached or the agent was active in the
last ten minutes, that time is skipped and the page says so. A run more than an hour
late waits for its next time. The prompt is limited to 8000 characters; point it at a
file in the repo for more. A worktree has only what is in git, so a file like
`.env.local` is not there.

The same from a terminal: `agentctl schedule add <project>/<name> --at 06:00,18:00
--prompt-file task.md [--mode auto] [--model sonnet]`, and `ls`, `run`, `pause`,
`resume`, `rm`, `tick`.

## Talking to agents from claude.ai (voice)

CarPlay reaches only regular claude.ai chats, not Claude Code, but those chats
can use custom connectors. `devbox-mcp.service` is an MCP server (FastMCP,
Streamable HTTP) that lets a chat list the agents, send one a message and read
its answer, so you can talk to them while driving. Design:
[docs/specs/2026-12-19-voice-agents-mcp-design.md](docs/specs/2026-12-19-voice-agents-mcp-design.md).

Tools, with descriptions written for a voice chat:

- `list_agents(project?)`: name, state, last activity, the mission's first sentence.
- `ask_agent(agent, message, wait_seconds=60)`: delivers the message and waits
  (at most 90 s) for the end of the agent's turn. Returns `status` (`done`,
  `working`, `needs_approval` or `error`), `reply` and `since`.
- `get_reply(agent, wait_seconds=30)`: the same, for the last message sent.
- `agent_status(agent)`: state, last activity, the brief's Mission and Next
  steps, and whether a permission dialog is waiting (with its text).

Names forgive voice: `analyst threat`, `analyst slash threat` and `Analyst/Threat`
are all `analyst/threat`, a bare project is its `main`, and a bare agent name is
enough when only one project has it. Anything unclear comes back as candidates.

How a message travels: to a running agent it is typed into its pane
(`send-keys -l`, then Enter; Claude Code queues it if the agent is busy), and only
if the pane shows the input box. A parked, stopped or crashed agent is resumed
with the message as its first prompt, as **Start** in the launcher would, so the
launcher's cap applies (at the cap, the longest-idle agent is parked). The message
is prefixed with `[Voice message <id> from the user via claude.ai ...]`, which
tells the agent to answer in a few sentences, and the answer is read from the
agent's transcript: the text after its last tool call, once Claude Code records
the turn's end.

What it never does: answer a permission dialog (it reports `needs_approval` with
the dialog's text instead), press any key but the message and Enter, address
anything but registered agents (archived and scratch sessions excluded), or take
a second message for an agent still on the first. Messages are capped at 4,000
characters, on one line, without control characters. Every call is logged to the
journal with the GitHub user, tool, agent and the message's first 200 characters
(`journalctl --user -u devbox-mcp`).

### Install

1. Create a GitHub OAuth app (GitHub → Settings → Developer settings → OAuth
   Apps). Homepage: the public URL; callback: `<public URL>/auth/callback`.
2. Write `~/.config/devbox-mcp/env`, mode 0600:

   ```bash
   DEVBOX_MCP_GITHUB_CLIENT_ID=Ov23li...
   DEVBOX_MCP_GITHUB_CLIENT_SECRET=...
   # Numeric GitHub user ids (gh api user --jq .id), not login names
   DEVBOX_MCP_ALLOWED_GITHUB_IDS=1234567
   # Where claude.ai reaches it, without a path
   DEVBOX_MCP_BASE_URL=https://<host>.<tailnet>.ts.net:8443
   # Optional: DEVBOX_MCP_JWT_KEY (signs its tokens; default derived from the
   # client secret), DEVBOX_MCP_REDIRECT_URIS (default claude.ai's and
   # claude.com's callbacks), DEVBOX_MCP_STATE_DIR (default ~/.local/state/devbox-mcp)
   ```

3. `LAUNCHER_MCP=1 ./install.sh`. Later runs without `LAUNCHER_MCP` keep it
   installed and restart it; `LAUNCHER_MCP=0` removes it.
4. Make it reachable from Anthropic's cloud, which is where claude.ai calls
   connectors from. It listens on 127.0.0.1 only; Tailscale Funnel on its own
   port publishes it and nothing else:

   ```bash
   tailscale funnel --bg --https=8443 http://127.0.0.1:8770
   ```

   The tailnet policy must allow Funnel for the machine. The launcher itself
   (`tailscale serve`, port 443) stays tailnet-only: never funnel it.
5. In claude.ai: Settings → Connectors → Add custom connector, URL
   `<public URL>/mcp`. Sign in with GitHub when asked.

Auth: OAuth through GitHub (FastMCP's OAuth proxy, with the dynamic client
registration claude.ai uses), then an allowlist of GitHub user ids: any other
GitHub account gets 403. There is no way to run it without auth. Its OAuth state
(client registrations, encrypted upstream tokens) is kept under
`~/.local/state/devbox-mcp/fastmcp`.

## Documentation

- [SECURITY.md](SECURITY.md) — threat model; read it first
- [docs/how-it-works.md](docs/how-it-works.md) — architecture and design notes
- [docs/troubleshooting.md](docs/troubleshooting.md) — failure modes seen in practice
- [docs/claude-md-snippet.md](docs/claude-md-snippet.md) — tell Claude sessions about Run command and briefs

## Known limitations

- **It parses terminal output.** Health is scraped from `tmux capture-pane`,
  including the literal `/remote-control is active` line Claude Code prints.
  This is coupled to Claude Code's TUI and **will break** when that output
  changes. There is no stable API for this; the tests pin the strings
  currently relied on.
- **It has been run in exactly one environment** — an Ubuntu 24.04 LXC on
  Proxmox. The install script should be portable to any systemd Linux, but
  yours may well be the second machine it has ever touched. Bug reports
  welcome.
- **On Linux,** `hostinfo.py` reads `/proc/meminfo` (and is lxcfs-aware so it
  reports a container's limit rather than the host's). A Mac must stay logged in
  for the launcher to run; see [docs/macos.md](docs/macos.md).
- **No multi-user support.** One launcher, one Unix user, one Claude account.
  `LAUNCHER_RUN_USER` names one person, not a list.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

About 300 tests, no network or tmux required — the tmux and CLI boundaries are
driven through injected runners (the agent tests make throwaway git repos, so
`git` must be installed).

To regenerate the README screenshots, serve the UI against fabricated data and
capture it at a phone viewport (414 px wide):

```bash
python docs/demo_server.py                 # http://127.0.0.1:8799/  (full page)
python docs/demo_server.py --signed-out    # the signed-out banner   (viewport)
```

The Run command modal is the third image: with the server in its default
mode, send the `Tailscale-User-Login: you@example.com` header (the demo's
configured run user), tap **Run a command** on the `blog` card, and capture the
viewport.

## License

MIT — see [LICENSE](LICENSE).
