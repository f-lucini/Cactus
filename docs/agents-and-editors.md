# Agents and editors

A session runs one coding agent in the container, and opens one editor on it. Both are a choice per user, per organization or per session; everything else (credentials, policies, permission requests, reports) works the same whichever you pick.

| | Choices | Set with |
|---|---|---|
| Agent | `claude-code` (default): Claude Code · `codex`: OpenAI Codex | `agent:` in the configuration, `--agent`, the Web UI's Advanced |
| Editor | `vscode` (default): VS Code · `cursor`: Cursor · `kiro`: Kiro | `ide:` in the configuration, `--ide`, the Web UI's Advanced |

```bash
cactus start ~/my-project --agent codex --ide cursor -p dev=readonly
```

**Topics**

- [Claude Code](#claude-code)
- [Codex](#codex)
- [VS Code and Cursor](#vs-code-and-cursor)
- [Kiro](#kiro)
- [What each agent is told](#what-each-agent-is-told)
- [Design notes](#design-notes)

## Claude Code

The default. The Claude Code extension (`anthropic.claude-code`) is installed in every container; its state (`~/.claude`) is kept per workspace between sessions, and its sign-in is shared between workspaces ([Agent sign-in](sign-in.md)). `agent_cli: true` also bakes the `claude` CLI into the tools image.

## Codex

```yaml
agent: codex
```

The Codex extension (`openai.chatgpt`) is installed instead, with its state in `~/.codex` (`CODEX_HOME`), kept per workspace. Sign in with ChatGPT or an API key, or use Amazon Bedrock: see [Agent sign-in](sign-in.md#signing-in-to-codex). `agent_cli: true` bakes the `codex` CLI into the image; `codex login --device-auth` in the container's terminal is then the easiest way to sign in.

Codex runs in **full access mode** in the container. Codex's own sandbox needs user namespaces (bubblewrap) or Landlock, which the container, with every capability dropped and no new privileges, does not allow: commands would simply fail. The container is the sandbox, as it is for Claude Code. The modes that cannot work there (`workspace-write`) are refused by the managed configuration; read-only stays available.

The analyses (reports, request reviews, monitoring) run on Claude in the sandbox or on Amazon Nova, whatever the agent: in Codex sessions give them a token (`~/.cactus/analyzer-token`) or use `analysis.engine: bedrock` ([The analysis login](sign-in.md#the-analysis-login)).

## VS Code and Cursor

Both attach with their own Dev Containers extension, which builds and starts the container from the `.devcontainer/devcontainer.json` Cactus writes:

- **VS Code** with Microsoft's Dev Containers extension (`ms-vscode-remote.remote-containers`).
- **Cursor** with Anysphere's Dev Containers extension (`anysphere.remote-containers`), which Cursor offers when you install "Dev Containers". On WSL, Cursor resolves the container inside WSL, where Docker runs. Cursor's extensions come from its own marketplace, which carries the Claude Code and Codex extensions.

Cactus opens the editor on the container directly (`code --folder-uri …`, `cursor --folder-uri …`); the `code` or `cursor` command must be on the `PATH`. Both editors forward the gpg-agent and X11 sockets into the containers they start; Cactus blocks both in every session ([Container tools](container.md)).

Cursor's own AI features run in the Cursor application on your machine, not in the container: their chat is not part of the session's journal or report. Use the agent's extension for work you want Cactus to record.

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
- Make sure the `kiro` command is on the `PATH`.

The first Kiro session adds, at the top of your SSH config (`~/.ssh/config`; on WSL the Windows one, which Kiro reads), the line `Include cactus.conf`, and writes `~/.ssh/cactus.conf` with one `Host cactus-????????????` entry (`cactus-` and a 12-character workspace hash; do not name a host of yours `cactus-…`): the `docker exec` connection, Cactus's own key (`~/.cactus/ssh/id_ed25519`, made once, accepted only by Cactus containers), no agent forwarding. Remove both to undo it.

When Kiro connects it asks whether you trust the remote host: an extension running in a remote can ask the editor for local actions, such as opening a local terminal. The same holds for any editor attached to a container; see [Security overview](../README.md#security-overview).

## What each agent is told

The session's rules, its policies and how to ask for more (`ask_access`) reach each agent the way its vendor provides for organization-wide configuration, which the user's and the project's settings cannot override; the files are read-only in the container:

| | Claude Code | Codex |
|---|---|---|
| Instructions | `/etc/claude-code/CLAUDE.md` | `additional_developer_instructions` in `/etc/codex/requirements.toml` (a readable copy: `/etc/codex/AGENTS.md`) |
| Hooks that record every prompt and tool call ([Chat journal](chat-journal.md)) | `/etc/claude-code/managed-settings.json` | `/etc/codex/requirements.toml` |
| Bedrock | `env` in `managed-settings.json` | `model_provider` and `model_providers.amazon-bedrock` in `requirements.toml` |
| Defaults | | `/etc/codex/config.toml`: full access |

## Design notes

- **One record per agent and per editor.** What Cactus needs to know about an agent (its extension, its state directory, its managed directory, its transcripts, its sign-in) and about an editor (its command, how it attaches, its server's directory) is a record in `src/agents.py` and `src/launcher.py`; nothing on the AWS side depends on them.
- **Why not DevPod for Kiro.** DevPod also starts dev containers and reaches them over SSH, but it has had no stable release since March 2025 and no change since November 2025, and it forwards your git credentials and SSH agent into the container by default. The Dev Containers CLI and Open Remote - SSH are maintained, and `sshd` over `docker exec` needs no listener at all.
- **Why the container is Codex's sandbox.** Both of Codex's Linux sandboxes (bubblewrap, and the older Landlock one) fail in a container without capabilities; giving the container what they need would weaken it for everything else.
