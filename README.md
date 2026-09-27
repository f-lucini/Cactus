# Cactus

**C**oding **A**gents **C**loud **T**emporary **U**ser **S**essions.

Cactus runs a coding agent, Claude Code in VS Code (Codex, both agents side by side, Cursor and Kiro are experimental), inside a dev container that holds **temporary, restricted AWS credentials**, decided on your machine and renewed while you work. The agent can do real work in your AWS accounts, but only what the session allows; when it needs more, it asks you, and you decide. After the session, you can see what it did.

![A developer with one role in one account](docs/images/cactus-developer.png)

## What is Cactus?

When you give a coding agent a shell and AWS credentials, it acts with whatever those credentials allow, steered by whatever it reads: your code, a web page, the output of a command. Cactus puts a boundary around that:

- **Temporary credentials.** Each session assumes an IAM role with AWS STS. Credentials last at most one hour, are renewed automatically while the session runs, and are deleted when it stops.
- **Restricted by a session policy.** Every session gets a session policy per AWS profile, `ReadOnlyAccess` unless you choose otherwise, within a ceiling set once on the role. You pick the policy per session: read-only today, power user tomorrow.
- **You approve anything more.** When the agent needs a permission it does not have, it sends you a request. You see exactly what it asks for and why, and you approve it for the session, approve it for the workspace, edit it, or deny it.
- **Traceable.** Every session is recorded: which role and policies it had, every credential it received, every request and answer, and the chat itself, copied to your machine as it happens where the agent cannot rewrite it. An activity report compares what you asked the agent to do with what AWS CloudTrail shows it did.
- **Contained.** The agent runs in a hardened container with only the workspace and its own session files. Your AWS configuration, your SSO login and your git credentials stay on your machine.

