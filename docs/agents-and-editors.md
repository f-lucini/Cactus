# Agents and editors

A session runs a coding agent (or two, or none) in the container and opens an editor on it; the rest works the same whatever you pick.

**In short:** Claude Code in VS Code is the default. Pick others per user or organization (`agent:`, `ide:`), per session (`--agent`, `--ide`, the Web UI's start form, *Customize* in the VS Code extension):

```bash
cactus start ~/my-project --agent codex --ide cursor -p dev=readonly
cactus start ~/my-project --agent claude-code,codex       # both agents in one session
cactus start ~/my-project --ide kiro                       # Kiro's own AI, no agent installed
cactus start ~/my-project --ide kiro --agent claude-code   # Kiro, with Claude Code next to its AI
```

| | Choices |
|---|---|
| Agent | `claude-code` (default with VS Code) · `codex` · both: `[claude-code, codex]` · `none` (default with Cursor and Kiro): only the editor's own AI |
| Editor | `vscode` (default) · `cursor` · `kiro` |

## Support status

**Current support status: it works on my machine.** My machine runs WSL with Ubuntu, and VS Code with the Claude Code extension signed in with a claude.ai subscription. Every other setup is only tested automatically, and most of its features are experimental. Codex, Cursor and Kiro rely on third-party parts that can change without notice. Pull requests are welcome, sign-in methods and platforms too, with an end-to-end test (as in `tests/e2e/test_agents_e2e.py`) and the platforms you tried ([Contributing](contributing.md)).

| | Status | Tested on |
|---|---|---|
| Claude Code in VS Code | Supported | WSL, Ubuntu, macOS (colima): every feature, on every [platform](platforms.md) |
| Codex | Experimental | CLI: WSL, Ubuntu. Extension: VS Code on WSL, Ubuntu; Cursor and Kiro on WSL |
| Cursor | Experimental | WSL: works. Ubuntu, macOS: works, but the window can stay open at stop |
| Kiro | Experimental | With Open Remote - SSH 0.4.0 or later. WSL: works. Ubuntu, macOS: works, but the window can stay open at stop |
| Both agents together | Experimental | WSL (CLIs) |

Known limits: Codex's hosted tools (web search) run at OpenAI and reach the journal only through the transcript, and a new Codex release can change its configuration or hooks (check your first session's journal after an update). Cursor's marketplace can lack an extension or lag behind. A Kiro update that changes its remote server can break the attach.

## Claude Code

Extension `anthropic.claude-code`; state in `~/.claude`, kept per workspace; sign-in shared by all workspaces ([Agent sign-in](sign-in.md)). `agent_cli: true` adds the `claude` CLI.

## Codex

Extension `openai.chatgpt`; state in `~/.codex` (`CODEX_HOME`), kept per workspace; sign in with ChatGPT, an API key or Bedrock ([Agent sign-in](sign-in.md)). `agent_cli: true` adds the `codex` CLI.

Codex runs in **full access mode**: its own sandbox cannot run in the locked-down container, so the container is its sandbox. `workspace-write` is refused; read-only works.

## VS Code and Cursor

Both open the session as a dev container with their Dev Containers extension: `ms-vscode-remote.remote-containers` (VS Code) or `anysphere.remote-containers` (Cursor, offered when you install "Dev Containers"). `code` or `cursor` must be on the `PATH`.

