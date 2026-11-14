# Agent tools and container

Every session runs in a hardened container from a **tools image**, built once on your machine. Choose what the agent may call and what the container holds.

<!-- cards -->
- 🧰 [Agent tools](#limiting-the-agents-tools): only the tools and MCP servers you list.
- 🚫 [Lock installs](#locking-installs): MCP servers, hooks, plugins and extensions only through cactus.
- 📦 [The tools image](#what-is-in-the-container): AWS CLI, Terraform, git, Python, the agent; built once, reused.
- 📦 [Extensions](#extensions-and-ubuntu-packages): add yours, or leave a built-in one out.
- 📁 [Read-only folders](#read-only-folders): other repositories or docs the agent may read, never change.
- 🛡️ [Hardened](#security): no `sudo`, no Docker socket, read-only configuration.

**In short:** `allowed_tools:` limits the agent's tools; `lock_installs: true` keeps the session from adding MCP servers, hooks, plugins and extensions, `mcp_servers:` gives it yours; `extensions:` and `tools:` add editor extensions and Ubuntu packages. For one session: `-w ext=…,tool=…` ([syntax](cli.md#options)).

## Limiting the agent's tools

Every tool, MCP ones included, is allowed by default. To allow only some (*Guardrails › Agent's tools*):

```yaml
allowed_tools: [Read, Edit, Write, Glob, Grep, Bash, TodoWrite, "mcp__github__*"]
```

- **Names** are the agent's own, as the report's chat shows them (`Read`, `Bash`; MCP: `mcp__<server>__<tool>`). `*` and `?` are wildcards; an empty list allows nothing.
- **Other calls are refused before they run**, by your machine: the agent reads why, you see `Tool call refused (allowed_tools)`, the report counts them. The agent is told the list.
- **MCP servers**: Claude Code starts only those listed, unless `*` or `mcp__*` could name any; the per-call check enforces the list either way. With [`mcp_only`](session-policies.md#aws-through-mcp-only), `mcp__aws-mcp__*` is always on the list.
- **Codex and the editor's AI** follow it with their own names. Claude Code and Codex hook every call.

## Locking installs

Off by default, an agent can add to itself: an MCP server (`claude mcp add`, `.mcp.json`), a hook, a plugin, an editor extension. With the lock, only cactus adds them, from the config:

```yaml
lock_installs: true
mcp_servers:
  github:
    url: https://api.githubcopilot.com/mcp/
  files:
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "/workspaces"]
    env: {LOG_LEVEL: info}
```

For one session: `-s lock_installs=true`, or the start panel's **Container** in the Web UI.

| | Blocked with the lock |
|---|---|
| Claude Code | MCP servers but `mcp_servers` (its managed MCP file; claude.ai connectors too), hooks but cactus's, plugin marketplaces, plugins synced from the claude.ai account |
| Codex | MCP servers but `mcp_servers` (allowlist by command and arguments, or URL), hooks but cactus's, plugins |
| Kiro | Its user MCP file, read-only, holds `mcp_servers`; a workspace's `.kiro/settings/mcp.json` still adds its own |
| Cursor | Every MCP call (its `beforeMCPExecution` hook refuses it); `mcp_servers` does not reach it |
| Editor extensions | Installing or updating one inside the session (over SSH, the default: the editor server's extensions folder is read-only); `extensions:` adds them. Not with `attach: dev-container`, whose extension installs them itself |

- **`mcp_servers`**: a `command` with `args` and `env`, or a `url`. Claude Code then runs only these, lock or not (its managed MCP file is exclusive); Codex adds them to its own unless locked. They are written in the container, readable by the agent: **no secrets** in `env`.
- **Still possible**: `pip install` and `npm install` into the home, scripts the agent writes, skills and instructions it writes in its home (the [git review](git.md#protecting-your-machines-git) reports them). Only the [network allowlist](egress.md) limits downloads.

## What is in the container

| Tool | Source |
|---|---|
| Base image | Microsoft's devcontainers image |
| AWS CLI v2 | The official installer, GPG-checked |
| Terraform | HashiCorp's signed APT repository |
| git, curl, Python 3, pip, `sshd` | Ubuntu (`sshd` only for the editor's [SSH attach](agents-and-editors.md#over-ssh), not as a service) |
| IAM Policy Autopilot | A pinned release, for least-privilege [permission requests](permission-requests.md) |
| The agent's CLI (`claude`, `codex`) | Only with `agent_cli: true` |
| Extensions | The agent's, Live Preview (VS Code), *Cactus session window* (closes the window at stop), yours |
| The editor's server | Over SSH, in an image of the editor's on top of this one, with the extensions ([how](agents-and-editors.md#over-ssh)) |
| `cactus-record` | The [journal](reports.md#the-chat-journal)'s hook, mounted read-only |

It runs as `vscode`, without `sudo`; `pip install` works under `~/.local` until the container is recreated; put what every session needs in the image.

## Extensions and Ubuntu packages

```yaml
extensions: [hashicorp.terraform, ms-python.python]
tools: [jq, ripgrep, postgresql-client]
```

- **Ids** as `code --list-extensions` lists them (Cursor: its marketplace; Kiro: Open VSX). Each package set gets its own image, built once (a few minutes).
- **Where**: *Local › Configure*, the start panel's **Container**, or a per-project `--config`.
- **Leave out a built-in one** with `-`: `-ms-vscode.live-server`, `-aws-cli`, `-terraform` (Web UI: ✕ on its chip, ↺ to restore). The agents' extensions go with the [agents](agents-and-editors.md). git and Python always stay: git access and IAM Policy Autopilot need them.
- **Other tools**: add them as root into `/usr/local/bin`, pinned and verifiable, to [src/devcontainer-image/Dockerfile](../src/devcontainer-image/Dockerfile); the next session rebuilds the image.

## Read-only folders

A session works on one workspace; the agent can also read other folders you name, for instance a shared library or a design document next to the project:

```yaml
read_only_folders: [~/work/shared-lib, ~/work/specs]
```

- **Where**: in the container at `/read-only/<name>` (`shared-lib`, `specs`; a second folder of the same name gets `-2`), and the agent is told so. For one session: `-s read_only_folders=[~/work/shared-lib]`, or the start panel's **Container › Read-only folders**.
- **Read-only**: a write there fails. Nothing the agent does there can run on your machine later (no git hook, no git config), so they need no review and no lock, and other sessions may use them too. To change them, start a session on them.
- **Refused**, as a workspace would be: your home, its parents, a Windows user's home seen from WSL, anything under `~/.aws`, `~/.ssh`, `~/.cactus`, `~/.config` and the like, cactus's own folder, and the workspace itself or folders around it. A symbolic link is judged where it leads.
- **The agent reads all of it**: leave out folders with secrets (`.env` files, keys). With the [network allowlist](egress.md) on, what it reads still cannot leave but to the hosts you allowed.
- **In a remote session** a copy of each goes with the folder, as the folder goes (its `.gitignore` applied, likely secrets and files over 50 MB left out, listed in *Check what is sent*), and is mounted read-only on the instance; it never comes back, and a [continued](remote.md#continuing-a-session-on-its-instance) run keeps it as it was sent.
- On macOS with colima, the folders must be under your home, as the workspace.

## Rebuilding the image

It rebuilds when its Dockerfile changes. To update a tool or the agent's CLI anyway: `docker rmi` the `cactus-devcontainer*` images and start a session (with Dev Containers, also **Rebuild Container**). The editor's image (`…-vscode`, `…-cursor`, `…-kiro`) rebuilds on its own after an editor update or a new tools image, and weekly for its extensions.

## Security

- **Hardened**: capabilities dropped but the few the start needs, no new privileges, no `sudo`, Docker socket, gpg-agent or display; its configuration is out of its reach (over SSH it stays under `~/.cactus`, and the workspace gets no `.devcontainer/`; with Dev Containers, `.devcontainer/` is read-only).
- **What you add runs with the session's access**, and extensions can ask your editor for your accounts ([Git security](git.md#security)).
- **The lock is the agents' own policy**: each enforces it in its managed settings, read-only in the container; what an agent does not check (Kiro's workspace MCP file, Cursor's servers) is listed above.
- **`allowed_tools` covers hooked calls only**: the editor's own AI has weaker hooks ([The editor's own AI](agents-and-editors.md#the-editors-own-ai)).

## How it works

The host writes the container's configuration, read-only inside. Design: [The container](design/container.md#the-container).
