# Security at a glance

What Cactus protects, what it leaves to you, and what each optional setting changes. Read it before you widen a session's access.

## What Cactus protects

These hold whatever the agent, editor or platform. A way around one of them is a vulnerability: report it privately ([SECURITY.md](../SECURITY.md)).

- **Your credentials stay on your machine.** Your `~/.aws` (no AWS CLI SSO token), SSO login, SSH agent, git and Docker credentials and Cactus's configuration never enter a container. Only the agents' logins do, Kiro's copied from `~/.aws/sso/cache`, scoped to the model provider, not to AWS. The editor attaches over SSH and forwards nothing; with Dev Containers it does ([below](#what-it-does-not-protect)).
- **Only the session's profiles, each narrowed.** Each gets a session policy decided on your machine; one whose policy cannot be resolved gets no credentials. Credentials last an hour at most, and only while the session runs.
- **You decide.** The agent can only ask for more; only you approve. Checks and reviews advise. Cactus never approves or widens access on its own. The one action against your session that you set beforehand is `budget.enforce`. Timeouts also act: a remote tool call unanswered in 15 minutes is denied, and a remote session ends on its own ([When it ends](remote.md#when-it-ends-and-bringing-the-work-back)). A resume after a usage limit (`resume.local`, `resume.remote`) or a continuation you scheduled gives the agent a turn with your instruction, within the same session's limits.
- **No hopping, no self-escalation.** A session cannot assume another role, nor change its own.
- **Revoking works at once.** It also denies the credentials already issued, not just the next ones, cut off by AWS's clock, not your machine's. A revocation that does not stay in the role's policy is reported as failed.
- **Remote hosts out of reach.** In an account that runs remote instances or hosts the companion, every session, local too, is denied their instances (SSH keys pushed to them included), keys, page and role.
- **The container is hostile input.** Your machine reads what it writes without following symbolic links, with sizes capped.
- **The record comes first.** Every prompt and tool call reaches your machine before it runs. Reports read that copy, not the agent's transcript.
- **The container cannot loosen its confinement.** `.devcontainer/`, `.git/config` and `.git/hooks` are read-only, and `.git` cannot be moved aside. No Docker socket, gpg-agent or display (X11, Wayland): graphical programs cannot open a window on your desktop. Git uses only the tokens you name. Nested workspaces never run at once.
- **Cactus never uses the agent's credentials.** Revocation, pricing and analyses use your profiles.
- **Session data reaches a model only if you turn it on**, in a sandbox with no tools or as one tool-less Bedrock call.

## What it does not protect

- **The code the agent writes.** Review it as you would any change.
- **Your organization's guardrails.** Cactus works per developer, alongside SCPs, not instead of them.
- **What sessions share.** What one session pushes, writes to AWS or leaves in the agent's home can run in another. Cactus flags it; it blocks only nested workspaces ([Several sessions at once](cli.md#several-sessions-at-once)).
- **The journal against additions.** The agent can add a forged record, not remove one. Killing the recording hook lets a call through, marked unrecorded. Codex's web search appears only in its transcript. Cursor's and Kiro's own AI have weaker hooks and no recorded replies.
- **Secrets you hand the container.** Git tokens, an SSH key and the Bedrock agent profile are readable inside it.
- **What Dev Containers forwards** (`attach: dev-container`). VS Code's extension forwards your SSH agent into the container and answers git and Docker credential requests there with your credential helpers (Docker's can include ECR tokens); Cursor's forwards the agent. No setting turns VS Code's off. Git ignores them; other programs need not. The start lists what they reach on your machine ([With Dev Containers](agents-and-editors.md#with-dev-containers)).
- **The editor's own channel.** Whatever the way it attaches, the editor's server runs in the container next to the agent, and its remote features reach your machine: a program there can open a URL in your browser, and an extension it installs can ask your editor for a sign-in or, as a public report showed, open a terminal on your machine. Cactus keeps git from using your editor's sign-in; the rest is how remote development works in these editors ([why](design/container.md#editors)).
- **The network, by default.** It is open until you turn on the [allowlist](egress.md#turning-on-the-allowlist). Even then, allowed services such as S3 are a way out.
- **The Web UI's token from programs running as you**, as with your SSO cache.
- **The Web UI's sign-in code from other users** of a shared Linux machine: mount `/proc` with `hidepid=2`, or skip the Web UI there.
- **The kernel.** A container shares it: containment, not a virtual machine.
- **Revocation without IAM rights.** Without `iam:PutRolePolicy` on the role, issued credentials last until they expire ([Setting up AWS](aws-setup.md#prerequisites-and-permissions)).

## The choices and what they expose

| Choice | What you gain | What it exposes | Safer default |
|---|---|---|---|
| **Attach** (`attach`) | `dev-container`: VS Code's and Cursor's Dev Containers extension | Your SSH agent (any key it holds) and, with VS Code, your git and Docker credentials, to anything in the container | `ssh` (default): nothing forwarded |
| **Network** (`egress.mode`) | `open` (default): every tool and download works | The container reaches any host: data out, instructions in | `allowlist`, plus a data perimeter in the session policy ([Network access](egress.md), [Session policies](session-policies.md)) |
| **A wider session policy** (`-p …=poweruser`) or **ceiling** | Fewer requests | More damage from a mistake or a prompt injection | Read-only sessions (default); the narrowest ceiling ([Setting up AWS](aws-setup.md)) |
| **Grants by request** | The agent goes on | *Always* carries a grant into every later session on the workspace | `y` (this session), narrowed with `e`; revoke when done ([Permission requests](permission-requests.md)) |
| **Escalation guard** | `off` (default): a shorter policy | IAM access can be turned into more | `medium` when a session may touch IAM ([Session policies](session-policies.md)) |
| **No cactus role** (`-n`, `no_role`) | Nothing to deploy | No ceiling but an administrator role; an approved request can grant anything | A deployed cactus role ([Without the cactus role](cli.md#without-the-cactus-role)) |
| **AI analyses** (`analysis.*`) | Reports, request reviews, live alerts | Chat and CloudTrail events go to the model's provider; with `auth: bedrock`, the sandbox holds the agent profile | Off by default. Nova (`analysis.profile`): one call from your machine; `egress.analysis: true` ([Reports and monitoring](reports.md)) |
| **Agent sign-in** (`auth`) | `login`: a claude.ai or ChatGPT plan | One login for every session, which any could use or replace; prompts go to Anthropic or OpenAI | `bedrock`: prompts stay with Bedrock in your account; limit its profile to invoking models ([Agent sign-in](sign-in.md)) |
| **Git tokens and SSH keys** | Pushes | Readable in the container | A short-lived token per repository; a deploy key; protected branches ([Git security](git.md)) |
| **Clone mode** (`git.clone`) | `false` (default): work in your repository | Two `.git` files your machine's git reads stay writable (reviewed at stop) | `true`: branches come back only when you approve |
| **`budget.enforce`** | A hard stop | Cactus stops the session or its AWS access, on an estimate | `false`: alerts ([Session budget](reports.md#session-budget)) |
| **Sessions side by side** | Parallel work | What one writes, another may run | Same access level, separate tokens ([Several sessions](cli.md#several-sessions-at-once)) |
| **Remote sessions** (*experimental*) | Work while your computer is off | Your folder and AWS access go to another account, maybe another region | An account only you control, if your organization allows it ([Remote sessions](remote.md)) |
| **Instance credentials** (`remote.credentials`) | `role`: lasts the whole session | Whoever can launch an instance with that role can assume your cactus roles, as any user | `user` (default): your temporary credentials, in memory |
| **A public subnet** (`remote.public_subnet`) | No NAT gateway | A public address, kept out by the security group and the instance's firewall, not by a NAT; a new one each start | `false`: behind a NAT gateway |
| **Spot** (`remote.spot`) | `true` (default): lower price | Whoever may run spot instances there could have EC2 read the disk | `false`: only you can use the disk key |
| **Mobile sign-in** (`remote.mobile_signin`) | The session outlives your sign-in | The instance holds a sign-in to every account and role you have | `false`: sign in before the start ([Telegram](telegram.md)) |
| **Remote agent permissions** (`remote.agent_permissions`) | `all`: no questions | Every tool call runs unasked | `ask` with Telegram, else `edits` (which Codex lacks) |
| **Telegram replies** (`channel.agent_replies`) | `true` (default): replies on your phone | Bot chats are not end-to-end encrypted; Telegram keeps them | `false` if the work must not leave the company; an authenticator (`channel.totp`) |
| **Phone commands** (`channel.commands`) | Resume, continue and start sessions from your cactus chat | Whoever holds the chat can list your sessions and resume a local one; starting an instance, with your credentials, needs your authenticator code | `false` (default); an authenticator ([Telegram](telegram.md#commands-in-your-cactus-chat)) |
| **Unattended resume** (`resume.local`, `resume.permissions`) | The agent goes on after its usage limit | `all`: every tool runs with nobody at the editor | `resume.local: false` (default): you are asked; `permissions: edits` ([Agents and editors](agents-and-editors.md#when-the-agent-reaches-its-usage-limit)) |

Cactus never asks you in a chat for a password or a sign-in code, and never sends you a sign-in link. A message that does is not from Cactus ([Telegram](telegram.md)).

## How it works

The invariants and the reasons behind them: [Security invariants](design/overview.md#security-invariants) and [What Cactus does not do](design/overview.md#what-cactus-does-not-do). The container and the network: [The container and the platforms](design/container.md). Remote sessions: [How remote sessions work](design/remote.md).
