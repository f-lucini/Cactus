# Cactus

**C**oding **A**gents **C**loud **T**emporary **U**ser **S**essions

Cactus runs a coding agent (like Claude Code or Codex) in an IDE (VS Code, Cursor or Kiro) inside a dev container that holds temporary, restricted AWS credentials.

![A developer with one role in one account](docs/images/cactus-developer.png)

## Why

A coding agent works through a shell, and in a shell it can use the AWS CLI with whatever credentials your machine holds. That is usually far more than the task needs: every profile in your configuration and, after an SSO sign-in, every account and permission set assigned to you. What the agent does with that access is steered by what it reads, including text nobody has checked, such as a dependency's README or a web page. When commands run without confirmation, as in bypass or auto modes, an instruction planted in that text acts with your full access before you see it.

Cactus gives the agent its own, narrower access for each session, and keeps a record of how it was used.

## How

- **Isolated.** The agent works in a container that sees the project and the session's credentials, and nothing else of your machine: not your AWS configuration, your SSO login or your git credentials.
- **Restricted.** In each account the agent uses a dedicated role. Each session narrows it further with a policy you choose, read-only by default, and its credentials expire within the hour.
- **Asked, not assumed.** When the agent needs more, it sends you a request with the exact permissions and the reason. You approve, change or deny it, and can take it back at any time.
- **Accountable.** The dedicated role gives the agent an identity of its own in CloudTrail, separate from yours, and every prompt and command is recorded on your machine before it runs. Optionally, a model compares what you asked for with what happened in AWS, after the session or while it runs.

Cactus runs on your machine; in AWS it needs only the role. It does not replace your organization's guardrails or a review of the code the agent writes.

## Is this vibe coded?

The code is implemented by coding agents, but architectural choices and design reviews are made by people only. Agents are good at carrying out a well-defined change, less so at deciding what the software should be and how its parts fit together: that stays with people, who steer each change instead of accepting whatever comes out. Extensive tests and a documented architecture make this work: they let a person review what the agents built at the level of behaviour and design, spot what is wrong or missing, and improve it without reading every line. The time no longer spent writing code goes into design, testing and review. In addition, a security review of the code is always done, together with one of the use case: how Cactus could be turned against its user.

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
