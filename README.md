# Cactus

**Coding Agents Cloud Temporary User Sessions.** Run Claude Code or Codex, in VS Code, Cursor or Kiro, inside an isolated container, with short-lived AWS credentials limited to the access the task needs, and a record of everything it did.

![A Cactus session: your computer decides the access and keeps the record; the agent runs in a container with 30-minute credentials scoped down from yours, and reaches only allowed hosts](docs/images/cactus-session.png)

## Why you need it

A coding agent works through a shell, where the AWS CLI can use every credential on your machine: all your profiles and, after an SSO sign-in, every account and role assigned to you. Whatever the agent reads can carry a prompt injection that acts with that access. Even without one, an agent pursuing its goal can make a mistake or take a risky shortcut, such as deleting a resource that is in the way or widening a permission to get past an error, and when commands run without confirmation it happens before you see it. Asking it to stay within limits is not enough: never trust, always verify.

> **Least privilege, enforced:** the agent is technically unable to use AWS permissions the task does not need.

## Permissions and oversight

<!-- cards -->
- 🪪 [Account isolation](docs/session-policies.md#only-the-accounts-you-choose): sessions see only the profiles you name, never other accounts and roles your SSO sign-in gives you.
- 🛡️ [Nothing to deploy](docs/aws-setup.md): your own credentials, scoped down with `sts:GetScopedCredentials`; never more than you can do. Optionally a [cactus role](docs/aws-setup.md#a-cactus-role), for a ceiling set by its owners, revocation of one session and an identity of the agent's own.
- 🔐 [Session policy](docs/session-policies.md#choosing-a-session-policy): each session gets a base session policy, read-only by default, and credentials that rotate every hour.
- ⏱️ [Just-in-time access](docs/permission-requests.md): the agent asks for exact permissions and says why; you approve, edit or deny, and revoke any time.
- 🎯 [Least privilege](docs/permission-requests.md#least-privilege-drafts-with-iam-policy-autopilot): the agent drafts each request with AWS's IAM Policy Autopilot, from the very code it is about to run.
- 🚫 [Escalation guard](docs/session-policies.md#escalation-guard): assuming a role is always denied; where a session could rewrite IAM, Cactus proposes escalation denies.
- 🗑️ [Deleting resources](docs/session-policies.md#deleting-resources): optionally no delete, terminate or purge, or only of what the agent created with the workspace's tag.

![The journal and CloudTrail feed deterministic findings and a sandboxed AI analysis: a report at the end, alerts while it runs](docs/images/cactus-observability.png)

<!-- cards -->
- 📜 [Audit trail](docs/reports.md#the-chat-journal): the session's CloudTrail events, and each prompt and tool call journaled on your host before it runs.
- 🤖 [Intent check](docs/reports.md#what-a-report-contains): what you asked against what was done, to catch unrequested or destructive actions and injections.
- 🚨 [Live alerts](docs/reports.md#live-monitoring): unrequested, destructive or out-of-bounds actions interrupt you as they happen, with a Revoke button.
- 📊 [Session reports](docs/reports.md#getting-a-report): a report at the end, or a review every N minutes; the report also flags AWS best-practice violations.

## Governance

<!-- cards -->
- 💰 [Spend budget](docs/budget.md): a cap on tokens and estimated AWS spend, with an alert or a stop; costly calls are flagged at once.
- 🌐 [Egress allowlist](docs/egress.md): only allowed domains are reachable; AWS endpoints anyone can own, an exfiltration path, are refused.
- 🌿 [Git access](docs/git.md): your identity, per-repository tokens, and clone mode: work returns only as branches you approve.
- 🧰 [Agent tools](docs/container.md): limit the agent's tools and MCP servers, lock installs, and add packages to the tools image.

## Sessions

<!-- cards -->
- ☁️ [Remote on EC2](docs/remote.md): the agent keeps working with your computer off, on your folder or one from a template. *Experimental.*
- 🔁 [Usage limits](docs/usage-limits.md): Cactus resumes the agent when its plan's usage limit resets, and starts sessions at the time you set.
- 📱 [Telegram](docs/telegram.md): notifications, approvals and AWS sign-in, with voice messages and authenticator codes. *Experimental.*
- 🖥️ [UI and terminal](docs/ui.md): start sessions, answer requests and read reports in the browser, your editor or [the terminal](docs/cli.md).

Cactus runs on your machine; in AWS it deploys nothing (your permission set needs `sts:GetScopedCredentials`). It works alongside your organization's guardrails, not instead of them, and does not replace a review of the code the agent writes: [Security invariants](docs/design/overview.md#security-invariants).

## Where to start

<!-- cards -->
- ⌨️ [Getting started](docs/getting-started.md): install and run a first session, in about 10 minutes.
- 🪪 [Setting up AWS](docs/aws-setup.md): what your permissions need, the optional Athena table, scoped credentials and a cactus role compared.
- 🔐 [Session policies](docs/session-policies.md): what a session may do in AWS, how you choose it and how it widens.
- ⚙️ [Configuration](docs/configuration.md): every setting of the configuration file, with its default value.

Also: [Agents and editors](docs/agents-and-editors.md), [Agent sign-in](docs/sign-in.md), [Platforms and container engines](docs/platforms.md) and [Troubleshooting](docs/troubleshooting.md).

In the Web UI, the help assistant at the bottom of the sidebar answers questions from these pages. How it works inside: [Architecture and design](docs/design/overview.md). To contribute: [Development](docs/development.md) and [Contributing](docs/contributing.md). New releases: [Updating](docs/updating.md) (`./install.sh --update` checks the signature and asks first). Found a vulnerability? Report it privately: [SECURITY.md](SECURITY.md).

## Is it vibe coded?

Coding agents write the code; architecture and design reviews are not left to them. Each change starts from a written design and is steered as it is built. Extensive tests and up-to-date design documents make the result reviewable by its behaviour, without reading every line. Every change also gets a security review, with static analysis of the code and its dependencies, checked against the threat model of the container that keeps the agent away from your machine.

## License

[Apache License 2.0](LICENSE).
