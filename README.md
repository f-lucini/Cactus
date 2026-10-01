## What is Cactus?

**Cactus** stands for **C**oding **A**gents **C**loud **T**emporary **U**ser **S**essions: an environment that runs a coding agent, such as Claude Code or Codex, directly inside your IDE (VS Code, Cursor or Kiro), within an isolated dev container with temporary, rotated and restricted AWS credentials. You start a session on a project folder, the editor opens on the container, and the agent works there with only the AWS access you chose for that session.

![A developer with one role in one account](docs/images/cactus-developer.png)

## Why do you need it?

A coding agent works through a shell, where the AWS CLI can use every credential your machine holds: all your profiles and, after an SSO sign-in, every account and role assigned to you. What the agent does is steered by what it reads, and any text can carry a prompt injection that acts with your full access, before you see it when commands run without confirmation. Asking the agent to stay within limits is not enough, since another instruction can override that. Following least privilege, the agent must be technically unable to authenticate to AWS with permissions the task does not need.

## How does it work?

| 🧱 **Isolated** | 🔐 **Restricted** | 🪪 **Dedicated role** |
|---|---|---|
| The agent works in a container that sees only the project and the session's AWS credentials, not your AWS configuration or your SSO login. | A session policy you choose, read-only by default, narrows each session. Its credentials last at most an hour and are rotated automatically. | In each account the agent uses a role of its own, because IAM Identity Center does not support session policies. The role also gives the agent its own identity for audit. |

| 🙋 **Asked, not assumed** | 🔍 **Accountable** | 💰 **Budgeted** |
|---|---|---|
| When the agent needs more, it asks for the exact permissions and says why. You approve, change or deny, and can take them back at any time. | CloudTrail shows the agent's AWS actions under its role, and every prompt and command is recorded on your machine before it runs. Optionally, a model compares what you asked for with what happened, at the end of the session or while it runs. | Optionally, a limit per session on the agent's tokens and the estimated AWS spend: over it you are alerted, or the session is stopped. |

Cactus runs on your machine; in AWS it needs only the role. It does not replace your organization's guardrails or a review of the code the agent writes.

## Is this vibe coded?

The code is implemented by coding agents, but architectural choices and design reviews are not left to them. Each change starts from a written design and is steered as it is built, not accepted as it comes. Extensive tests and up-to-date architecture documentation then make the result reviewable by its behaviour and design, without reading every line of code, so what is wrong or missing is found and improved. Every change also gets a security review, with standard static analysis of both the code and its dependencies. Agents then check the implementation and the threat model of a container that keeps the agent isolated from your machine.

## Documentation

1. [Getting started](docs/getting-started.md): install, deploy the role, run a first session.
2. [Setting up AWS](docs/aws-setup.md): one account or a whole organization, from the command line or the AWS console.
3. [Using the terminal](docs/cli.md), or [the Web UI and VS Code](docs/ui.md).
4. [Session policies](docs/session-policies.md) and [permission requests](docs/permission-requests.md): what a session may do, and how the agent asks for more.
5. [Reports and monitoring](docs/reports.md): what a session did; [Session budget](docs/budget.md): a limit on its tokens and AWS spend.
6. Reference: [Configuration](docs/configuration.md) · [Platforms](docs/platforms.md) · [Troubleshooting](docs/troubleshooting.md).

In the Web UI, the help assistant at the bottom of the sidebar answers questions about Cactus from these pages. How it works inside: [Architecture and design](docs/design/overview.md). Contributors: [Development](docs/development.md) and [Contributing with Cactus](docs/contributing.md).

## License

MIT
