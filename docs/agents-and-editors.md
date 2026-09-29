# Agents and editors

A session runs a coding agent in the container, or two side by side, or none, and opens one editor on it. Both are a choice per user, per organization or per session; everything else (credentials, policies, permission requests, reports) works the same whichever you pick.

| | Choices | Set with |
|---|---|---|
| Agent | `claude-code` (the default with VS Code): Claude Code · `codex`: OpenAI Codex · both: `[claude-code, codex]` · `none` (the default with Cursor and Kiro): the editor's own AI only | `agent:` in the configuration, `--agent`, **Coding agents** in the Web UI's start form and **Settings**, *Customize* in the VS Code extension |
| Editor | `vscode` (default): VS Code · `cursor`: Cursor · `kiro`: Kiro | `ide:` in the configuration, `--ide`, **Editor** in the Web UI's start form and **Settings**, *Customize* in the VS Code extension |

```bash
cactus start ~/my-project --agent codex --ide cursor -p dev=readonly
cactus start ~/my-project --agent claude-code,codex       # both agents in one session
cactus start ~/my-project --ide kiro                       # Kiro's own AI, no agent installed
cactus start ~/my-project --ide kiro --agent claude-code   # Kiro, with Claude Code next to its AI
```

The session list (Web UI, extension) and the report say which agents and editor each session ran.

**Topics**

