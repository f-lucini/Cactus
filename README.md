# Cactus

**Coding Agents Cloud Temporary User Sessions.** Run a coding agent, Claude Code or Codex, in your IDE (VS Code, Cursor or Kiro) inside an isolated dev container, with short-lived, rotated AWS credentials limited to the access you choose.

![Cactus assumes its role with a session policy](docs/images/cactus-developer.png)

## Why you need it

A coding agent works through a shell, where the AWS CLI can use every credential your machine holds: all your profiles and, after an SSO sign-in, every account and role assigned to you. Anything the agent reads can carry a prompt injection that acts with that access; the agent may also make a mistake or take a risky action in pursuit of its goal. When commands run without confirmation, either can happen before you see it. Asking the agent to stay within limits is unsafe: never trust, always verify.

> **Least privilege, enforced:** the agent is technically unable to use AWS permissions the task does not need.

## How it works

<!-- cards -->
- 🧱 **Isolated**: the agent works in a container that sees only the project and the session's credentials, never your AWS configuration, SSO login, SSH agent or git credentials: the editor attaches over SSH and forwards nothing.
- 🔐 **Restricted**: each session gets a policy you choose, read-only by default. Its credentials last an hour at most and rotate on their own.
- 🙋 **Granted**: when the agent needs more, it asks for the exact permissions and says why. You approve, edit or deny, and can take them back at any time.
- 🔍 **Audited**: CloudTrail records AWS calls, your machine records the chat, and a model alerts you to dangerous, unrequested, or insecure actions.
- 🛡️ **Hardened**: tighten the container to what the task needs, from the network it reaches to the agent's tools and what git can do.
- 💰 **Budgeted**: optionally, a limit per session on the agent's tokens and the estimated AWS spend, with an alert or an automatic stop.

Cactus runs on your machine; in AWS it needs only the role. It does not replace your organization's guardrails or a review of the code the agent writes. When the agent reaches its plan's usage limit, Cactus tells you and can [resume it](docs/agents-and-editors.md#when-the-agent-reaches-its-usage-limit) when the limit resets. Experimental features can also run a [remote session](docs/remote.md) on an EC2 instance while your computer is off, on your folder or a new one cloned from a template's repositories, and continue it later, now or at a time. [Telegram](docs/telegram.md) keeps you posted: the agent reports and asks to run commands in a chat, signs in to AWS through a companion on your phone, and your own chat can resume, continue or start sessions.

<p>
<img src="docs/images/session-chat-android.png" alt="A remote session's chat on a phone: the agent's reply and Allow / Always / Deny buttons" width="330">
&nbsp;
<img src="docs/images/companion-request.png" alt="The companion on a phone: an AWS sign-in request showing your phrase and portal" width="250">
</p>

## Where to start

<!-- cards -->
- [Getting started](docs/getting-started.md): install (`./install.sh` checks and installs the prerequisites), deploy the role, run a first session.
- [Setting up AWS](docs/aws-setup.md): one account or a whole organization.
- [Security at a glance](docs/security.md): what Cactus protects, what it does not, and what each setting changes.
- [Using the terminal](docs/cli.md): every command and option, or [the Web UI and VS Code](docs/ui.md).
- [Session policies](docs/session-policies.md): what a session may do, and [how the agent asks for more](docs/permission-requests.md).
- [Reports and monitoring](docs/reports.md): what a session did, live alerts and the budget.
- [Updating](docs/updating.md): how you learn of a release, and `cactus update`, which checks its signature and asks first.

In the Web UI, the help assistant at the bottom of the sidebar answers questions about Cactus from these pages. How it works inside: [Architecture and design](docs/design/overview.md). To contribute: [Development](docs/development.md) and [Contributing](docs/contributing.md). Found a vulnerability? Report it privately: [SECURITY.md](SECURITY.md).

## Is it vibe coded?

Coding agents write the code; architectural choices and design reviews are not left to them. Each change starts from a written design and is steered as it is built, not accepted as it comes. Extensive tests and up-to-date architecture documentation make the result reviewable by its behaviour and design, without reading every line, so what is wrong or missing is found and fixed. Every change also gets a security review, with static analysis of the code and its dependencies, and agents check the implementation against the threat model of the container that keeps the agent isolated from your machine.

## License

[Apache License 2.0](LICENSE).
