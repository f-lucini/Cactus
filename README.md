# Cactus

**C**oding **A**gents **C**loud **T**emporary **U**ser **S**essions.

Cactus runs a coding agent (Claude Code in VS Code; Codex, both agents side by side, Cursor and Kiro are experimental) inside a dev container that holds **temporary, restricted AWS credentials**, decided on your machine and renewed while you work. The agent does real work in your AWS accounts, but only what the session allows; when it needs more, it asks and you decide. Afterwards you can see what it did.

![A developer with one role in one account](docs/images/cactus-developer.png)

## Why

A coding agent with a shell uses the AWS CLI like you do, with whatever credentials it finds, and it is steered by whatever it reads: your code, an issue, a web page, the output of a command. On your own machine that means:

- **Every profile is one flag away.** `~/.aws/config` lists your accounts; `--profile prod` works for the agent as well as for you.
- **An SSO login is more than one profile.** After `aws sso login`, the token cached in `~/.aws/sso/cache` gets credentials for every account and permission set you are assigned (`aws sso list-accounts`, `get-role-credentials`), not only the ones in your config, for as long as your SSO session lasts. An agent that can read that directory potentially holds all of your AWS access.
- **Nobody reviews the commands in bypass or auto mode.** With permission prompts off (Claude Code's bypass permissions, Codex's full access) or decided by a classifier (auto mode), an injected instruction can run `aws iam create-access-key` or delete a stack before you see it. Even with prompts on, an `aws` command is only as safe as the credentials behind it, and approving hundreds of them wears attention down.

What you want instead: an agent that sees only the accounts of the task, with less than your own permissions, that asks when it needs more, and whose actions you can tell apart from yours afterwards.

## How

- **A container.** The agent runs in a hardened dev container with the workspace and the session's own files. Your `~/.aws`, SSO cache, git credentials and Cactus configuration stay on your machine; the container's `~/.aws` holds only the profiles of the session, read-only.
- **A dedicated role.** A session policy can be applied only when a role is assumed, not to your SSO credentials, so each account gets one IAM role, `CactusAgentRole`, whose policy is the **ceiling** of every session. Each session assumes it with a session policy (read-only unless you choose otherwise), and credentials last at most an hour, renewed on the host while the session runs.
- **Requests you answer.** When the agent needs more, `cactus-perm` sends you the exact statements and the reason. You approve for the session or the workspace, edit, or deny; you can take a grant back, or revoke the session, at any time.
- **An identity only agents use.** Every action in CloudTrail is `assumed-role/CactusAgentRole/…`, stamped with your user name as the source identity: the agent's work is attributable, and separate from yours.
- **A record and its analysis.** Every prompt and tool call is copied to your machine before it runs, where the agent cannot rewrite it. If you turn it on, a report compares what you asked for with what CloudTrail shows, and live monitoring alerts you on anomalies while the session runs.

Everything runs locally. In AWS Cactus needs only the role in each account (and, optionally, an Athena table over your organization's trail for reports). How the parts fit together, and why: [Architecture and design](docs/design/overview.md).

What Cactus does not replace: your SCPs, branch protection, and reading the code the agent writes before you run it on your machine. A container is containment, not a virtual machine.

## Is this vibe coded?

The code is written by coding agents, in Cactus sessions. The architecture, the security model and every design decision are human: each change is reviewed against a written design ([PROMPT.md](PROMPT.md): stories, decisions, security invariants), before and after the agent implements it. Behind it: an extensive unit suite, end-to-end scenarios on real containers on every supported platform, documentation kept in step with the code, and security reviews of both the code and the use case (what an agent steered against you could try, and what stops it).

## Features

| Feature | What it gives you |
|---|---|
| [Session policies](docs/session-policies.md) | Per-session, per-profile permissions within the role's ceiling; several accounts at once; a graded [escalation guard](docs/session-policies.md#escalation-guard) |
| [Permission requests](docs/permission-requests.md) | The agent asks, you approve, edit or deny; revoke at any time, in AWS too |
| [Reports and monitoring](docs/reports.md) | What was asked, what was done in AWS, and whether they match; live alerts on anomalies |
| [Chat journal](docs/chat-journal.md) | Every prompt and tool call on your machine before it runs; a rewritten transcript is caught |
| [Network access](docs/egress.md) | Optional allowlist: AWS, the model, and the hosts you list |
| [Git security](docs/git.md) | Pushes with a repository-scoped token; your git credentials stay on the host |
| [Agents and editors](docs/agents-and-editors.md) | Claude Code in VS Code (supported); Codex, Cursor and Kiro (experimental); [sign-in](docs/sign-in.md) with your plan, an API key or Bedrock |
| [Web UI and VS Code](docs/ui.md) | Start sessions, answer requests, read reports, edit settings |
| [Organizations](docs/aws-setup.md) | Roles as StackSets on OUs; shared settings per organization |

## Documentation

1. [Getting started](docs/getting-started.md) · [Setting up AWS](docs/aws-setup.md)
2. Use: [the terminal](docs/cli.md) · [Web UI and VS Code](docs/ui.md)
3. Features: [Session policies](docs/session-policies.md) · [Permission requests](docs/permission-requests.md) · [Reports and monitoring](docs/reports.md) · [Agents and editors](docs/agents-and-editors.md) · [Agent sign-in](docs/sign-in.md) · [Chat journal](docs/chat-journal.md) · [Container tools](docs/container.md) · [Network access](docs/egress.md) · [Git security](docs/git.md)
4. Reference: [Configuration](docs/configuration.md) · [Platforms](docs/platforms.md) · [Container engines](docs/container-engines.md) · [Troubleshooting](docs/troubleshooting.md)
5. Architecture and design: [How Cactus works](docs/design/overview.md) · [The container, agents and editors](docs/design/container.md) · [Platforms and the Web UI](docs/design/platforms.md)

Contributors: [AGENTS.md](AGENTS.md), [Development](docs/development.md), [Contributing with Cactus](docs/contributing.md).

## Getting started

You need Python 3.10+, AWS CLI v2, a Docker-compatible engine with the `docker` CLI (Docker Engine, colima, Podman or Docker Desktop), VS Code with Dev Containers (or Cursor, or Kiro), and an IAM Identity Center profile. Windows (WSL or native), macOS and Linux are tested: [Platforms](docs/platforms.md).

```bash
pip install --user -e .                    # from a checkout of this repository
aws sso login --profile dev
cactus setup -p dev=poweruser              # the role, once per account (or from the AWS console)
cactus start ~/my-project -p dev           # read-only session; the editor opens on the container
```

The full walk-through, with the options for organizations: [Getting started](docs/getting-started.md).

## License

MIT
