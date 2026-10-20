# Security at a glance

What Cactus protects, what it leaves to you, and what each optional setting changes. Read it before you widen a session's access.

## What Cactus protects

These hold whatever the agent, editor or platform. A way around one is a vulnerability: report it privately ([SECURITY.md](../SECURITY.md)).

- **Your credentials stay on your machine.** Your `~/.aws` (no AWS CLI SSO token), SSO login, SSH agent, git and Docker credentials and Cactus's configuration never enter a container. Only the agents' logins do (Kiro's from `~/.aws/sso/cache`), scoped to the model provider, not AWS. Over SSH the editor forwards nothing; Dev Containers does ([below](#what-it-does-not-protect)).
- **Only the session's profiles, each narrowed** by a session policy decided on your machine, or given no credentials. Credentials last an hour at most, only while the session runs.
- **You decide.** The agent can only ask, and only you approve; checks and reviews advise. Cactus never approves or widens access on its own. It acts alone only as you set beforehand (`budget.enforce`, `resume.local`, `resume.remote`, a scheduled continuation), and on timeouts: a remote tool call unanswered in 15 minutes is denied, a remote session [ends on its own](remote.md#when-it-ends-and-bringing-the-work-back). A resume or continuation gives the agent a turn with your instruction, within the same session's limits.
- **No hopping, no self-escalation.** A session cannot assume another role, nor change its own.
- **Revoking works at once**, also on credentials already issued, cut off by AWS's clock. A revocation that does not stay in the role's policy is reported as failed.
- **Remote hosts out of reach.** Where remote instances or the companion live, every session is denied their instances, SSH keys, keys, page and role.
- **The container is hostile input**: read without following symbolic links, sizes capped.
- **The record comes first.** Every prompt and tool call reaches your machine before it runs; reports read that copy.
- **The container cannot loosen its confinement.** `.devcontainer/`, `.git/config` and `.git/hooks` are read-only, `.git` cannot be moved aside; no Docker socket, gpg-agent or display. Git uses only the tokens you name. Nested workspaces never run at once.
- **Cactus never uses the agent's credentials** for revocation, pricing or analyses.
- **Session data reaches a model only if you turn it on**, in a tool-less sandbox or one tool-less Bedrock call.

## What it does not protect

- **The code the agent writes.** Review it as any change.
- **Your organization's guardrails.** Cactus works per developer, alongside SCPs.
- **What sessions share.** What one session pushes, writes to AWS or leaves in the agent's home can run in another; Cactus flags it and blocks only nested workspaces ([Several sessions at once](cli.md#several-sessions-at-once)).
- **The journal against additions.** The agent can add a forged record, not remove one. A killed hook lets a call through, marked unrecorded. Codex's web search shows only in its transcript; Cursor's and Kiro's own AI have weaker hooks and no recorded replies.
- **Secrets you hand the container**: git tokens, an SSH key, the Bedrock agent profile.
- **What Dev Containers forwards** (`attach: dev-container`): your SSH agent and, with VS Code, your git and Docker credential helpers (ECR tokens included), to any program in the container. The start lists what they reach ([With Dev Containers](agents-and-editors.md#with-dev-containers)).
- **The editor's own channel.** Its server runs next to the agent and reaches your machine: a program can open a URL in your browser, an extension can ask your editor for a sign-in or, as a public report showed, open a local terminal. Cactus keeps git off your editor's sign-in ([why](design/container.md#editors)).
- **The network, by default**: open until you turn on the [allowlist](egress.md#turning-on-the-allowlist). Even then, allowed services such as S3 are a way out.
- **The Web UI's token** from programs running as you, and its sign-in code from other users of a shared Linux machine (mount `/proc` with `hidepid=2`).
- **The kernel.** Containment, not a virtual machine.
- **Revocation without IAM rights.** Without `iam:PutRolePolicy` on the role, issued credentials last until they expire ([permissions](aws-setup.md#prerequisites-and-permissions)).

## The choices and what they expose

| Choice | Gain | Exposes | Safer default |
|---|---|---|---|
| **Attach** (`attach`) | `dev-container`: the Dev Containers extension | Your SSH agent and, with VS Code, git and Docker credentials | `ssh` (default) |
| **Network** (`egress.mode`) | `open` (default): everything works | Any host: data out, instructions in | `allowlist` and a [data perimeter](session-policies.md#keeping-data-in-your-accounts) |
| **Wider session policy or ceiling** | Fewer requests | More damage from a mistake or an injection | Read-only sessions; the narrowest ceiling ([Setting up AWS](aws-setup.md)) |
| **Grants by request** | The agent goes on | *Always* carries a grant into later sessions | `y`, narrowed with `e`; revoke when done ([Permission requests](permission-requests.md)) |
| **Escalation guard** | `off` (default): a shorter policy | IAM access turned into more | `medium` when IAM is in reach ([Escalation guard](session-policies.md#escalation-guard)) |
| **No cactus role** (`-n`, `no_role`) | Nothing to deploy | No ceiling but an admin role | A deployed role ([why](cli.md#without-the-cactus-role)) |
| **AI analyses** (`analysis.*`) | Reports, reviews, live alerts | Chat and CloudTrail events to the model's provider; with `auth: bedrock`, the agent profile in the sandbox | Off by default; Nova (`analysis.profile`), `egress.analysis: true` ([Reports](reports.md)) |
| **Agent sign-in** (`auth`) | `login`: a claude.ai or ChatGPT plan | One login every session can use or replace; prompts to Anthropic or OpenAI | `bedrock`, its profile limited to invoking models ([Agent sign-in](sign-in.md)) |
| **Git tokens, SSH keys** | Pushes | Readable in the container | Short-lived per-repository tokens, deploy keys, protected branches ([Git](git.md)) |
| **Clone mode** (`git.clone`) | `false` (default): your repository | Two `.git` files your git reads stay writable (reviewed at stop) | `true`: branches come back on approval |
| **`budget.enforce`** | A hard stop | A stop or revocation on an estimate | `false`: alerts ([Session budget](budget.md)) |
| **Sessions side by side** | Parallel work | What one writes, another may run | Same access level, separate tokens |
| **Remote sessions** (*experimental*) | Work while your computer is off | Your folder and AWS access in another account, maybe region | An account only you control, if allowed ([Remote](remote.md)) |
| **Instance credentials** (`remote.credentials`) | `role`: lasts the whole session | Whoever launches an instance with that role assumes your cactus roles | `user` (default): your credentials, in memory |
| **Public subnet** (`remote.public_subnet`) | No NAT gateway | A public address, new each start, behind security group and firewall | `false`: a NAT gateway |
| **Spot** (`remote.spot`) | `true` (default): cheaper | Whoever runs spot there could have EC2 read the disk | `false`: only you use the disk key |
| **Mobile sign-in** (`remote.mobile_signin`) | Outlives your sign-in | The instance holds a sign-in to all your accounts and roles | `false` ([Telegram](telegram.md)) |
| **Remote agent permissions** (`remote.agent_permissions`) | `all`: no questions | Every tool call runs unasked | `ask` with Telegram, else `edits` (not Codex) |
| **Telegram replies** (`channel.agent_replies`) | `true` (default) | Bot chats are not end-to-end encrypted; Telegram keeps them | `false` if work must stay in the company; `channel.totp` |
| **Phone commands** (`channel.commands`) | Drive sessions from your chat | The chat's holder lists sessions and resumes local ones; instances need your code | `false` (default); an authenticator ([Commands](telegram.md#commands-in-your-cactus-chat)) |
| **Unattended resume** (`resume.local`, `resume.permissions`) | Work goes on after a usage limit | `all`: every tool, nobody watching | `resume.local: false`, `permissions: edits` ([Usage limits](usage-limits.md)) |

> **Warning** Cactus never asks you in a chat for a password or sign-in code, and never sends a sign-in link. A message that does is not from Cactus.

## How it works

[Security invariants](design/overview.md#security-invariants), [What Cactus does not do](design/overview.md#what-cactus-does-not-do), [The container and the platforms](design/container.md), [How remote sessions work](design/remote.md).
