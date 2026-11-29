# Agents and editors

A session runs a coding agent (or two, or none) in the container and opens an editor on it. Everything else works the same whatever you pick.

<!-- cards -->
- 🤖 [Agents](#claude-code): Claude Code (default), Codex, both, or none: the editor's own AI.
- 🖥️ [Editors](#how-the-editor-attaches): VS Code (default), Cursor or Kiro.
- 🧱 [How it attaches](#how-the-editor-attaches): over SSH (default, forwards nothing), or Dev Containers.
- 📋 [Agent instructions](#what-each-agent-is-told): the session's rules and hooks, in files no AI can change.

**In short:** Claude Code in VS Code, attached over SSH, is the default. Choose per user or organization (`agent:`, `ide:`, `attach:`) or per session (`--agent`, `--ide NAME,attach=WAY`, the Web UI's start form, *Customize* in the VS Code extension):

```bash
cactus start ~/my-project --agent codex --ide cursor -p dev=readonly
cactus start ~/my-project --agent claude-code,codex       # both agents in one session
cactus start ~/my-project --ide kiro                       # Kiro's own AI, no agent installed
cactus start ~/my-project --ide kiro --agent claude-code   # Kiro, with Claude Code next to its AI
cactus start ~/my-project --ide attach=dev-container      # VS Code's Dev Containers instead of SSH
```

| | Choices |
|---|---|
| Agent | `claude-code` (default with VS Code) · `codex` · both: `[claude-code, codex]` · `none` (default with Cursor and Kiro): the editor's own AI |
| Editor | `vscode` (default) · `cursor` · `kiro` |
| Attach | `ssh` (default) · `dev-container`: VS Code and Cursor only; forwards your SSH agent and credentials ([below](#how-the-editor-attaches)) |

## Support status

**It works on my machine:** WSL with Ubuntu, VS Code and the Claude Code extension signed in with a claude.ai plan. Every other setup is tested automatically only, and most of it is experimental. Codex, Cursor and Kiro rely on third-party parts that can change without notice. Pull requests are welcome, with an end-to-end test (as in `tests/e2e/test_agents_e2e.py`) and the platforms you tried ([Contributing](contributing.md)).

| | Status | Tested on |
|---|---|---|
| Claude Code in VS Code | Supported | Dev Containers: WSL, Ubuntu, macOS (colima), every feature, every [platform](platforms.md). SSH (default): Ubuntu, WSL; macOS not yet |
| Codex | Experimental | CLI: WSL, Ubuntu. Extension: VS Code on WSL, Ubuntu; Cursor and Kiro on WSL |
| Cursor | Experimental | WSL: SSH and Dev Containers. Ubuntu: SSH. Ubuntu, macOS: the window can stay open at stop |
| Kiro | Experimental | Open Remote - SSH 0.4.0 or later. WSL: works. Ubuntu, macOS: the window can stay open at stop |
| Both agents together | Experimental | WSL (CLIs) |

Known limits: Codex's hosted tools (web search) run at OpenAI and reach the journal only through the transcript; a new Codex release can change its configuration or hooks (check your first session's journal after an update). Cursor's marketplace can lack an extension or lag behind. A Kiro update that changes its remote server can break the attach.

## Claude Code

Extension `anthropic.claude-code`; state in `~/.claude`, kept per workspace; one sign-in for all workspaces ([Agent sign-in](sign-in.md)). `agent_cli: true` adds the `claude` CLI.

## Codex

Extension `openai.chatgpt`; state in `~/.codex` (`CODEX_HOME`), kept per workspace; sign in with ChatGPT, an API key or Bedrock ([Agent sign-in](sign-in.md)). `agent_cli: true` adds the `codex` CLI.

Codex runs in **full access mode**: its own sandbox cannot run in the locked-down container, so the container is its sandbox. `workspace-write` is refused; read-only works.

## How the editor attaches

**Over SSH by default, for every editor.** VS Code and Cursor can use Dev Containers instead (`attach: dev-container`).

| | `ssh` (default) | `dev-container` |
|---|---|---|
| Editors | VS Code, Cursor, Kiro | VS Code, Cursor |
| Extension on your machine | Remote - SSH (`ms-vscode-remote.remote-ssh`, Cursor's `anysphere.remote-ssh`); Kiro: Open Remote - SSH 0.4.0 or later | Dev Containers (`ms-vscode-remote.remote-containers`, `anysphere.remote-containers`) |
| Starts the container | Cactus, with the Dev Containers CLI | The editor |
| Reaches the container from your machine | Nothing: no SSH agent, credentials or display | VS Code: your SSH agent (signing with your SSH keys), git and Docker credentials. Cursor: your SSH agent |

`./install.sh --ide <editor>` installs what SSH needs; add `--attach dev-container` for the other way. The editor's command (`code`, `cursor`, `kiro`) must be on the `PATH`; on macOS, run **Shell Command: Install '…' command in PATH** from its command palette.

### Over SSH

Cactus starts the container and installs the editor's server and the session's extensions; the editor connects to the host `cactus-<workspace hash>` through `docker exec`. No SSH port opens and nothing is forwarded. The container's `devcontainer.json` stays under `~/.cactus`: nothing is written in your workspace.

- **Needs** the editor's SSH extension (Kiro: `kiro --install-extension jeanp413.open-remote-ssh --force`; earlier releases lack a security fix, and Cactus warns), the OpenSSH client, and the Dev Containers CLI (`npm install -g @devcontainers/cli`; without it Cactus runs a pinned release through `npx`).
- **Your SSH config.** The first session adds `Include cactus.conf` at the top of `~/.ssh/config` (on WSL, the Windows one) and writes `~/.ssh/cactus.conf`: one `Host cactus-????????????` entry, Cactus's own key (`~/.cactus/ssh/id_ed25519`; on WSL a copy in `~/.ssh/cactus_ed25519` on Windows, whose OpenSSH refuses keys under `\\wsl.localhost`), no agent, no display. On WSL, when Windows' OpenSSH refuses these files because the Windows profile lets another account open them (`Bad owner or permissions`), Cactus keeps `config`, `cactus.conf` and the key to your account, SYSTEM and Administrators. Do not name your own hosts `cactus-` plus 12 characters: Cactus's entry comes first. To undo, remove both. `remote.SSH.configFile` is not used.
- **The remote platform.** On Windows the SSH extension asks each new host's platform: Cactus adds `"remote.SSH.remotePlatform": {"cactus-*": "linux"}` to VS Code's user settings (Cursor, which takes no `*`: the session's host). It also raises `"remote.SSH.connectTimeout"` to 60 seconds when it is shorter or unset, since the first connection is slow. A settings file with comments is left alone: choose **Linux** when asked, or add the lines yourself.
- **Kiro asks to trust the remote host**, since an extension in the container can act on your machine. Answer **Trust and Connect** (*Always trust*: asked once per workspace). With **Don't Connect** nothing starts: no agent, no window closing, and Kiro's sign-in waits forever.
- **Ports**: none forwarded on its own; use the editor's *Ports* view. The editor gets the session's editor settings.
- **The editor's image.** The first session (and the first after an editor update, a new tools image, other `extensions:`, or a week) builds an image with the editor's server and the session's extensions, in a minute or two. Later sessions open in seconds. If the build fails, Cactus warns and installs them in the container ([why](design/container.md#editors)).
- **`--ide none`** starts the container without an editor, with the agents' CLI; `cactus shell` opens a shell or the agent in it ([Without an editor](cli.md#without-an-editor)). The editor's server and extensions are not installed and no editor image is built, even with the editor on this machine.

### With Dev Containers

The editor builds and starts the container from `.devcontainer/devcontainer.json`. Its Dev Containers extension also forwards, on its own:

- **your SSH agent** (`ssh-agent`, or Windows' OpenSSH agent: the program that holds the SSH keys you unlocked with `ssh-add`): your key files are not copied, but the agent's socket is, so anything in the container can ask it to sign in with your keys (a `git push` over SSH, an `ssh` to a server) while the session runs;
- **VS Code only, your git and Docker credentials**: the container can ask your credential helpers (Git Credential Manager, the macOS keychain, `docker-credential-*`, ECR's included) for any host's token, which outlives the session.

In the container, git signs in only with the [tokens you give it](git.md), never with these. Any other program there can still use them, and a prompt injection can make the agent do it. VS Code cannot turn this off; Cursor turns agent forwarding off with `"dev.containers.enableSSHAgentForwarding": false`.

**Before the editor opens, Cactus lists what they reach** (in the terminal and as a notification, hosts only): the agent's keys (on WSL, Windows' agent too), the git credentials your helpers hold for the well-known git hosts, your remotes and `git.credentials` hosts, and the Docker registries. Then it goes on. To avoid it, attach over SSH, or empty the agent (`ssh-add -D`) and sign out of those helpers during the session.

**Cursor recreates the container** as its window closes; that one cannot start, and the stop removes it seconds later.

### The window at stop

The *Cactus session window* extension closes it. Outside WSL a Cursor or Kiro window can stay open; on Ubuntu, Cursor 3 asks *Close this window?* (**Close**, or *Don't ask again*). Close the editor before you stop, and [keep it from reopening](platforms.md#keep-the-editor-from-reopening-a-finished-session).

## Both agents in one session

```yaml
agent: [claude-code, codex]      # the first is the primary agent
```

Each agent has its own extension, home, login and managed configuration; the report merges their chats in time order. Policies, `cactus-perm`, the allowlist, `agent_cli` (one image, both CLIs) and `auth: bedrock` (one agent profile) are shared.

## The editor's own AI

With Cursor or Kiro, a session installs **no agent** (and no Live Preview) unless you choose one. `agent: none` with VS Code installs no agent either; Live Preview stays. A chosen agent works next to the editor's AI, recorded separately. The editor's AI gets the session's rules, `cactus-perm` and the journal's hooks like an agent ([What each agent is told](#what-each-agent-is-told)).

- **Recorded**: prompts and tool calls, not replies: the editor keeps no transcript Cactus can copy ([Chat journal](reports.md#the-chat-journal)).
- **Weaker than an agent's settings**: user and project settings cannot remove these files, but Kiro runs hooks only in a trusted workspace and lets you switch one off. A hook that does not run records nothing; CloudTrail still has the AWS calls.
- **Analyses** run on `analysis.engine`, else the agent in `agent:`, else Claude Code ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

## What each agent is told

With `ask_access` (the default), every AI in the session gets the same rules: its profiles and session policies, what it must not do, how to ask for more with `cactus-perm`, the permissions granted so far and the budget. They sit in read-only files that neither the AI nor user and project settings can change ([why](design/container.md#agents)). A grant rewrites them.

| | Claude Code | Codex | Kiro's AI | Cursor's AI |
|---|---|---|---|---|
| Rules | `/etc/claude-code/CLAUDE.md` | `/etc/codex/requirements.toml` (readable copy: `/etc/codex/AGENTS.md`) | Global steering, `~/.kiro/steering/cactus.md`, always included | `/etc/cursor/cactus-session-start.json`, added by its `sessionStart` hook when a chat starts |
| Journal hooks | `/etc/claude-code/managed-settings.json`, and `/etc/claude-code/cactus-settings.json` given at start by `cactus-claude` | `/etc/codex/requirements.toml` | `~/.kiro/hooks/cactus.json` (`UserPromptSubmit`, `PreToolUse`) | `/etc/cursor/hooks.json` (`beforeSubmitPrompt`, `preToolUse`) |
| Other settings | Bedrock: managed settings | `/etc/codex/config.toml`: full access; Bedrock | | |
| Recorded | Prompts, tool calls, the transcript | Prompts, tool calls, the transcript | Prompts and tool calls, not replies | Prompts and tool calls, not replies |
| Checked | Supported ([status](#support-status)) | End-to-end suite | Hooks: end-to-end suite. Steering and `cactus-perm` from Kiro's chat: not yet | Not yet in the Cursor window |

- **Your organization's Claude settings stay.** Signed in with a claude.ai organization that sets its own Claude Code settings, those replace the managed settings file, so Claude Code is always started through `cactus-claude` (the extension's process wrapper, and `claude` in a terminal), which adds the journal's hooks as its start-up settings, merged with the organization's. If the organization allows only its own hooks (`allowManagedHooksOnly`, or `disableAllHooks`), none of the session's run: the session goes on, its transcript still copied, and Cactus warns you as soon as it finds those settings (a notification and a line in the terminal). Prompts and tool calls are then not recorded before they run, and `allowed_tools` is not enforced.
- **A tool call that ran without the hooks is flagged.** Each Claude Code tool call in the transcript is matched with its hook's record: one that ran with none (the organization's settings, or Claude Code started past `cactus-claude`, by its full path or from editor settings changed in the container) raises one warning, and every such call goes to the [analysis](reports.md#the-chat-journal) as evidence. The agent runs code in the container, so this is detected, not prevented.
- **`cactus-perm` is a command in the container** (`/usr/local/bin`), so any AI that runs commands there can ask, the editor's AI included. You answer every request the same way ([Permission requests](permission-requests.md)).
- **Cursor reads the rules when a chat starts**: a chat opened before a grant does not see it in its rules, only in the answer to its request. Start a new chat to give it the current rules.
- **Without AWS** (`-p none`) there are no rules to give: the agents are told the budget, the editor's AI gets the hooks only.

Limiting the agent's tools and MCP servers (`allowed_tools`): [Agent tools](container.md#limiting-the-agents-tools). When the agent reaches its plan's usage limit: [Limits and scheduling](usage-limits.md).

*How it works and why:* [Agents](design/container.md#agents), [Editors](design/container.md#editors) and [Usage limits](design/overview.md#usage-limits).
