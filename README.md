# Cactus

**Coding Agents Cloud Temporary User Sessions.** Run Claude Code or Codex, in VS Code, Cursor or Kiro, inside an isolated container, with short-lived AWS credentials limited to the access the task needs, and a record of everything it did.

![A Cactus session: your computer decides the access, answers just-in-time requests, applies the guards and the budget, and keeps the journal; the agent runs in a container with 30-minute credentials scoped down from yours, scoped git tokens, and reaches only allowed hosts](docs/images/cactus-session.png)

## Why you need it

A coding agent works through a shell, where the AWS CLI can use every credential on your machine: all your profiles and, after an SSO sign-in, every account and role assigned to you. Whatever the agent reads can carry a prompt injection that acts with that access. Even without one, an agent pursuing its goal can make a mistake or take a risky shortcut, such as deleting a resource that is in the way or widening a permission to get past an error, and when commands run without confirmation it happens before you see it. Asking it to stay within limits is not enough: never trust, always verify.

> **Least privilege, enforced:** the agent is technically unable to use AWS permissions the task does not need.

## Permissions and oversight

<!-- cards -->
- 🪪 [Account isolation](docs/session-policies.md#only-the-accounts-you-choose): sessions see only the profiles you name, never other accounts and roles your SSO sign-in gives you.
- 🔐 [Scoped credentials](docs/session-policies.md#choosing-a-session-policy): your own credentials, scoped down to a session policy, read-only by default, renewed every 15 minutes.
- ⏱️ [Just-in-time access](docs/permission-requests.md): the agent asks for exact permissions and says why; you approve, edit or deny, and revoke any time.
- 🎯 [Least privilege](docs/permission-requests.md#least-privilege-drafts-with-iam-policy-autopilot): the agent drafts each request with AWS's IAM Policy Autopilot, from the very code it is about to run.
- 🚫 [Escalation guard](docs/session-policies.md#escalation-guard): assuming a role is always denied; where a session could rewrite IAM, Cactus proposes escalation denies.
- 🗑️ [Deletion guard](docs/session-policies.md#deletion-guard): optionally no delete, terminate or purge, or only of what the agent creates itself.
- 🛡️ [Exfiltration guard](docs/egress.md#exfiltration-guard): no copying data through AWS's own APIs to resources outside your account or organization.
- 🔌 [MCP only](docs/session-policies.md#aws-through-mcp-only): optionally AWS only through the AWS MCP Server; the CLI, SDKs and Terraform get AccessDenied.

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
- 🧰 [Agent tools](docs/container.md): limit the agent's tools and MCP servers, lock installs, add packages or your own Dockerfile to the tools image, and keep the images' disk space in check.

## Sessions

<!-- cards -->
- ☁️ [Remote on EC2](docs/remote.md): the agent keeps working with your computer off, on your folder or one from a template. *Experimental.*
- 🔁 [Usage limits](docs/usage-limits.md): Cactus resumes the agent when its plan's usage limit resets, and starts sessions at the time you set.
- 📱 [Telegram](docs/telegram.md): notifications, approvals and authenticator codes; answer a remote session's agent by voice. *Experimental.*
- 🖥️ [UI and terminal](docs/ui.md): start sessions, answer requests and read reports in the browser, your editor or [the terminal](docs/cli.md).

## Where to start

<!-- cards -->
- ⌨️ [Getting started](docs/getting-started.md): install and run a first session, in about 10 minutes.
- ⭐ [GitHub](https://github.com/f-lucini/Cactus): the source code, issues and releases.
- 📰 [The article](https://medium.com/@f.lucini_6695/your-coding-agent-has-your-aws-keys-8a49fb5a065c): *Your Coding Agent Has Your AWS Keys*, on Medium: the problem Cactus solves, and how.
- 🪪 [Setting up AWS](docs/aws-setup.md): what your permissions need, profiles served by AWS Credential Daemon (supported, installed by you), the optional Athena table, scoped credentials and a role compared.
- 🔐 [Session policies](docs/session-policies.md): what a session may do in AWS, how you choose it and how it widens.
- ⚙️ [Configuration](docs/configuration.md): every setting of the configuration file, with its default value.

How it works inside: [Architecture and design](docs/design/overview.md). To contribute: [Contributing](docs/contributing.md). Found a vulnerability? Report it privately: [SECURITY.md](SECURITY.md).

## Is it vibe coded?

Coding agents write the code; architecture and design reviews are not left to them. Each change starts from a written design and is steered as it is built. Extensive tests and up-to-date design documents make the result reviewable by its behaviour, without reading every line. Every change also gets a security review and static analysis of the code and its dependencies, against a threat model of the use case: untrusted code acting with your cloud access.

## Support status

A personal project for now: no support guarantees, updates on a best-effort basis. The current version's support level is the classic *it works on my machine*, and my machine is WSL with Ubuntu and VS Code: the one setup really tested by hand; the rest runs on automated tests, and features marked *Experimental* are only that: experimental. Which agents, editors and platforms are supported and which are experimental: [Support status](docs/agents-and-editors.md#support-status) and [Platforms](docs/platforms.md).

## License

[Apache License 2.0](LICENSE).