Everything runs locally. In AWS, Cactus only needs an IAM role in each account the agent works in (and, optionally, an Athena table over your organization's trail for reports). `cactus setup` deploys both.

## How it works

```
your machine                                             dev container (Claude Code, Codex, or both)
───────────────────────────────────────────              ─────────────────────────────────────────
aws sso login
cactus start ~/my-project
  ├─ per AWS profile: sts:AssumeRole with a session policy
  ├─ credentials, renewed every ~40 min ─────────────────▶ ~/.aws (read-only, session profiles only)
  ├─ session instructions for the agent ──────────────────▶ managed CLAUDE.md / Codex requirements (read-only)
  ├─ permission requests ◀──────────────────────────────── cactus-perm request …
  │    you answer on the terminal or in the Web UI ───────▶ cactus-perm wait …
  ├─ chat journal ◀─────────────────────────────────────── every prompt and tool call, before it runs
  └─ stop: credentials deleted, container removed

cactus report <session>   what the session did, from CloudTrail and the chat
```

You work in your editor as usual; the agent works in the container. The terminal (or the Web UI) that started the session is where you answer the agent's requests. How the parts fit together, and why: [Architecture and design](docs/design/overview.md).

## Features

| Feature | What it gives you | Guide |
|---|---|---|
| Session policies | Per-session, per-profile permissions within a fixed ceiling; several accounts at once | [Session policies](docs/session-policies.md) |
| Escalation guard | Graded denies against privilege escalation, raised automatically for broad sessions | [Session policies](docs/session-policies.md#escalation-guard) |
| Permission requests | The agent asks, you approve, edit or deny; revoke at any time | [Permission requests](docs/permission-requests.md) |
| Activity reports | What was asked, what was done in AWS, and whether they match | [Reports and monitoring](docs/reports.md) |
| Live monitoring | A running session is reviewed every few minutes; you are alerted only on anomalies | [Reports and monitoring](docs/reports.md#live-monitoring) |
| Network allowlist | The container reaches only AWS, the model, and the hosts you list | [Network access](docs/egress.md) |
| Git security | Pushes with a dedicated, repository-scoped token; your own git credentials and VS Code account stay on the host | [Git security](docs/git.md) |
| Agents and editors | Claude Code in VS Code, supported and tested with every feature; Codex (alone or next to Claude Code), Cursor and Kiro, experimental | [Agents and editors](docs/agents-and-editors.md#support-status) |
| Agent sign-in | Your claude.ai or ChatGPT plan, an API key, or Amazon Bedrock in your own account | [Agent sign-in](docs/sign-in.md) |
| Chat journal | Every prompt and tool call on your machine before it runs; a transcript changed afterwards is caught | [Chat journal](docs/chat-journal.md) |
| Web UI and VS Code extension | Start sessions, answer requests, read reports, edit settings | [Web UI and VS Code](docs/ui.md) |
| Organizations | Roles deployed as StackSets on OUs; shared settings per organization | [Setting up AWS](docs/aws-setup.md) |

## Security overview

Cactus is designed around one assumption: **the agent may be steered by something it reads**, so every control has to hold even if the agent itself turns against you.

- **Least privilege by default.** Sessions start read-only. Wider access is a deliberate choice, per session or per request, and never exceeds the role's ceiling. The role can never assume other roles, so a session cannot escape its policy.
- **Decisions stay on your machine.** Policies are resolved and applied on the host. The container can only *ask*; the tool shows every request in full, with warnings for risky patterns, and never approves anything on its own.
- **Short-lived, revocable access.** Credentials expire within an hour. You can take back a grant or revoke the whole session at any time, and the credentials issued before are denied in AWS too.
- **Nothing of yours in the container.** Your `~/.aws`, SSO tokens, the Cactus configuration and your git credentials are never mounted or copied in. The container cannot change its own configuration or the git hooks and config that your machine would run.
- **Attributable activity.** Each session has its own identity in CloudTrail; who ran it comes from what AWS recorded, not from a name the session chose.
- **A record the agent cannot rewrite.** The chat is copied to your machine as it grows, and each tool call runs only once its record is there; the reports read that copy.
- **Analysis you opt into.** Reports and monitoring send session data to a model only when you enable them, in a locked-down, tool-less sandbox that treats the session data as untrusted.

What Cactus does not replace: your organization's SCPs, branch protection on your repositories, and a review of the code the agent writes before you run it on your machine. A container is containment, not a virtual machine.

## Requirements

- Python 3.10 or later, a Docker-compatible container engine with the `docker` CLI (Docker Engine, colima, Podman or Docker Desktop), AWS CLI v2, and an editor: VS Code with the Dev Containers extension, Cursor with its Dev Containers extension, or Kiro with Open Remote - SSH and the Dev Containers CLI (Node.js).
- An IAM Identity Center (SSO) profile that can assume the Cactus role.
- Platforms: Windows, from a WSL shell or natively from PowerShell (tested on Windows Server 2025 with Podman), macOS (tested on macOS 26 with colima; Docker Desktop works too) and Linux (tested on Ubuntu 24.04 LTS). See [Platforms](docs/platforms.md) and [Container engines](docs/container-engines.md).

## Documentation

1. [Getting started](docs/getting-started.md): install, deploy the role, run a first session.
2. [Setting up AWS](docs/aws-setup.md): roles for one account or a whole organization, and the Athena table.
3. [Using the terminal](docs/cli.md): commands, options and the configuration file.
4. [Web UI and VS Code](docs/ui.md): install and use the graphical front ends.
5. Features: [Session policies](docs/session-policies.md) · [Permission requests](docs/permission-requests.md) · [Reports and monitoring](docs/reports.md) · [Agents and editors](docs/agents-and-editors.md) · [Agent sign-in](docs/sign-in.md) · [Chat journal](docs/chat-journal.md) · [Container tools](docs/container.md) · [Network access](docs/egress.md) · [Git security](docs/git.md)
6. Reference: [Configuration](docs/configuration.md) · [Platforms](docs/platforms.md) · [Container engines](docs/container-engines.md) · [Troubleshooting](docs/troubleshooting.md)
7. Architecture and design, how it works inside: [How Cactus works](docs/design/overview.md) · [AWS access](docs/design/aws-access.md) · [The container](docs/design/container.md) · [Agents and editors](docs/design/agents-and-editors.md) · [The journal and the analyses](docs/design/journal-and-analysis.md) · [Platforms and engines](docs/design/platforms.md) · [Web UI and API](docs/design/web-ui.md)

Contributors: see [AGENTS.md](AGENTS.md), [Development](docs/development.md) and [Contributing with Cactus](docs/contributing.md).

## License

MIT
