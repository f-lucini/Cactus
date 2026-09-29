# Agents and editors

A session runs a coding agent in the container (or two, or none) and opens one editor on it. Pick them per user, per organization or per session; credentials, policies, permission requests and reports work the same whichever you pick.

| | Choices | Set with |
|---|---|---|
| Agent | `claude-code` (the default with VS Code) · `codex` · both: `[claude-code, codex]` · `none` (the default with Cursor and Kiro): the editor's own AI only | `agent:` in the configuration, `--agent`, **Coding agents** in the Web UI's start form and **Settings**, *Customize* in the VS Code extension |
| Editor | `vscode` (default) · `cursor` · `kiro` | `ide:` in the configuration, `--ide`, **Editor** in the Web UI's start form and **Settings**, *Customize* in the VS Code extension |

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

**Claude Code in VS Code is supported**: every feature is tested with it on every [platform](platforms.md), in the unit and end-to-end suites. **Codex, Cursor and Kiro are experimental**: covered by tests, but not every feature on every platform, and they depend on third-party pieces that change without notice.

| | Status | Tested on |
|---|---|---|
| Claude Code in VS Code | Supported | WSL, Ubuntu, Windows (Podman), macOS (colima): every feature |
| Codex | Experimental | The CLI with a scripted model (end-to-end suite) on WSL, Ubuntu and Windows; the extension in VS Code (WSL, Ubuntu, Windows), Cursor and Kiro (WSL) |
| Cursor | Experimental | WSL: attaches, installs the agent's extension, closes at stop. Ubuntu and Windows (unattended, not signed in to Cursor): attaches; the window stayed open at stop |
| Kiro | Experimental | Open Remote - SSH 0.3.1 on WSL, Ubuntu and Windows: attaches, installs the agent's extension; the window closes at stop on WSL, and stayed open elsewhere in unattended runs |
| Both agents together | Experimental | Both CLIs with scripted models (end-to-end suite) on WSL; both logins adopted from the host |

What to expect from the experimental ones:

- **Codex** runs in full access mode ([Codex](#codex)). Its hosted tools (web search) run at OpenAI and reach the journal only through the transcript. A new release can change its configuration or hooks: check the journal of your first session after an update.
- **Cursor** takes extensions from its own marketplace, where one can lag behind (the Codex extension did by a week) or be missing. The hooks for its own AI are not yet checked in the Cursor window, and outside WSL the window can stay open at stop ([VS Code and Cursor](#vs-code-and-cursor)).
- **Kiro** attaches over SSH. A Kiro update that changes its remote server can stop the attach.

Fixes are welcome: see [Development](development.md) and [Contributing](contributing.md). A change to an agent or an editor should come with its end-to-end test (as in `tests/e2e/test_agents_e2e.py`) and say on which platforms it was tried.

## Claude Code

The default. The extension (`anthropic.claude-code`) is installed in every container; its state (`~/.claude`) is kept per workspace, its sign-in shared between workspaces ([Agent sign-in](sign-in.md)). `agent_cli: true` also bakes the `claude` CLI into the tools image.

## Codex

```yaml
agent: codex
```

The Codex extension (`openai.chatgpt`) is installed instead, with its state in `~/.codex` (`CODEX_HOME`), kept per workspace. Sign in with ChatGPT or an API key, or use Amazon Bedrock ([Signing in to Codex](sign-in.md#signing-in-to-codex)). `agent_cli: true` bakes the `codex` CLI into the image.

Codex runs in **full access mode**: its own sandbox needs user namespaces (bubblewrap) or Landlock, which the container (every capability dropped, no new privileges) does not allow. The container is the sandbox, as for Claude Code. `workspace-write` is refused; read-only stays available. The analyses follow the session's agents ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

## VS Code and Cursor

Both attach with their own Dev Containers extension, from the `.devcontainer/devcontainer.json` Cactus writes: Microsoft's (`ms-vscode-remote.remote-containers`) in VS Code, Anysphere's (`anysphere.remote-containers`, offered when you install "Dev Containers") in Cursor. Cactus opens the editor on the container directly (`code --folder-uri …`, `cursor --folder-uri …`), so the command must be on the `PATH`. On WSL, Cursor resolves the container inside WSL. Both editors forward the gpg-agent and X11 sockets into their containers; Cactus blocks both ([Container tools](container.md)).

Cursor's marketplace carries the Claude Code and Codex extensions; with no agent chosen, a Cursor session runs [the editor's own AI](#the-editors-own-ai).

**The window at stop.** The *Cactus session window* extension closes it from inside the container; on WSL Cactus also closes it from Windows. In Cursor the extension runs only once Cursor's extension host does (Cursor may ask you to sign in first). In unattended runs on Ubuntu and Windows the Cursor window stayed open, and Cursor tried to create the container again; that container cannot start, and the next session's stop removes it (or `docker rm` it). Close the Cursor window before you stop, and [keep it from reopening](platforms.md#keep-the-editor-from-reopening-a-finished-session).

## Kiro

```yaml
ide: kiro
```

Kiro has no Dev Containers support, so Cactus starts the container with the **Dev Containers CLI** (`devcontainer up`, same `devcontainer.json`), installs **Kiro's remote server** for your Kiro version and the session's extensions from Open VSX, and Kiro attaches with **Open Remote - SSH** through an SSH host `cactus-<workspace hash>` whose connection is `sshd` over `docker exec`: no daemon and no port, on your machine or in the container.

Before the first Kiro session:

- `kiro --install-extension jeanp413.open-remote-ssh` (Open Remote - SSH, MIT, from Open VSX).
- `npm install -g @devcontainers/cli` (needs Node.js; without it Cactus runs a pinned release through `npx`).
- `kiro` on the `PATH`, or the session does not start. On macOS: **Shell Command: Install 'kiro' command in PATH** from Kiro's command palette.

**Your SSH config.** The first session adds `Include cactus.conf` at the top of `~/.ssh/config` (on WSL the Windows one, which Kiro reads) and writes `~/.ssh/cactus.conf` with one `Host cactus-????????????` entry: the `docker exec` connection, Cactus's own key (`~/.cactus/ssh/id_ed25519`, accepted only by Cactus containers), no agent forwarding. Do not name a host of yours `cactus-…`; remove both to undo. A file set in Kiro's `remote.SSH.configFile` is not used.

**Trust the remote host.** Kiro asks whether you trust the remote host, since an extension there can ask the editor for local actions such as opening a local terminal (true of any editor attached to a container). Answer **Trust and Connect** (tick *Always trust this remote host* to be asked once per workspace). With **Don't Connect** nothing starts in the container: not the agent, not the extension that closes the window at stop, not Kiro's own AI, whose sign-in then waits forever.

**Settings and ports.** Kiro gets the same editor settings as VS Code, and the container's environment reaches its server and everything it starts. **No port is forwarded on its own**: forward one by hand from Kiro's *Ports* view.

## Both agents in one session

```yaml
agent: [claude-code, codex]      # the first is the primary one: it is listed first
```

Each agent gets its extension, home, login and managed configuration, with the same session rules; the journal records both, and the report merges their chats in time order. Everything else is shared: policies, `cactus-perm`, the allowlist (both agents' sign-in hosts), `agent_cli: true` (an image with both CLIs, built once), `auth: bedrock` (both use the agent profile). With `auth: login` each keeps its own login. The combination is experimental.

## The editor's own AI

Cursor and Kiro bring their own AI, so a session with either installs **no agent** unless you choose one (`agent: none` says it explicitly, with VS Code too), and no agent extension or Live Preview. The editor's AI gets the session's rules and the journal's hooks through the editor's own mechanism, in files read-only in the container:

| | Kiro | Cursor |
|---|---|---|
| The session's rules (`ask_access`) | Global steering, `~/.kiro/steering/cactus.md`, always included | The additional context of its `sessionStart` hook |
| The journal's hooks (prompts, tool calls) | Global hooks, `~/.kiro/hooks/cactus.json` (`UserPromptSubmit`, `PreToolUse`) | The administrator's hooks file, `/etc/cursor/hooks.json` (`beforeSubmitPrompt`, `preToolUse`) |
| Status | Checked in the end-to-end suite | Not yet checked in the Cursor window |

- **Permission requests** work as with an agent: the rules tell it about `cactus-perm`.
- **The journal and the report** hold each prompt and tool call, recorded on the host before it runs, but not the AI's replies: the editor keeps no transcript Cactus can copy ([Chat journal](chat-journal.md)).
- **Weaker than an agent's managed settings.** User and project settings cannot remove these files, but Kiro runs its hooks only in a trusted workspace and lets you switch one off. A hook that does not run records nothing; the AWS activity is still in CloudTrail.
- **The analyses** run on the CLI `analysis.engine` names (`claude` or `codex`); with none set, on the agent the configuration names (`agent:`, Claude Code when it names none) ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

With an agent chosen as well, both work side by side, each recorded apart.

## What each agent is told

The session's rules, its policies and how to ask for more (`ask_access`) reach each agent through its vendor's organization-wide configuration, which user and project settings cannot override, in files read-only in the container:

| | Claude Code | Codex |
|---|---|---|
| Instructions | `/etc/claude-code/CLAUDE.md` | `additional_developer_instructions` in `/etc/codex/requirements.toml` (a readable copy: `/etc/codex/AGENTS.md`) |
| Journal hooks ([Chat journal](chat-journal.md)) | `/etc/claude-code/managed-settings.json` | `/etc/codex/requirements.toml` |
| Bedrock | `env` in `managed-settings.json` | `model_provider` and `model_providers.amazon-bedrock` in `requirements.toml` |
| Defaults | | `/etc/codex/config.toml`: full access |

## How it works

[Agents](design/container.md#agents), in [Architecture and design](design/overview.md).