**The window at stop** is closed by the *Cactus session window* extension. Outside WSL the Cursor window can stay open: on Ubuntu, Cursor 3 asks *Close this window?* (**Close**, or *Don't ask again*). Cursor also recreates the container as its window closes; it cannot start, and the stop removes it seconds later. Close Cursor before you stop, and [keep it from reopening](platforms.md#keep-the-editor-from-reopening-a-finished-session).

## Kiro

Kiro cannot open dev containers, so Cactus starts the container with the Dev Containers CLI and installs Kiro's server and extensions from Open VSX. Kiro connects with **Open Remote - SSH** to the host `cactus-<workspace hash>` through `docker exec`: no SSH port opens.

**Before the first session** (`./install.sh --ide kiro` does all three):

- [Open Remote - SSH](https://open-vsx.org/extension/jeanp413/open-remote-ssh) 0.4.0 or later: `kiro --install-extension jeanp413.open-remote-ssh --force`. Earlier releases lack a security fix; Cactus warns at start.
- `npm install -g @devcontainers/cli` (needs Node.js); otherwise Cactus runs a pinned release through `npx`.
- `kiro` on the `PATH`. On macOS: **Shell Command: Install 'kiro' command in PATH** in Kiro's command palette.

**Your SSH config.** The first session adds `Include cactus.conf` at the top of `~/.ssh/config` (on WSL, the Windows one) and writes `~/.ssh/cactus.conf`, one `Host cactus-????????????` entry using Cactus's own key, `~/.cactus/ssh/id_ed25519`, without agent forwarding. Do not name your own hosts `cactus-` plus 12 characters: Cactus's entry comes first. To undo, remove both. Kiro's `remote.SSH.configFile` is not used.

**Trust the remote host.** Kiro asks because an extension in the container can act on your machine (open a local terminal, say). Answer **Trust and Connect** (tick *Always trust* to be asked once per workspace). With **Don't Connect** nothing starts in the container: no agent, no window closing, and Kiro's own sign-in waits forever.

**Ports**: none is forwarded on its own, as in VS Code sessions; use Kiro's *Ports* view. Kiro gets VS Code's editor settings.

## Both agents in one session

```yaml
agent: [claude-code, codex]      # the first one is the primary agent: it is listed first
```

Each agent has its own extension, home, login and managed configuration; the report merges their chats in time order. Policies, `cactus-perm`, the allowlist, `agent_cli` (one image, both CLIs) and `auth: bedrock` (one agent profile) are shared.

## The editor's own AI

With Cursor or Kiro, a session installs **no agent** (and no Live Preview) unless you choose one. `agent: none` installs no agent with VS Code either, but Live Preview stays. A chosen agent works next to the editor's AI, recorded separately. The editor's AI gets the session's rules and the journal's hooks in read-only files:

| | Kiro | Cursor |
|---|---|---|
| Rules (`ask_access`, `cactus-perm`) | Global steering, `~/.kiro/steering/cactus.md`, always included | Its `sessionStart` hook's additional context |
| Journal hooks | `~/.kiro/hooks/cactus.json` (`UserPromptSubmit`, `PreToolUse`) | `/etc/cursor/hooks.json` (`beforeSubmitPrompt`, `preToolUse`) |
| Status | Checked in the end-to-end suite | Not yet checked in the Cursor window |

- **Recorded**: prompts and tool calls, not replies: the editor keeps no transcript Cactus can copy ([Chat journal](reports.md#the-chat-journal)).
- **Weaker than an agent's settings**: user and project settings cannot remove these files, but Kiro runs hooks only in a trusted workspace and lets you switch one off. A hook that does not run records nothing; CloudTrail still has the AWS calls.
- **Analyses** run on `analysis.engine`, else the agent in `agent:`, else Claude Code ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

## What each agent is told

The session's rules, including how to ask for more (`ask_access`), go in the vendor's organization-wide configuration, read-only, which user and project settings cannot override:

| | Claude Code | Codex |
|---|---|---|
| Rules | `/etc/claude-code/CLAUDE.md` | `/etc/codex/requirements.toml` (readable copy: `/etc/codex/AGENTS.md`) |
| Journal hooks, Bedrock | `/etc/claude-code/managed-settings.json` | `/etc/codex/requirements.toml` |
| Defaults | | `/etc/codex/config.toml`: full access |

## Limiting the agent's tools

Every tool, MCP ones included, is allowed by default. To allow only some (*Settings › Advanced › allowed_tools*):

```yaml
allowed_tools: [Read, Edit, Write, Glob, Grep, Bash, TodoWrite, "mcp__github__*"]
```

- **Names** are the agent's own, as the report's chat shows them (`Read`, `Bash`, `WebFetch`; MCP: `mcp__<server>__<tool>`). `*` and `?` are wildcards. An empty list allows nothing.
- **Other calls are refused before they run**: the hook hands each call to your machine, which refuses it. The agent reads why, the terminal or Web UI says `Tool call refused (allowed_tools)`, and the report counts them. The agent is told the list.
- **Claude Code starts only the MCP servers listed** (`mcp__github__...` allows `github`), unless an entry like `*` or `mcp__*` could name any. A server name is only a label: the per-call check enforces the list.
- **Codex and the editor's AI** follow it too, with their own names. Only hooked calls are covered; Claude Code and Codex hook every call.

## How it works

Design: [Agents](design/container.md#agents) and [Editors](design/container.md#editors).
