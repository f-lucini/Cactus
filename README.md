# Cactus

## What

Cactus stands for **C**oding **A**gents **C**loud **T**emporary **U**ser **S**essions: an environment that runs a coding agent, such as Claude Code or Codex, directly inside your IDE (VS Code, Cursor or Kiro), within an isolated dev container with temporary, rotated and restricted AWS credentials. You start a session on a project folder, the editor opens on the container, and the agent works there with only the AWS access you chose for that session.

## Why

A coding agent works through a shell, and in a shell it can use the AWS CLI with whatever credentials your machine holds. That is usually far more than the task needs: every profile you have and, after an SSO sign-in, every account and role assigned to you. What the agent does is steered by what it reads, and any text it reads can carry instructions nobody checked: a prompt injection. When commands run without confirmation, such an instruction acts with your full access before you see it.

Asking the agent to stay within limits is not enough, because an instruction can be overridden by another one. The limit has to be technical, following least privilege: the agent must be unable to authenticate to AWS with any permission the task does not need.

Cactus gives the agent its own, narrower access for each session, and keeps a record of how it was used.

## How

![A developer with one role in one account](docs/images/cactus-developer.png)

- **Isolated.** The agent works in a container that sees the project and the session's AWS credentials, and nothing else of your machine: not your AWS configuration, not your SSO login.
- **Restricted.** Each session narrows the agent's access with a session policy you choose, read-only by default. Its credentials last at most an hour and are rotated automatically. IAM Identity Center hands out a permission set's credentials as they are, with no way to pass a session policy, while AWS accepts one when a role is assumed. So each account gets a dedicated role, which Cactus assumes for the agent from your sign-in. That role also gives the agent an identity of its own, so its actions can be audited apart from yours.
- **Asked, not assumed.** When the agent needs more, it sends you a request with the exact permissions and the reason. You approve, change or deny it, and can take it back at any time.
- **Accountable.** CloudTrail records the agent's AWS actions under its own role, and every prompt and command is recorded on your machine before it runs. Optionally, a model compares what you asked for with what happened in AWS, after the session or while it runs.

Cactus runs on your machine; in AWS it needs only the role. It does not replace your organization's guardrails or a review of the code the agent writes.

## Is this vibe coded?

The code is implemented by coding agents, but architectural choices and design reviews are not left to them. Each change starts from a written design and is steered as it is built, not accepted as it comes. Extensive tests and up-to-date architecture documentation then make the result reviewable by its behaviour and design, without reading every line, so what is wrong or missing is found and improved. In addition, every change gets a security review, with standard static analysis and with agents that check both the implementation and the threat model of this use case: a container that must keep the agent isolated from your machine.

## Documentation

1. [Getting started](docs/getting-started.md): install, deploy the role, run a first session.
2. [Setting up AWS](docs/aws-setup.md): one account or a whole organization, from the command line or the AWS console.
3. [Using the terminal](docs/cli.md), or [the Web UI and VS Code](docs/ui.md).
4. [Session policies](docs/session-policies.md) and [permission requests](docs/permission-requests.md): what a session may do, and how the agent asks for more.
5. [Reports and monitoring](docs/reports.md): what a session did.
6. Reference: [Configuration](docs/configuration.md) · [Platforms](docs/platforms.md) · [Troubleshooting](docs/troubleshooting.md).

How it works inside: [Architecture and design](docs/design/overview.md). Contributors: [Development](docs/development.md) and [Contributing with Cactus](docs/contributing.md).

## License

MIT
