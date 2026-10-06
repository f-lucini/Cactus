# Cactus

**Coding Agents Cloud Temporary User Sessions.** Run a coding agent, Claude Code or Codex, in VS Code, Cursor or Kiro, inside an isolated dev container, with short-lived AWS credentials limited to the access you chose for that session.

![A developer with one role in one account](docs/images/cactus-developer.png)

## Why you need it

A coding agent works through a shell, where the AWS CLI can use every credential your machine holds: all your profiles and, after an SSO sign-in, every account and role assigned to you. Anything the agent reads can carry a prompt injection that acts with that access, before you see it when commands run without confirmation. Asking the agent to stay within limits does not hold, since another instruction can override it.

> **Least privilege, enforced:** the agent is technically unable to use AWS permissions the task does not need.

## How it works

<!-- cards -->
- 🧱 **Isolated**: the agent works in a container that sees only the project and the session's credentials, never your AWS configuration or SSO login.
- 🔐 **Restricted**: each session gets a policy you choose, read-only by default. Its credentials last an hour at most and rotate on their own.
- 🙋 **Granted on request**: when the agent needs more, it asks for the exact permissions and says why. You approve, edit or deny, and can take them back.
- 🌐 **Fenced in**: optionally, a network allowlist: the container reaches AWS, the model, package registries and your own hosts, and every other connection is refused and logged: far fewer places where a prompt injection could send your data.
- 🔍 **Accountable**: in each account the agent assumes a dedicated role, so CloudTrail shows what it did under an identity of its own, stamped with your user name. Every prompt and command is recorded on your machine before it runs; optionally, a model compares what you asked for with what happened.
- 💰 **Budgeted**: optionally, a limit per session on the agent's tokens and the estimated AWS spend, with an alert or an automatic stop.

Cactus runs on your machine; in AWS it needs only the role. It does not replace your organization's guardrails or a review of the code the agent writes.

## Where to start

<!-- cards -->
- [Getting started](docs/getting-started.md): install (`./install.sh` checks and installs the prerequisites), deploy the role, run a first session.
- [Setting up AWS](docs/aws-setup.md): one account or a whole organization.
- [Using the terminal](docs/cli.md): every command and option, or [the Web UI and VS Code](docs/ui.md).
- [Session policies](docs/session-policies.md): what a session may do, and [how the agent asks for more](docs/permission-requests.md).
- [Reports and monitoring](docs/reports.md): what a session did, live alerts and the budget.
- [Configuration](docs/configuration.md): every setting, then [Platforms](docs/platforms.md) and [Troubleshooting](docs/troubleshooting.md).

In the Web UI, the help assistant at the bottom of the sidebar answers questions about Cactus from these pages. How it works inside: [Architecture and design](docs/design/overview.md). To contribute: [Development](docs/development.md) and [Contributing](docs/contributing.md).

## Is this vibe coded?

The agents type; a human argues with them. Coding agents write the code; architectural choices and design reviews are not left to them. Each change starts from a written design and is steered as it is built, not accepted as it comes. Extensive tests and up-to-date architecture documentation make the result reviewable by its behaviour and design, without reading every line, so what is wrong or missing is found and fixed. Every change also gets a security review, with static analysis of the code and its dependencies, and agents check the implementation against the threat model of the container that keeps the agent isolated from your machine.

## License

MIT
