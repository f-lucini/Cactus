# Agents and editors

A session runs a coding agent (or two, or none) in the container and opens an editor on it; the rest works the same whatever you pick.

**In short:** Claude Code in VS Code, attached over SSH, is the default. Pick others per user or organization (`agent:`, `ide:`, `attach:`), per session (`--agent`, `--ide`, `--attach`, the Web UI's start form, *Customize* in the VS Code extension):

```bash
cactus start ~/my-project --agent codex --ide cursor -p dev=readonly
cactus start ~/my-project --agent claude-code,codex       # both agents in one session
cactus start ~/my-project --ide kiro                       # Kiro's own AI, no agent installed
cactus start ~/my-project --ide kiro --agent claude-code   # Kiro, with Claude Code next to its AI
cactus start ~/my-project --attach dev-container           # VS Code's Dev Containers instead of SSH
```

| | Choices |
|---|---|
| Agent | `claude-code` (default with VS Code) · `codex` · both: `[claude-code, codex]` · `none` (default with Cursor and Kiro): only the editor's own AI |
| Editor | `vscode` (default) · `cursor` · `kiro` |
| Attach | `ssh` (default) · `dev-container`: VS Code and Cursor only, and it forwards your SSH agent and credentials ([below](#how-the-editor-attaches)) |

## Support status

**Current support status: it works on my machine.** My machine runs WSL with Ubuntu, and VS Code with the Claude Code extension signed in with a claude.ai subscription. Every other setup is only tested automatically, and most of its features are experimental. Codex, Cursor and Kiro rely on third-party parts that can change without notice. Pull requests are welcome, sign-in methods and platforms too, with an end-to-end test (as in `tests/e2e/test_agents_e2e.py`) and the platforms you tried ([Contributing](contributing.md)).

| | Status | Tested on |
|---|---|---|
| Claude Code in VS Code | Supported | With Dev Containers: WSL, Ubuntu, macOS (colima), every feature, on every [platform](platforms.md). Over SSH (the default): Ubuntu, WSL; macOS not yet |
| Codex | Experimental | CLI: WSL, Ubuntu. Extension: VS Code on WSL, Ubuntu; Cursor and Kiro on WSL |
| Cursor | Experimental | WSL: works, over SSH and with Dev Containers. Ubuntu: works over SSH. Ubuntu, macOS: the window can stay open at stop |
| Kiro | Experimental | With Open Remote - SSH 0.4.0 or later. WSL: works. Ubuntu, macOS: works, but the window can stay open at stop |
| Both agents together | Experimental | WSL (CLIs) |

Known limits: Codex's hosted tools (web search) run at OpenAI and reach the journal only through the transcript, and a new Codex release can change its configuration or hooks (check your first session's journal after an update). Cursor's marketplace can lack an extension or lag behind. A Kiro update that changes its remote server can break the attach.

## Claude Code

Extension `anthropic.claude-code`; state in `~/.claude`, kept per workspace; sign-in shared by all workspaces ([Agent sign-in](sign-in.md)). `agent_cli: true` adds the `claude` CLI.

## Codex

Extension `openai.chatgpt`; state in `~/.codex` (`CODEX_HOME`), kept per workspace; sign in with ChatGPT, an API key or Bedrock ([Agent sign-in](sign-in.md)). `agent_cli: true` adds the `codex` CLI.

Codex runs in **full access mode**: its own sandbox cannot run in the locked-down container, so the container is its sandbox. `workspace-write` is refused; read-only works.

## How the editor attaches

**Over SSH, by default, for every editor.** VS Code and Cursor can use their Dev Containers extension instead (`attach: dev-container`, `--attach dev-container`), which hands the container your SSH agent and credentials.

| | `ssh` (default) | `dev-container` |
|---|---|---|
| Editors | VS Code, Cursor, Kiro | VS Code, Cursor |
| Extension on your machine | Remote - SSH (`ms-vscode-remote.remote-ssh`, Cursor's `anysphere.remote-ssh`); Kiro: Open Remote - SSH 0.4.0 or later | Dev Containers (`ms-vscode-remote.remote-containers`, `anysphere.remote-containers`) |
| Starts the container | Cactus, with the Dev Containers CLI | The editor |
| Reaches the container from your machine | Nothing: no SSH agent, no credentials, no display | VS Code: your SSH agent, git and Docker credentials. Cursor: your SSH agent |

`./install.sh --ide <editor>` installs what SSH needs; add `--attach dev-container` for the other way. The editor's command (`code`, `cursor`, `kiro`) must be on the `PATH`; on macOS, run **Shell Command: Install '…' command in PATH** from its command palette.

### Over SSH

Cactus starts the container, installs the editor's server and the session's extensions in it, and the editor connects to the host `cactus-<workspace hash>` through `docker exec`. No SSH port opens, on your machine or in the container, and nothing is forwarded either way: Cactus's SSH entry and the container's SSH server both refuse it.

- **Needs** the editor's SSH extension (Kiro's: `kiro --install-extension jeanp413.open-remote-ssh --force`; earlier releases lack a security fix, Cactus warns at start), the OpenSSH client, and the Dev Containers CLI: `npm install -g @devcontainers/cli` (Node.js), else Cactus runs a pinned release through `npx`.
- **Your SSH config.** The first session adds `Include cactus.conf` at the top of `~/.ssh/config` (on WSL, the Windows one) and writes `~/.ssh/cactus.conf`: one `Host cactus-????????????` entry, Cactus's own key (`~/.cactus/ssh/id_ed25519`; on WSL a copy, `~/.ssh/cactus_ed25519` on Windows, since Windows' OpenSSH refuses keys under `\\wsl.localhost`), no agent, no display. Do not name your own hosts `cactus-` plus 12 characters: Cactus's entry comes first. To undo, remove them. The editors' `remote.SSH.configFile` is not used.
- **On Windows, VS Code asks for the remote host's platform** the first time it opens a workspace: choose **Linux**; it remembers it for that workspace. To never be asked, add `"remote.SSH.remotePlatform": {"cactus-*": "linux"}` to VS Code's user settings. Cursor may ask too, once per workspace (it takes no `*`).
- **Kiro asks to trust the remote host**, because an extension in the container can act on your machine (open a local terminal, say). Answer **Trust and Connect** (tick *Always trust* to be asked once per workspace). With **Don't Connect** nothing starts in the container: no agent, no window closing, and Kiro's own sign-in waits forever.
- **Ports**: none is forwarded on its own; use the editor's *Ports* view. The editor gets the session's editor settings.
- **`--no-ide`** starts the container all the same. Without the editor on this machine, its server and extensions are not installed.

### With Dev Containers

The editor builds and starts the container from `.devcontainer/devcontainer.json`. Its Dev Containers extension also forwards, on its own:

- **your SSH agent**: anything in the container can sign in with your keys (GitHub, your servers) while the session runs;
- **VS Code only, your git and Docker credentials**: the container can ask your credential helpers (Git Credential Manager, the macOS keychain, `docker-credential-*`, ECR's included) for any host's token. Tokens outlive the session.

Git in the container never uses them, but any other program can, and a prompt injection can make the agent do it. VS Code has no setting that turns this off; Cursor turns its agent forwarding off with `"dev.containers.enableSSHAgentForwarding": false` in its settings.

**Before the editor opens, Cactus says what they reach on your machine**: the agent's keys (on WSL, Windows' agent too), the git credentials your helpers hold for github.com, gitlab.com, bitbucket.org, dev.azure.com, your repository's remotes and `git.credentials` hosts, and the Docker registries. It says so in the terminal and as a notification (hosts only), then goes on. To avoid it, use SSH, or empty the agent (`ssh-add -D`) and sign out of those helpers while the session runs.

**Cursor recreates the container** as its window closes; it cannot start, and the stop removes it seconds later.

### The window at stop

The *Cactus session window* extension closes it. Outside WSL a Cursor or Kiro window can stay open: on Ubuntu, Cursor 3 asks *Close this window?* (**Close**, or *Don't ask again*). Close the editor before you stop, and [keep it from reopening](platforms.md#keep-the-editor-from-reopening-a-finished-session).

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

Every tool, MCP ones included, is allowed by default. To allow only some (*Guardrails › Agent's tools*):

```yaml
allowed_tools: [Read, Edit, Write, Glob, Grep, Bash, TodoWrite, "mcp__github__*"]
```

- **Names** are the agent's own, as the report's chat shows them (`Read`, `Bash`, `WebFetch`; MCP: `mcp__<server>__<tool>`). `*` and `?` are wildcards. An empty list allows nothing.
- **Other calls are refused before they run**: the hook hands each call to your machine, which refuses it. The agent reads why, the terminal or Web UI says `Tool call refused (allowed_tools)`, and the report counts them. The agent is told the list.
- **Claude Code starts only the MCP servers listed** (`mcp__github__...` allows `github`), unless an entry like `*` or `mcp__*` could name any. A server name is only a label: the per-call check enforces the list.
- **Codex and the editor's AI** follow it too, with their own names. Only hooked calls are covered; Claude Code and Codex hook every call.

## When the agent reaches its usage limit

Claude Code and Codex signed in to a plan (claude.ai, ChatGPT) stop at the plan's usage limit and say when it resets. Cactus sees it in the [journal](reports.md#the-chat-journal)'s copy of the chat and **always tells you**, then offers to **resume the agent when the limit resets** (two minutes after):

| Where | What you answer |
|---|---|
| Web UI | The banner: *Resume at 16:52*, *Other time…*, *Not now*. Later: the session's details, *Usage limit* |
| VS Code | The notification: *Resume at 16:52*, *Resume at…* (`18:30`, `+2h`, `now`) |
| The session's terminal | Enter (yes), a time (`18:30`, `+2h`), or `n` |
| Any terminal | `cactus resume ~/proj` (when the limit resets), `--at 18:30`, `--at now`, `--cancel` ([Using the terminal](cli.md#resuming-after-a-usage-limit)) |
| Your phone | A notification with `channel.notify`; *Resume* buttons under `/sessions` with [phone commands](telegram.md#commands-in-your-cactus-chat) |

With `resume.local: true` (*Schedule*, in the bar or *Configure*) the resume is set for that time without asking; you can still move or cancel it in the same places.

```yaml
resume:
  local: false          # true: local sessions resume by themselves when the limit resets
  remote: true          # remote sessions wait on their instance and resume
  permissions: edits    # what the resumed agent may do: edits, or all
  # message: "Carry on with the task where you left off."
```

### What is supported

The editor does not matter for an agent of cactus's: Claude Code and Codex are covered in VS Code, Cursor and Kiro alike. What differs is the AI that works.

| The AI that works | Locally: told | Locally: resumed | Remotely: told | Remotely: resumed | Remote *Continue*, now or scheduled |
|---|---|---|---|---|---|
| Claude Code, signed in to a plan (claude.ai) | Yes | Yes, at the reset or a time you choose | Yes, in the chat | Yes: waits on the instance, within `remote.max_hours` | Yes |
| Codex, signed in to a plan (ChatGPT) | Yes | Yes | Yes | Yes | Yes |
| Claude Code or Codex on Bedrock or an API key | No plan limit to reach | — | No plan limit | — | Yes |
| Cursor's own AI (no agent), in the editor | No: nothing tells cactus | No | — | — | — |
| Cursor's CLI (no agent), in the container's terminal | Only when a resume finds it still at its limit | Yes, at a time you set: its latest conversation (`--continue`) | Yes: its CLI says it | Only with `/resume`, once you add credits; by itself when the reset falls within the session | Yes |
| Kiro's own AI (no agent), in the editor | No: nothing tells cactus | No | — | — | — |
| Kiro's CLI (no agent), in the container's terminal | As Cursor's CLI, with its reset day | Yes, at a time you set (`--resume`) | Yes, with its reset day | As Cursor's | Yes |

- **Two agents in one local session** (`agent: [claude-code, codex]`): each one's limit is told and resumed on its own. A remote session runs one agent.
- **Cursor's and Kiro's own AI in the editor:** their hooks say a turn ended in an error, never why, and their chat is not in the container, so cactus cannot tell a limit from another error. Their plans count credits by the month: check them in the editor.
- **Their CLIs in the container's terminal** (you installed `cursor-agent` or `kiro-cli` there and signed in): cactus cannot see the limit either, but you can tell it when to go on. `cactus resume ~/proj --at 18:30`, *Resume its CLI at…* in the session's details, or `/resume L1 18:30` in your [cactus chat](telegram.md#commands-in-your-cactus-chat): at that time the CLI carries its latest conversation on with `resume.message`, with `resume.permissions` (`edits`: read and write tools; `all`: every tool). Still at its limit then, you are told, in its words.
- **Remote *Continue*** does not depend on the limit at all: any remote session whose run ended carries on its conversation on its instance ([Continuing a session on its instance](remote.md#continuing-a-session-on-its-instance)).

### When the resume runs

**At that time** the session runs the agent's CLI in its container, in the same conversation (`claude -p --resume`, `codex exec resume`), with `resume.message` as the instruction. Open the conversation in the editor to see the turn.

- **The agent's CLI** in the container: the one `agent_cli: true` installs, else the one the agent's extension brings, once the editor has opened on the container. With neither, the resume says so and does nothing.
- **What it may do** with nobody at the editor (`resume.permissions`): `edits` (default), file edits and `cactus-perm`, other tools refused; `all`, every tool. Codex runs as it always does in the container.
- **You carried on first?** If the conversation goes on in the editor before that time, the resume is cancelled.
- **No reset time said:** it is offered half an hour later. **Not reset yet** at that time: you are told again.
- **The computer must be on** and the session running. A computer asleep at that time resumes the agent when it wakes.
- **Not covered:** see [What is supported](#what-is-supported).

A remote session waits for the reset on its instance: [Remote sessions](remote.md#when-the-agent-reaches-its-usage-limit).

## How it works

Design: [Agents](design/container.md#agents), [Editors](design/container.md#editors) and [Usage limits](design/overview.md#usage-limits).
