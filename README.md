# Cactus

**Coding Agents Cloud Temporary User Sessions.** Run Claude Code or Codex, in VS Code, Cursor or Kiro, inside an isolated dev container, with short-lived AWS credentials limited to the access the task needs, and a record of everything it did.

![A Cactus session: your computer decides the access and keeps the record; the agent runs in a container with 1-hour credentials from a dedicated role, and reaches only allowed hosts](docs/images/cactus-session.png)

## Why you need it

A coding agent works through a shell, where the AWS CLI can use every credential on your machine: all your profiles and, after an SSO sign-in, every account and role assigned to you. Whatever the agent reads can carry a prompt injection that acts with that access, and the agent can make mistakes on its own. Asking it to stay within limits is not enough: never trust, always verify.

> **Least privilege, enforced:** the agent is technically unable to use AWS permissions the task does not need.

## Permissions

<!-- cards -->
- 🪪 [Only the accounts you choose](docs/session-policies.md#only-the-accounts-you-choose): a session sees the profiles you name, never the other accounts and roles your SSO sign-in gives you.
- 🛡️ [A ceiling no session can pass](docs/session-policies.md#the-cactus-role-is-the-ceiling): a dedicated role is the most Cactus can ever assume, deployed by you or by an administrator across the organization.
- 🔐 [Narrower than your own access](docs/session-policies.md#choosing-a-session-policy): each session gets a base session policy, read-only by default, with credentials that last an hour and rotate.
- ⏱️ [Just-in-time access](docs/permission-requests.md): when the agent needs more, it asks for exact permissions and says why; you approve, edit or deny, and take them back at any time.
- 🎯 [Least privilege, proposed](docs/permission-requests.md#least-privilege-drafts-with-iam-policy-autopilot): the agent drafts its requests with AWS's IAM Policy Autopilot, from the code it is about to run.
- 🚫 [Escalation guard](docs/session-policies.md#escalation-guard): hopping to another role is always denied; on privileged roles, denies against privilege escalation, proposed at start when a session could rewrite IAM.

## Observability

![The journal and CloudTrail feed deterministic findings and a sandboxed AI analysis: a report at the end, alerts while it runs](docs/images/cactus-observability.png)

<!-- cards -->
- 📜 [A record the agent cannot erase](docs/reports.md#the-chat-journal): the session's own CloudTrail events, and every prompt and tool call journaled on your machine before it runs.
- 🤖 [AI comparison](docs/reports.md#what-a-report-contains): what you asked against what was done, to find unrequested or destructive actions and prompt injection.
- 🚨 [Security alerts](docs/reports.md#live-monitoring): live monitoring interrupts you on unrequested, destructive or out-of-bounds actions, with a button to revoke the session; the report also flags resources that break AWS best practices.
- 📊 [A report, or live monitoring](docs/reports.md#getting-a-report): a final report after the session, or a review every N minutes while it runs.

## Governance

<!-- cards -->
- 💰 [Budget](docs/budget.md): a limit on the agent's tokens and the estimated AWS spend, with an alert or a stop; the agent knows its budget, and costly calls are flagged at once.
- 🌐 [Network allowlist](docs/egress.md): the container reaches only the domains you allow; AWS endpoints anyone can own, a way to smuggle data out, are refused.
- 🌿 [Git security](docs/git.md): your identity, tokens scoped to single repositories, and clone mode, where work comes back only as branches you approve.
- 🧰 [Agent tools and container](docs/container.md): limit the agent's tools and MCP servers, add extensions and packages to the tools image.

## Sessions

<!-- cards -->
- ☁️ [Remote sessions on EC2](docs/remote.md): the agent keeps working while your computer is off, on your git folder with your credentials, or on a new folder from a template. *Experimental.*
- 🔁 [Carry on after the usage limit](docs/usage-limits.md): Cactus tells you when the agent stops at its plan's limit, and resumes it when the limit resets.
- 📱 [Telegram](docs/telegram.md): notifications, approvals, AWS sign-in on your phone, voice messages. *Experimental.*
- 🖥️ [Web UI, VS Code and terminal](docs/ui.md): start sessions, answer requests, read reports, from the page, your editor or [the `cactus` command](docs/cli.md).

<p>
<img src="docs/images/session-chat-android.png" alt="A remote session's chat on a phone: the agent's reply and Allow / Always / Deny buttons" width="330">
&nbsp;
<img src="docs/images/companion-request.png" alt="The companion on a phone: an AWS sign-in request showing your phrase and portal" width="250">
</p>

Cactus runs on your machine; in AWS it needs only the role. It works alongside your organization's guardrails, not instead of them, and does not replace a review of the code the agent writes: [Security at a glance](docs/security.md).

## Where to start

<!-- cards -->
- ⌨️ [Getting started](docs/getting-started.md): install, deploy the role, run a first session, in about 15 minutes.
- 🪪 [Setting up AWS](docs/aws-setup.md): one account, or a whole organization.
- 🛡️ [Security at a glance](docs/security.md): what Cactus protects, what it does not, what each setting changes.
- ⚙️ [Configuration](docs/configuration.md): every setting, with its default.

In the Web UI, the help assistant at the bottom of the sidebar answers questions from these pages. How it works inside: [Architecture and design](docs/design/overview.md). To contribute: [Development](docs/development.md) and [Contributing](docs/contributing.md). New releases: [Updating](docs/updating.md) (`cactus update` checks the signature and asks first). Found a vulnerability? Report it privately: [SECURITY.md](SECURITY.md).

## Is it vibe coded?

Coding agents write the code; architecture and design reviews are not left to them. Each change starts from a written design and is steered as it is built. Extensive tests and up-to-date design documents make the result reviewable by its behaviour, without reading every line. Every change also gets a security review, with static analysis of the code and its dependencies, checked against the threat model of the container that keeps the agent away from your machine.

## License

[Apache License 2.0](LICENSE).
