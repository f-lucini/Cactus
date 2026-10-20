# Contributing

Issues and pull requests are welcome. Setup and commands are in [Development](development.md). Found a vulnerability? [Report it privately](#reporting-a-vulnerability), not in an issue.

## Tests for a change

- **On your own platform**: the [unit tests](development.md#unit-tests) for every change, and an [end-to-end test](development.md#end-to-end-tests) for anything touching the container, an agent, an editor or a platform. Say in the pull request which platform you ran them on.
- **On GitHub's Linux runner**, all required to merge:
  - at every push and pull request (`.github/workflows/tests.yml`): the unit tests and type checks, the [static analysis](#static-analysis), the commits' sign-off, the end-to-end set without AWS on real Docker, the Web UI's browser tests (a live session included) and the extension's tests in VS Code;
  - in `.github/workflows/security.yml`: CodeQL, on pull requests, pushes to `main` and weekly; the review of the dependencies a pull request adds or changes.
- **The [platform runs](development.md#platform-test-runs)** are not needed for a contribution. They are worth their cost for changes to what differs between platforms or devices (the container engine, how an editor attaches and closes, the host's paths, processes and desktop); the maintainer runs them before a release.
- **AWS tests create only** an opt-in inline policy, and remove it ([what they call](development.md#what-the-aws-tests-call)). Tests on paid infrastructure run only on purpose.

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
| Shell scripts | `shellcheck install.sh src/container-bin/* src/devcontainer-image/ssh/sshd` and `shellcheck -s bash -S warning tests/infra/scripts/*.sh` |
| Dockerfiles | `hadolint` on each `Dockerfile` (`git ls-files '*Dockerfile'`) |
| npm dependencies | `npm audit` in `ui/web` and `ui/vscode-extension` |
| GitHub workflows | `zizmor --offline .github` |

A finding is fixed or, if a false positive, marked on its line with the reason first: `# <reason>  # nosec B108` (bandit), `# nosemgrep: <rule>` on the line above (semgrep), `# shellcheck disable=SC2016`, `# zizmor: ignore[<audit>]`. On GitHub, lines that silence a check and changes to the workflows or the analysers' configuration are marked on the diff for review: allowed, each with its reason. Bandit's `subprocess` notices are skipped in `pyproject.toml`: Cactus runs docker, git and the editors with argument lists, never through a shell.

## Issues and pull requests

- **An issue** gives the platform, container engine, agent, editor, what you ran and expected. Logs help (`~/.cactus/api.log` for the Web UI, the session's terminal, the editor's Dev Containers log), with account ids, user names and tokens removed.
- **Each commit is signed off** (`git commit -s`). Its `Signed-off-by:` line, with the author's name and email, certifies the [Developer Certificate of Origin](https://developercert.org/): you wrote the change or may submit it under the [Apache License 2.0](../LICENSE). A check refuses a commit without it; `git rebase --signoff main` adds it to existing commits.
- **A pull request does one thing**, says why, and keeps the user guide, design pages and tests in step with the code. Commits use conventional prefixes (`feat(area): …`, `fix(area): …`, `docs(area): …`).
- **Security first.** Keep the [security invariants](design/overview.md#security-invariants): your credentials and configuration never reach the container, what the container writes is hostile input, only you approve a wider policy. Checks warn; they never decide.
- **Simple, but secure.** The simplest design that keeps the invariants wins. A new listener, service, daemon or dependency says what needs it; more complexity is proposed in an issue, with options, before it is built.
- **Design decisions change on purpose** (including [what Cactus does not do](design/overview.md#what-cactus-does-not-do)): a pull request finding one wrong or impossible says why and proposes an alternative.
- **Done** means the tests pass, the user guide and design pages say what the code does, and the pull request says what was built, how it was tested and its known limits.

## Adding a sign-in mode, an agent or an editor

Not yet supported: Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container, LLM gateways, and many agents and editors. Each is a short description in the code ([where it goes](development.md#adding-an-agent-an-editor-or-a-platform)), with these rules:

- **Credentials are short-lived, delivered read-only** and renewed by the host, never a copy of host credential files. What the user prepares outside Cactus (accounts, model access) is expected ready, not set up by the tool.
- **The session's rules and the journal's hooks go in the vendor's organization-level layer**, which user and project settings cannot override. A product without one gets its strongest layer, with its limits documented.
- **The AWS side does not change**: policies, requests, revocation and reports work the same.
- **Every prompt and tool call reaches the journal before it runs**, checked with a scripted model, alone and with the other agents.
- **Its network hosts** join the allowlist only for the sessions that use it.

## Cactus in Cactus

You can work on Cactus with an agent in a Cactus session: `cactus ~/cactus`. The agent edits, tests and commits as in any project.

**The risk**: if that checkout, or its virtual environment, is the one your machine runs Cactus from, the agent can change the code your next `cactus` command or Web UI start runs. Review its changes (`git status`, `git diff`, its commits, ignored or untracked files such as a virtual environment) before running Cactus again or `cactus-ui --stop && cactus-ui`. Or use [clone mode](git.md#clone-mode) (`--git clone=true`): the agent works on a copy, and its branches reach your checkout only when you approve them.

Inside the session:

- **Unit tests** run in a virtual environment in the workspace named differently from yours (`venv-container`). With the allowlist, keep `egress.packages` on for PyPI.
- **End-to-end and platform tests** run on the host: the container has no Docker.
- **Pushing**: the container has none of your git credentials. Push from the host, or give the session a token scoped to the repository ([Git security](git.md)).
- **The API port**: VS Code does not forward port 8420 from the container, so a server started there is not the host's; do not forward it by hand.

## What is tested where

Claude Code in VS Code is tested with every feature on WSL, Ubuntu and macOS (colima), attached both ways. Codex, Cursor and Kiro are experimental: covered by unit and end-to-end tests, not every feature everywhere ([Support status](agents-and-editors.md#support-status)). A report on an unlisted combination is a useful issue.

## Where help is most useful

Each is a pull request of its own; for a large one, open an issue first to agree on the design.

- **Agents, editors and sign-in**: Gemini CLI; JetBrains Gateway; the sign-in modes [above](#adding-a-sign-in-mode-an-agent-or-an-editor), and Claude on Bedrock's Mantle endpoint.
- **Closing the window at stop** outside WSL, with Cursor signed in and Kiro's workspace trusted ([Support status](agents-and-editors.md#support-status)); Kiro's own AI signed in inside the container, and Cursor's hooks in its window, checked in the editor, not only the end-to-end suite.
- **The container**: further hardening against reaching the host; the agent in a container of its own, apart from the editor's server, so it cannot drive the editor's channel to your machine ([Editors](design/container.md#editors)).
- **Live monitoring**: alerts outside the Web UI, VS Code and the terminal (e-mail, chat).
- **Sessions side by side**: telling a push from a fetch at stop; finding sessions sharing a git token by the token, not its `remotes`; following code one session wrote to AWS into the session that runs it ([Sessions side by side](design/container.md#sessions-side-by-side)).
- **The journal**: telling a forged record from a real one (today the agent can add records, not remove them).
- **The budget**: a limit over several sessions; real costs from the billing data, which arrives hours late.
- **The network allowlist** behind a real company proxy (`egress.upstream`), tested end to end.
- **The VS Code extension**: the Web UI's update banner, and an update that rebuilds it.
- **Usage limits**: resuming Cursor's and Kiro's own AI; waking a sleeping computer for a local resume (today it must be on, or the resume waits until it wakes); a remote resume past `remote.max_hours`, which today ends the session to be continued later.
- **Continuing remote sessions** from the phone or at a time while the computer is off (today a cactus process on it must run then), without giving anything in AWS the disk key ([Carrying a session on](design/remote.md#carrying-a-session-on)).
- **Remote sessions and Telegram** (experimental): the role way, and Kiro's and Cursor's CLIs on the instance, run for real; Telegram, its managed session bots and the companion on a real mobile device (the companion's page is hosted in S3 behind CloudFront, in the `remote.profile` account); answers from the mobile device for local sessions; Set up's network, NAT gateway and image run for real; whether the Spot service's use of the disk key can be narrowed ([How remote sessions work](design/remote.md)).

## Reporting a vulnerability

Report it privately on the repository's **Security** tab (**Report a vulnerability**), never in an issue. [SECURITY.md](../SECURITY.md) says what counts, what to include and what happens next. The fix is prepared in the advisory's private fork, not a public pull request ([how the maintainer handles it](development.md#handling-a-vulnerability-report)).
