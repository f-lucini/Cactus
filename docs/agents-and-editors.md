# Agents and editors

A session runs a coding agent (or two, or none) in the container and opens an editor on it. Pick them per user, per organization or per session. Everything else works the same whatever you pick.

| | Choices | Set with |
|---|---|---|
| Agent | `claude-code` (default with VS Code) · `codex` · both: `[claude-code, codex]` · `none` (default with Cursor and Kiro): only the editor's own AI | `agent:` in the configuration, `--agent`, **Coding agents** in the Web UI (start form and **Settings**), *Customize* in the VS Code extension |
| Editor | `vscode` (default) · `cursor` · `kiro` | `ide:` in the configuration, `--ide`, **Editor** in the Web UI (start form and **Settings**), *Customize* in the VS Code extension |

```bash
cactus start ~/my-project --agent codex --ide cursor -p dev=readonly
cactus start ~/my-project --agent claude-code,codex       # both agents in one session
cactus start ~/my-project --ide kiro                       # Kiro's own AI, no agent installed
cactus start ~/my-project --ide kiro --agent claude-code   # Kiro, with Claude Code next to its AI
```

**Topics**

- [Support status](#support-status)
- [Claude Code](#claude-code)
- [Codex](#codex)
- [VS Code and Cursor](#vs-code-and-cursor)
- [Kiro](#kiro)
- [Both agents in one session](#both-agents-in-one-session)
- [The editor's own AI](#the-editors-own-ai)
- [What each agent is told](#what-each-agent-is-told)
- [Limiting the agent's tools](#limiting-the-agents-tools)
- [How it works](#how-it-works)

## Support status

**Current support status: it works on my machine.** My machine runs WSL with Ubuntu, and VS Code with the Claude Code extension signed in with a claude.ai subscription. Every other setup is only tested automatically, and most of its features are experimental. Found an issue? A pull request is welcome, and so is one that adds a sign-in method or a platform ([Contributing](contributing.md)).

In more detail: **Claude Code in VS Code** has every feature tested automatically on every [platform](platforms.md). **Codex, Cursor and Kiro are experimental**: not every feature is tested on every platform, and they rely on third-party parts that can change without notice.

| | Status | Tested on |
|---|---|---|
| Claude Code in VS Code | Supported | WSL, Ubuntu, macOS (colima): every feature |
| Codex | Experimental | CLI: WSL, Ubuntu. Extension: VS Code on WSL, Ubuntu; Cursor and Kiro on WSL |
| Cursor | Experimental | WSL: works. Ubuntu, macOS: works, but the window can stay open at stop |
| Kiro | Experimental | With Open Remote - SSH 0.4.0 or later. WSL: works. Ubuntu, macOS: works, but the window can stay open at stop |
| Both agents together | Experimental | WSL (CLIs) |

Known limits:

- **Codex**: hosted tools, such as web search, run at OpenAI and reach the journal only through the transcript. A new release can change its configuration or hooks: check the journal of your first session after an update.
- **Cursor**: its marketplace can lack an extension, or lag behind.
- **Kiro**: an update that changes its remote server can break the attach.

Fixes are welcome ([Contributing](contributing.md)), with an end-to-end test (as in `tests/e2e/test_agents_e2e.py`) and the platforms you tried.

## Claude Code

The default agent, with the extension `anthropic.claude-code`. Its state (`~/.claude`) is kept per workspace, and its sign-in is shared by all workspaces ([Agent sign-in](sign-in.md)). `agent_cli: true` adds the `claude` CLI to the tools image.

## Codex

```yaml
agent: codex
```

The extension is `openai.chatgpt`, with its state in `~/.codex` (`CODEX_HOME`), kept per workspace. Sign in with ChatGPT or an API key, or use Amazon Bedrock ([Signing in to Codex](sign-in.md#signing-in-to-codex)). `agent_cli: true` adds the `codex` CLI.

Codex runs in **full access mode**: its own sandbox cannot run in the locked-down container, so the container is the sandbox. The `workspace-write` mode is refused. Read-only mode still works.

## VS Code and Cursor

Both editors open the session as a dev container (a container the editor works in like a local folder), with their Dev Containers extension: `ms-vscode-remote.remote-containers` in VS Code, `anysphere.remote-containers` in Cursor (offered when you install "Dev Containers"). The `code` or `cursor` command must be on the `PATH`. With no agent chosen, a Cursor session runs [the editor's own AI](#the-editors-own-ai).

**The window at stop.** The *Cactus session window* extension closes it. Outside WSL the Cursor window can stay open: on Ubuntu, Cursor 3 first asks *Close this window?* (answer **Close**, or tick *Don't ask again*). Cursor also creates the container again as its window closes; that one cannot start, and the stop removes it a few seconds later. Close the Cursor window before you stop, and [keep it from reopening](platforms.md#keep-the-editor-from-reopening-a-finished-session).

## Kiro

```yaml
ide: kiro
```

Kiro cannot open dev containers. Cactus starts the container with the Dev Containers CLI and installs Kiro's server and extensions from Open VSX (an open extension marketplace). Kiro connects with **Open Remote - SSH** to the host `cactus-<workspace hash>`, through `docker exec`, so no SSH port opens.

Before the first Kiro session (`./install.sh --ide kiro` does all three):

- Install [Open Remote - SSH](https://open-vsx.org/extension/jeanp413/open-remote-ssh) 0.4.0 or later from Kiro's marketplace: `kiro --install-extension jeanp413.open-remote-ssh --force` (`--force` updates an earlier release). Earlier releases lack a security fix: Cactus warns at start when Kiro has one.
- `npm install -g @devcontainers/cli` (needs Node.js). Without it, Cactus runs a pinned release through `npx`.
- `kiro` on the `PATH`, or the session does not start. On macOS, run **Shell Command: Install 'kiro' command in PATH** from Kiro's command palette.

**Your SSH config.** The first session adds `Include cactus.conf` at the top of `~/.ssh/config` (on WSL, the Windows one) and writes `~/.ssh/cactus.conf` with one `Host cactus-????????????` entry. It uses Cactus's own key, `~/.cactus/ssh/id_ed25519`, which only Cactus containers accept, and no agent forwarding. Do not name a host of yours `cactus-` followed by 12 characters: Cactus's entry comes first, so `ssh` to it would reach a local container of that name instead of your server. To undo, remove both. A file set in Kiro's `remote.SSH.configFile` is not used.

**Trust the remote host.** Kiro asks this because an extension in the container can act on your machine, for example open a local terminal. Answer **Trust and Connect**, and tick *Always trust this remote host* to be asked once per workspace. With **Don't Connect**, nothing starts in the container: not the agent, not the extension that closes the window, and not Kiro's own AI, whose sign-in then waits forever.

**Settings and ports.** Kiro gets the same editor settings as VS Code. **No port is forwarded on its own**, as in VS Code's sessions. Forward one by hand from Kiro's *Ports* view.

## Both agents in one session

```yaml
agent: [claude-code, codex]      # the first one is the primary agent: it is listed first
```

Each agent gets its own extension, home, login and managed configuration. The report merges their chats in time order. The rest is shared: policies, `cactus-perm`, the allowlist, `agent_cli: true` (one image with both CLIs) and `auth: bedrock` (both use the agent profile). With `auth: login`, each keeps its own login.

## The editor's own AI

Cursor and Kiro have their own AI, so a session with either installs **no agent** (and no Live Preview) unless you choose one. `agent: none` does the same with VS Code. The editor's AI gets the session's rules and the journal's hooks in read-only files:

| | Kiro | Cursor |
|---|---|---|
| The session's rules (`ask_access`) | Global steering, `~/.kiro/steering/cactus.md`, always included | The additional context of its `sessionStart` hook |
| The journal's hooks (prompts, tool calls) | Global hooks, `~/.kiro/hooks/cactus.json` (`UserPromptSubmit`, `PreToolUse`) | The administrator's hooks file, `/etc/cursor/hooks.json` (`beforeSubmitPrompt`, `preToolUse`) |
| Status | Checked in the end-to-end suite | Not yet checked in the Cursor window |

- **Permission requests** work as with an agent: the rules tell the AI about `cactus-perm`.
- **The journal and the report** hold each prompt and tool call, but not the AI's replies: the editor keeps no transcript Cactus can copy ([Chat journal](reports.md#the-chat-journal)).
- **Weaker than an agent's settings.** User and project settings cannot remove these files. But Kiro runs hooks only in a trusted workspace and lets you switch one off, and a hook that does not run records nothing. The AWS activity is still in CloudTrail.
- **The analyses** run on the CLI that `analysis.engine` names (`claude` or `codex`). If it is not set, they run on the agent in `agent:`, or on Claude Code ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

If you also choose an agent, it works next to the editor's AI, recorded separately.

## What each agent is told

The session's rules, including how to ask for more (`ask_access`), go in each vendor's organization-wide configuration. User and project settings cannot override it, and its files are read-only:

| | Claude Code | Codex |
|---|---|---|
| Rules | `/etc/claude-code/CLAUDE.md` | `/etc/codex/requirements.toml` (readable copy: `/etc/codex/AGENTS.md`) |
| Journal hooks, Bedrock | `/etc/claude-code/managed-settings.json` | `/etc/codex/requirements.toml` |
| Defaults | | `/etc/codex/config.toml`: full access |

## Limiting the agent's tools

By default the agent may call any tool, MCP servers' included. To allow only some, list them in **Settings → Advanced → allowed_tools**, or in the configuration:

```yaml
allowed_tools: [Read, Edit, Write, Glob, Grep, Bash, TodoWrite, "mcp__github__*"]
```

- **Names** are the agent's own, as its hook gives them and the report's chat shows them: Claude Code's `Read`, `Bash`, `WebFetch`; an MCP tool is `mcp__<server>__<tool>`. `*` and `?` match any characters, so `mcp__github__*` is every tool of the `github` server. An empty list allows no tool at all.
- **Any other call is refused before it runs.** The agent's hook hands every tool call to the host, which answers with a refusal instead of letting it go on; the agent reads why, and the terminal or the Web UI says `Tool call refused (allowed_tools)`. The agent is told the list, and the report counts the refusals.
- **Claude Code also starts only the MCP servers the list names** (`mcp__github__...` allows the server `github`), unless an entry such as `*` or `mcp__*` could name any of them. A server's name is only a label, so this is a convenience; the check of each call is what enforces the list.
- It applies to Codex and to the editor's own AI the same way, with their own tool names. A tool the agent runs without a hook is not covered: Claude Code and Codex hand every call to the hook.

## How it works

[Agents](design/container.md#agents), in [Architecture and design](design/overview.md).
