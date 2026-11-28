# Contributing

Issues and pull requests are welcome. Setup and commands are in [Development](development.md). Found a vulnerability? [Report it privately](#reporting-a-vulnerability), not in an issue.

## Tests for a change

- **On your own platform**: the [unit tests](development.md#unit-tests) for every change, and an [end-to-end test](development.md#end-to-end-tests) for anything touching the container, an agent, an editor or a platform. Say in the pull request which platform you ran them on.
- **On GitHub's Linux runner**, all required to merge:
  - every push and pull request (`.github/workflows/tests.yml`): the unit tests and type checks, the [static analysis](#static-analysis), the commits' sign-off, the end-to-end set without AWS on real Docker, the Web UI's browser tests (a live session included) and the extension's tests in VS Code;
  - `.github/workflows/security.yml`: CodeQL, on pull requests, pushes to `main` and weekly; the review of the dependencies a pull request adds or changes.
- **The [platform runs](development.md#platform-test-runs)** are not needed for a contribution. The maintainer runs them before a release, and for changes to what differs between platforms (engine, editor attach and close, paths, processes, desktop).
- **AWS tests create nothing** ([what they call](development.md#what-the-aws-tests-call)). Tests on paid infrastructure run only on purpose.

## Static analysis

Standard open-source analysers, configured in the repository (`pyproject.toml`, `.hadolint.yaml`). Install them in a virtual environment apart from Cactus's (semgrep pins libraries the Web UI's server also uses):

```bash
python3 -m venv ~/venv-lint && ~/venv-lint/bin/pip install ruff bandit pip-audit semgrep cfn-lint shellcheck-py hadolint-py zizmor
export PATH=~/venv-lint/bin:$PATH
```

From the repository's root, each should report nothing. GitHub's runner runs them all except the audits and semgrep, whose findings change with each day's advisories. A pull request failing its checks cannot be merged.

| What | Command |
|---|---|
| Python bugs (pyflakes, bugbear) | `ruff check .` |
| Python security | `bandit -c pyproject.toml -r src api` |
| Python dependencies | `pip-audit .` |
| Security patterns, Python and TypeScript | `semgrep scan --config p/default --metrics off --exclude-rule python.lang.compatibility.python36.python36-compatibility-Popen1 --exclude-rule python.lang.compatibility.python36.python36-compatibility-Popen2 .` |
| CloudFormation | `cfn-lint templates/*.yaml` |
| Shell scripts | `shellcheck install.sh src/container-bin/* src/devcontainer-image/ssh/sshd tests/functional/get-aws-emulator.sh` and `shellcheck -s bash -S warning tests/infra/scripts/*.sh` |
| Dockerfiles | `hadolint` on each `Dockerfile` (`git ls-files '*Dockerfile'`) |
| npm dependencies | `npm audit` in `ui/web` and `ui/vscode-extension` |
| GitHub workflows | `zizmor --offline .github` |

A finding is fixed or, if a false positive, marked on its line with the reason: `# <reason>  # nosec B108` (bandit), `# nosemgrep: <rule>` on the line above (semgrep), `# shellcheck disable=SC2016`, `# zizmor: ignore[<audit>]`. On GitHub, lines that silence a check and changes to the workflows or analysers' configuration are marked on the diff for review. Bandit's `subprocess` notices are skipped: Cactus runs docker, git and the editors with argument lists, never through a shell.

## Issues and pull requests

- **An issue** gives the platform, container engine, agent, editor, what you ran and expected, and logs (`~/.cactus/api.log`, the session's terminal, the editor's log) with account ids, user names and tokens removed.
- **Each commit is signed off** (`git commit -s`). Its `Signed-off-by:` line, with the author's name and email, certifies the [Developer Certificate of Origin](https://developercert.org/): you wrote the change or may submit it under the [Apache License 2.0](../LICENSE). A check refuses a commit without it (Dependabot's pull requests are not checked); `git rebase --signoff main` adds it to existing commits.
- **A pull request does one thing**, says why, and keeps the user guide, design pages and tests in step with the code. Commits use conventional prefixes (`feat(area): …`, `fix(area): …`, `docs(area): …`).
- **Documentation** is a user guide, short and task-first. A feature page follows one skeleton: a one-line lead, a few cards (`<!-- cards -->`, then `- <emoji> [Capability](#section): one sentence`), **In short**, the task sections, **Security**, **Reference**, and a closing line, *How it works and why:*, linking `docs/design/` (no section that only links elsewhere). Cards use only the emojis the Web UI draws as green line icons (`CARD_ICONS` in `ui/web/src/components/Markdown.tsx`; add one there with a new emoji); none in headings or text. A new page is listed in `api/routes/docs.py` and the README.
- **Security first.** Keep the [security invariants](design/overview.md#security-invariants): your credentials and configuration never reach the container, what it writes is hostile input, only you approve a wider policy. Checks warn; they never decide.
- **Simple, but secure.** The simplest design that keeps the invariants wins. A new listener, service, daemon or dependency says what needs it; more complexity is proposed in an issue, with options, first.
- **Design decisions change on purpose** (including [what Cactus does not do](design/overview.md#what-cactus-does-not-do)): a pull request finding one wrong or impossible says why and proposes an alternative.
- **Done** means the tests pass, the docs say what the code does, and the pull request says what was built, how it was tested and its limits.

## Adding a sign-in mode, an agent or an editor

Not yet supported: Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container, LLM gateways, and many agents and editors. Each is a short description in the code ([where it goes](development.md#adding-an-agent-an-editor-or-a-platform)), with these rules:

- **Credentials are short-lived, delivered read-only** and renewed by the host, never a copy of host credential files. What the user prepares outside Cactus (accounts, model access) is expected ready.
- **The session's rules and the journal's hooks go in the vendor's organization-level layer**, which user and project settings cannot override. A product without one gets its strongest layer, with its limits documented.
- **The AWS side does not change**: policies, requests, taking access back and reports work the same.
- **Every prompt and tool call reaches the journal before it runs**, checked with a scripted model, alone and with the other agents.
- **Its network hosts** join the allowlist only for the sessions that use it.

## Cactus in Cactus

You can work on Cactus with an agent in a Cactus session: `cactus ~/cactus`. The agent edits, tests and commits as in any project.

**The risk**: if that checkout, or its virtual environment, is the one your machine runs Cactus from, the agent can change the code your next `cactus` or Web UI start runs, and the Web UI's built page (`ui/web/dist`), which the running server reads at every load: a rewritten page runs the agent's script in your browser, with the API token. Review its changes (`git status`, `git diff`, its commits, ignored or untracked files such as a virtual environment) before running Cactus again or `cactus-ui --stop && cactus-ui`. Or use [clone mode](git.md#clone-mode) (`--git clone=true`): its branches reach your checkout only when you approve them.

Inside the session:

- **Unit tests** run in a virtual environment in the workspace named differently from yours (`venv-container`). With the allowlist, keep `egress.packages` on for PyPI.
- **End-to-end and platform tests** run on the host: the container has no Docker.
- **Pushing**: the container has none of your git credentials. Push from the host, or give the session a token scoped to the repository ([Git security](git.md)).
- **The API port**: a server started in the container is not the host's; do not forward port 8420 by hand.

## What is tested where

Claude Code in VS Code is tested with every feature on WSL, Ubuntu and macOS (colima), attached both ways. Codex, Cursor and Kiro are experimental: unit and end-to-end tests, not every feature everywhere ([Support status](agents-and-editors.md#support-status)). A report on an unlisted combination is a useful issue.

## Where help is most useful

Each is a pull request of its own; for a large one, open an issue first to agree on the design.

- **Agents, editors and sign-in**: Gemini CLI; JetBrains Gateway; the sign-in modes [above](#adding-a-sign-in-mode-an-agent-or-an-editor), and Claude on Bedrock's Mantle endpoint; `auth.host_login: share` without its last risk (a container can pair a confirmed access token with another account's refresh token: refreshing on the host instead, without racing the containers' own refreshes, [Signing in once](design/container.md#signing-in-once)).
- **Closing the window at stop** outside WSL, with Cursor signed in and Kiro's workspace trusted ([Support status](agents-and-editors.md#support-status)); Kiro's own AI signed in in the container, and Cursor's hooks, checked in the editor.
- **The container**: further hardening against reaching the host; the agent in a container of its own, apart from the editor's server, so it cannot drive the editor's channel to your machine ([Editors](design/container.md#editors)); your own Dockerfile on a remote instance, sent and built there with the same guarantees (today the instance uses the tools image alone).
- **Live monitoring**: alerts outside the Web UI, VS Code and the terminal (e-mail, chat).
- **Sessions side by side**: telling a push from a fetch at stop; finding sessions sharing a git token by the token, not its `remotes`; following code one session wrote to AWS into the session that runs it ([Sessions side by side](design/container.md#sessions-side-by-side)).
- **The journal**: telling a forged record from a real one (today the agent can add records, not remove them).
- **The budget**: a limit over several sessions; real costs from the billing data, which arrives hours late.
- **The network allowlist** behind a real company proxy (`egress.upstream`), tested end to end.
- **The VS Code extension**: the Web UI's update banner, and an update that rebuilds it.
- **Usage limits**: resuming Cursor's and Kiro's own AI; waking a sleeping computer for a local resume; a remote resume past `remote.max_hours` (today the session ends, to be continued later).
- **The git history in remote sessions** ([With the git history](remote.md#with-the-git-history)) for new folders and templates' repositories, and for a folder inside a repository; your own git's credential (`from_host`) checked on macOS, and on WSL with the Windows side's git and Git Credential Manager, run for real.
- **Remote sessions, from the first real runs** (observed, or read in the code): the session ends with the computer's SSO sign-in (about 12 hours), unsaid without the mobile sign-in; why a start failed on the instance is read only after a bring back, which starts it; a read-only session's scan shows no event at the default level (`--level low` is suggested); records brought back before the workspace path was localised keep the instance's path; the first start installs Docker and builds the image (6-7 minutes) unless *Set up › Build an image* was run; `remote.git_history` for new folders, templates and folders inside a repository, and remotes the agent cannot add (`.git/config` is read-only); live monitoring and the AWS budget need `analysis.profile`, which stays home; LookupEvents without Athena looks only at the session's regions; the scan after a bring back runs on the computer only while it is on, and a retried bring back may schedule two; `remote.agent_permissions: ask` with nobody on the phone denies after 15 minutes, and an unanswered confirmation ends the session; Athena stacks in accounts with Lake Formation need a redeploy; a guard or a warning for credentials the agent prints in the chat (`aws configure export-credentials`).
- **Scoped credentials, run for real**: the platform tests' AWS scenarios (`tests/infra/`, the instances' role as host profile) not yet run since the move to `sts:GetScopedCredentials`; the functional suite's session scenarios, skipped until AWS Emulator implements it; an IAM user's local and remote sessions (a session token of its keys, scoped), against real AWS (`mcp_only`'s deny and the AWS MCP Server are checked by `tests/e2e/test_mcp_only_aws_e2e.py`, not yet through a whole session).
- **The cactus role, as an option**: deploying it from `cactus setup` (today CloudFormation by hand, [A cactus role](aws-setup.md#a-cactus-role)); `roles:` per profile in the Web UI's Settings (today `role_name` there, `roles` in the file; per session, the start form's **Credentials and inline policy per profile**); the e2e module `tests/e2e/test_cactus_role_e2e.py` on the platform test machines (it needs `CACTUS_E2E_ROLE`); the discouraged `roles:` ways (`own`, {role, source}) against real AWS.
- **The deletion guard**: `own` by name for more services (each one checked: a name in the ARN, never renamed, no name of the agent's on someone else's resource), by tag where AWS adds a `CreateAction` key to tagging (today EC2, ELB, EFS and VPC Lattice), and a ceiling with the largest guards, which may not fit three layers ([Deletion guard](session-policies.md#deletion-guard)); its new verbs (disable, disassociate, detach, release, remove, deregister) checked against a real account, `own`'s tag condition on them included.
- **Telling the agent what changed**: Codex's hooks taking a notice the way Claude Code's take `additionalContext` (today Codex reads the rewritten instructions at its next start); SSH through the allowlist (port 443 alternatives such as `altssh.bitbucket.org`, through the proxy); Kiro signed in with a social or Builder ID login (only IAM Identity Center, whose refresh token is not single-use, has been seen).
- **Saved policies in the Web UI**: renaming and deleting them from the start form (today a file in `~/.cactus/policies` to remove by hand).
- **Continuing remote sessions** while the computer is off, without giving anything in AWS the disk key ([Carrying a session on](design/remote.md#carrying-a-session-on)).
- **Remote sessions and Telegram** (experimental), run for real: Kiro's and Cursor's CLIs on the instance, the session bots and the companion on a real mobile device, Set up's network, NAT gateway and image; a local session's chat (`channel.notify`) on a real phone; whether the Spot service's use of the disk key can be narrowed ([Remote design](design/remote.md)).

## Reporting a vulnerability

Report it privately on the repository's **Security** tab (**Report a vulnerability**), never in an issue. [SECURITY.md](../SECURITY.md) says what counts, what to include and what happens next. The fix is prepared in the advisory's private fork, not a public pull request ([how the maintainer handles it](development.md#handling-a-vulnerability-report)).
