# Agent tools and container

Every session runs in a hardened container from a **tools image**, built once on your machine. Choose what the agent may call and what the container holds.

<!-- cards -->
- 🧰 [Limit the agent's tools](#limiting-the-agents-tools): only the tools and MCP servers you list.
- 📦 [The tools image](#what-is-in-the-container): AWS CLI, Terraform, git, Python, the agent; built once, reused.
- 📦 [Extensions and packages](#extensions-and-ubuntu-packages): add yours, or leave a built-in one out.
- 🛡️ [Hardened](#security): no `sudo`, no Docker socket, read-only configuration.

**In short:** `allowed_tools:` limits the agent's tools; `extensions:` and `tools:` add editor extensions and Ubuntu packages. For one session: `-w ext=…,tool=…` ([syntax](cli.md#options)).

## Limiting the agent's tools

Every tool, MCP ones included, is allowed by default. To allow only some (*Guardrails › Agent's tools*):

```yaml
allowed_tools: [Read, Edit, Write, Glob, Grep, Bash, TodoWrite, "mcp__github__*"]
```

- **Names** are the agent's own, as the report's chat shows them (`Read`, `Bash`; MCP: `mcp__<server>__<tool>`). `*` and `?` are wildcards; an empty list allows nothing.
- **Other calls are refused before they run**, by your machine: the agent reads why, you see `Tool call refused (allowed_tools)`, the report counts them. The agent is told the list.
- **MCP servers**: Claude Code starts only those listed, unless `*` or `mcp__*` could name any; the per-call check enforces the list either way.
- **Codex and the editor's AI** follow it with their own names. Claude Code and Codex hook every call.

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
| `cactus-record` | The [journal](reports.md#the-chat-journal)'s hook, mounted read-only |

It runs as `vscode`, without `sudo`; `pip install` works under `~/.local` until the container is recreated; put what every session needs in the image.

## Extensions and Ubuntu packages

```yaml
extensions: [hashicorp.terraform, ms-python.python]
tools: [jq, ripgrep, postgresql-client]
```

- **Ids** as `code --list-extensions` lists them (Cursor: its marketplace; Kiro: Open VSX). Each package set gets its own image, built once (a few minutes).
- **Where**: *Local › Configure*, *Launch options › Container*, or a per-project `--config`.
- **Leave out a built-in one** with `-`: `-ms-vscode.live-server`, `-aws-cli`, `-terraform` (Web UI: ✕ on its chip, ↺ to restore). The agents' extensions go with the [agents](agents-and-editors.md). git and Python always stay: git access and IAM Policy Autopilot need them.
- **Other tools**: add them as root into `/usr/local/bin`, pinned and verifiable, to [src/devcontainer-image/Dockerfile](../src/devcontainer-image/Dockerfile); the next session rebuilds the image.

## Rebuilding the image

It rebuilds when its Dockerfile changes. To update a tool or the agent's CLI anyway: `docker rmi` the `cactus-devcontainer*` images and start a session (with Dev Containers, also **Rebuild Container**).

## Security

- **Hardened**: capabilities dropped but the few the start needs, no new privileges, no `sudo`, Docker socket, gpg-agent or display; `.devcontainer/` is read-only.
- **What you add runs with the session's access**, and extensions can ask your editor for your accounts ([Git security](git.md#security)).
- **`allowed_tools` covers hooked calls only**: the editor's own AI has weaker hooks ([The editor's own AI](agents-and-editors.md#the-editors-own-ai)).

## How it works

The host writes the container's configuration, read-only inside. Design: [The container](design/container.md#the-container).