- [Support status](#support-status)
- [Claude Code](#claude-code)
- [Codex](#codex)
- [VS Code and Cursor](#vs-code-and-cursor)
- [Kiro](#kiro)
- [Both agents in one session](#both-agents-in-one-session)
- [The editor's own AI](#the-editors-own-ai)
- [What each agent is told](#what-each-agent-is-told)
- [How it works](#how-it-works)

## Support status

**Claude Code in VS Code is the supported combination**: every feature (policies, permission requests, reports, live monitoring, the network allowlist, git, sign-in, the chat journal, the Web UI and the VS Code extension) is tested with it on every [platform](platforms.md), with the unit and the end-to-end suites. **Codex, Cursor and Kiro are experimental**: they work and are covered by tests, but not every feature and every platform is checked with them, and they depend on third-party pieces that change without notice.

| | Status | Tested on |
|---|---|---|
| Claude Code in VS Code | Supported | WSL, Ubuntu, Windows (Podman), macOS (colima): every feature |
| Codex | Experimental | The CLI with a scripted model (journal, hooks, full access), in the end-to-end suite on WSL, Ubuntu and Windows (Podman); the extension installed in VS Code (WSL, Ubuntu, Windows), Cursor and Kiro (WSL) |
| Cursor | Experimental | WSL: attaches, installs the agent's extension, closes at stop. Ubuntu and Windows (unattended, not signed in to Cursor): attaches and installs the extension; the window stayed open at stop (below) |
| Kiro | Experimental | With Open Remote - SSH 0.3.1 on WSL, Ubuntu and Windows: attaches over SSH and installs the agent's extension; the window closes at stop on WSL and stayed open elsewhere in unattended runs (below) |
| Claude Code and Codex together | Experimental | Both CLIs with scripted models (journal, hooks, each agent's record), in the end-to-end suite on WSL; both logins adopted from the host, the Codex one signed in on Windows, checked in a container on WSL |

What changes with them, and what it can mean for you:

| | How it differs from Claude Code in VS Code | Limits and possible impact |
|---|---|---|
| Codex | Its rules and hooks are in `/etc/codex/requirements.toml`, not in a managed CLAUDE.md; it runs in full access mode, because its own sandbox cannot run in the container ([Codex](#codex)) | The container is its only sandbox, as it is for Claude Code. The analyses (report, request review, monitoring) run on Codex in the analysis sandbox when Codex is the only agent, on its shared login; Codex's tools are turned off one by one there, as it has no single switch for them ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)). Its hosted tools (web search) run at OpenAI and reach the journal only through the transcript. A new Codex release can change its configuration or its hooks: check the journal of your first session after an update |
| Cursor | Its own Dev Containers extension and URI form; extensions from Cursor's marketplace, not Microsoft's | With no agent (the default in Cursor), Cursor's own AI gets the journal's hooks and the session's rules through Cursor's administrator hooks file in the container ([The editor's own AI](#the-editors-own-ai)); this is not yet checked in the Cursor window. An extension version on Cursor's marketplace can lag behind (the Codex extension did by a week), or be missing. The window is closed at stop by the *Cactus session window* extension in the container, which runs only once Cursor's extension host does (Cursor may ask you to sign in first); on WSL Cactus closes it from Windows too. In unattended runs on Ubuntu and Windows it stayed open, and Cursor then tried to create the container again; that container cannot start without the session, and the next session's stop removes it (or `docker rm` it). Close the Cursor window before you stop the session, and keep Cursor from reopening it ([Platforms](platforms.md#keep-the-editor-from-reopening-a-finished-session)) |
| Kiro | No Dev Containers support: Cactus starts the container with the Dev Containers CLI and Kiro attaches over SSH (`docker exec` into `sshd`); Cactus adds `Include cactus.conf` to your SSH config | Kiro's own AI (specs, its agent) runs in the container, signed in with your Kiro login ([Kiro's own AI](sign-in.md#kiros-own-ai)); with no agent (the default in Kiro) it gets the session's rules as global steering and the journal's hooks as global hooks ([The editor's own AI](#the-editors-own-ai)): the journal holds its prompts and tool calls, not its replies. Extensions come from Open VSX. Kiro's remote server is downloaded from Kiro for your Kiro version: a Kiro update that changes it can stop the attach. Kiro starts the extensions in the container (the agent's, and the one that closes the window at stop) only once you have answered its prompt to trust the remote host; until then the agent is not available, and outside WSL the window stays open at stop |

Fixes and reports are welcome: open a pull request, following [Development](development.md) and [Contributing](contributing.md). A change to an agent or an editor should come with its end-to-end test, as `tests/e2e/test_agents_e2e.py` does, and say on which platforms it was tried.

## Claude Code

The default. The Claude Code extension (`anthropic.claude-code`) is installed in every container; its state (`~/.claude`) is kept per workspace between sessions, and its sign-in is shared between workspaces ([Agent sign-in](sign-in.md)). `agent_cli: true` also bakes the `claude` CLI into the tools image.

## Codex

```yaml
agent: codex
```

The Codex extension (`openai.chatgpt`) is installed instead, with its state in `~/.codex` (`CODEX_HOME`), kept per workspace. Sign in with ChatGPT or an API key, or use Amazon Bedrock: see [Agent sign-in](sign-in.md#signing-in-to-codex). `agent_cli: true` bakes the `codex` CLI into the image; `codex login --device-auth` in the container's terminal is then the easiest way to sign in.

Codex runs in **full access mode** in the container. Codex's own sandbox needs user namespaces (bubblewrap) or Landlock, which the container, with every capability dropped and no new privileges, does not allow: commands would simply fail. The container is the sandbox, as it is for Claude Code. The modes that cannot work there (`workspace-write`) are refused by the managed configuration; read-only stays available.

The analyses (reports, request reviews, monitoring) run on Codex in the sandbox when Codex is the only agent, on Claude when Claude Code is one of them, or on Amazon Nova with `analysis.engine: bedrock` ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

## VS Code and Cursor

Both attach with their own Dev Containers extension, which builds and starts the container from the `.devcontainer/devcontainer.json` Cactus writes:

- **VS Code** with Microsoft's Dev Containers extension (`ms-vscode-remote.remote-containers`).
- **Cursor** with Anysphere's Dev Containers extension (`anysphere.remote-containers`), which Cursor offers when you install "Dev Containers". On WSL, Cursor resolves the container inside WSL, where Docker runs. Cursor's extensions come from its own marketplace, which carries the Claude Code and Codex extensions.

Cactus opens the editor on the container directly (`code --folder-uri …`, `cursor --folder-uri …`); the `code` or `cursor` command must be on the `PATH`. Both editors forward the gpg-agent and X11 sockets into the containers they start; Cactus blocks both in every session ([Container tools](container.md)).

Cursor brings its own AI, so a Cursor session installs no agent unless you choose one; see [The editor's own AI](#the-editors-own-ai).

## Kiro

```yaml
ide: kiro
```

Kiro has no Dev Containers support, so Cactus does that part itself and Kiro attaches over SSH:

1. Cactus starts the container with the **Dev Containers CLI** (`devcontainer up`, the reference implementation the extensions run), from the same `devcontainer.json`.
2. It installs **Kiro's remote server** for your Kiro version in the container (downloaded from Kiro's own address), and the session's extensions from Open VSX.
3. Kiro attaches with **Open Remote - SSH** through an SSH host `cactus-<workspace hash>`, whose connection is `sshd` run on the stdin and stdout of `docker exec`: no daemon and no port, on your machine or in the container.

Before the first Kiro session:

- Install the extension in Kiro: `kiro --install-extension jeanp413.open-remote-ssh` (Open Remote - SSH, MIT, from Open VSX; Kiro checks its signature).
- Install the Dev Containers CLI, which needs Node.js: `npm install -g @devcontainers/cli` (without it Cactus runs a pinned release through `npx`).
- Make sure the `kiro` command is on the `PATH`. On macOS, run **Shell Command: Install 'kiro' command in PATH** from Kiro's command palette if `kiro --version` is not found; without the command a Kiro session does not start.

The first Kiro session adds, at the top of your SSH config (`~/.ssh/config`; on WSL the Windows one, which Kiro reads), the line `Include cactus.conf`, and writes `~/.ssh/cactus.conf` with one `Host cactus-????????????` entry (`cactus-` and a 12-character workspace hash; do not name a host of yours `cactus-…`): the `docker exec` connection, Cactus's own key (`~/.cactus/ssh/id_ed25519`, made once, accepted only by Cactus containers), no agent forwarding. Remove both to undo it. Cactus always writes `~/.ssh/config`: a different file set in Kiro's `remote.SSH.configFile` is not used.

Kiro sessions get the same editor settings as VS Code's (no git sign-in from your machine's account in the container), and **no port is forwarded on its own**. Forward a port by hand from Kiro's *Ports* view when you need one.

When Kiro connects it asks whether you trust the remote host: an extension running in a remote can ask the editor for local actions, such as opening a local terminal. The same holds for any editor attached to a container; see [Security overview](../README.md#security-overview). Answer **Trust and Connect** (tick *Always trust this remote host* to be asked once per workspace): with **Don't Connect**, Kiro starts no extension in the container, neither the agent's nor Kiro's own AI, whose sign-in then waits forever.

The container's environment reaches Kiro's server and everything it starts (terminals, the agent's extension), as with the Dev Containers extension in VS Code: the agent's home, git's own configuration, the network allowlist's proxy.

## Both agents in one session

```yaml
agent: [claude-code, codex]      # the first is the primary one: it is listed first
```

Both extensions are installed, each agent gets its own home, login and managed configuration, with the same session rules, and the journal records both. Nothing else changes: the same policies, the same `cactus-perm`, the same report, which reads both agents' chats merged in time order. With `agent_cli: true` the tools image has both command-line tools (a separate image, built once). With `egress: allowlist` both agents' sign-in hosts are reachable. With `auth: login` each agent keeps its own login; with `auth: bedrock` both use the agent profile.

Codex is still experimental, so a session with both is too ([Support status](#support-status)).

## The editor's own AI

Cursor and Kiro bring an AI of their own, so a session with either installs **no agent** unless you choose one (`agent:`, `--agent`, the **Coding agents** boxes; `agent: none` says it explicitly with VS Code too). Nothing is installed that you did not pick: not the agents' extensions, not Live Preview. Their AI then gets what the agents get from their managed files, through the editor's own mechanism, in files the container cannot change:

| | Kiro | Cursor |
|---|---|---|
| The session's rules (`ask_access`) | Global steering, `~/.kiro/steering/cactus.md`, always included | The additional context of its `sessionStart` hook |
| The journal's hooks (prompts, tool calls) | Global hooks, `~/.kiro/hooks/cactus.json` (`UserPromptSubmit`, `PreToolUse`) | The administrator's hooks file, `/etc/cursor/hooks.json` (`beforeSubmitPrompt`, `preToolUse`) |
| Status | Checked in the end-to-end suite: the files are read-only in the container, a hook's record reaches the host | Written from Cursor's own code (it reads that file from the container); not yet checked in the Cursor window |

What it covers, and what it does not:

- **Permission requests.** The rules tell the editor's AI about `cactus-perm`, as they tell an agent; you answer the request the same way.
- **The journal and the report.** Each prompt and each tool call is on the host's record before it runs, as with an agent. The editor keeps no transcript Cactus can copy, so the report's chat for its AI is those records: your prompts and its tool calls with their input, not its replies ([Chat journal](chat-journal.md)).
- **Weaker than an agent's managed settings.** The editor's user and project settings cannot remove these files, but Kiro runs its hooks only in a workspace it trusts, and lets you switch a hook off in its settings. If a hook does not run, its prompts and tool calls are not recorded; the AWS activity still is, in CloudTrail.
- **The analyses** run in the sandbox on the agent your configuration names (`agent:`, Claude Code when it names none), on its login from an earlier session (for Claude, or `~/.cactus/analyzer-token`), or on Nova with `analysis.engine: bedrock` ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

With an agent chosen as well, both work side by side: the agent with its managed files, the editor's AI with its own, each recorded apart.

## What each agent is told

The session's rules, its policies and how to ask for more (`ask_access`) reach each agent the way its vendor provides for organization-wide configuration, which the user's and the project's settings cannot override; the files are read-only in the container:

| | Claude Code | Codex |
|---|---|---|
| Instructions | `/etc/claude-code/CLAUDE.md` | `additional_developer_instructions` in `/etc/codex/requirements.toml` (a readable copy: `/etc/codex/AGENTS.md`) |
| Hooks that record every prompt and tool call ([Chat journal](chat-journal.md)) | `/etc/claude-code/managed-settings.json` | `/etc/codex/requirements.toml` |
| Bedrock | `env` in `managed-settings.json` | `model_provider` and `model_providers.amazon-bedrock` in `requirements.toml` |
| Defaults | | `/etc/codex/config.toml`: full access |

## How it works

Why it is built this way: [Agents and editors](design/agents-and-editors.md), in [Architecture and design](design/overview.md).
