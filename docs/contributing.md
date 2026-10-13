# Contributing

Issues and pull requests are welcome. Setup, tests and conventions are in [Development](development.md); this page says where help is most useful and what a change needs.

**Topics**

- [What is tested where](#what-is-tested-where)
- [Reporting a vulnerability](#reporting-a-vulnerability)
- [Issues and pull requests](#issues-and-pull-requests)
- [Tests for a change](#tests-for-a-change)
- [Static analysis](#static-analysis)
- [Adding a sign-in mode, an agent or an editor](#adding-a-sign-in-mode-an-agent-or-an-editor)
- [Cactus in Cactus](#cactus-in-cactus)

## What is tested where

Claude Code in VS Code is tested with every feature on every platform: WSL, Ubuntu and macOS with colima. Codex, Cursor and Kiro are experimental: covered by unit and end-to-end tests, but not with every feature on every platform ([Support status](agents-and-editors.md#support-status)). A report of what works or fails on a combination not listed there is a useful issue in itself.

## Reporting a vulnerability

Not in an issue: report it privately, on the repository's **Security** tab (**Report a vulnerability**). [SECURITY.md](../SECURITY.md) says what counts, what to include and what happens next. A fix for a reported vulnerability is prepared in the advisory's private fork, not in a public pull request.

## Issues and pull requests

- **An issue** says the platform, container engine, agent and editor, what you ran, and what you expected. Logs help: `~/.cactus/api.log` for the Web UI, the session's terminal output, the editor's Dev Containers log. Remove account ids, user names and tokens first.
- **A pull request** does one thing, says why in its description, and keeps the user guide, the design pages and the tests in step with the code. Commits use conventional prefixes (`feat(area): …`, `fix(area): …`, `docs(area): …`).
- **Security first.** A change must keep the security invariants: your credentials and configuration never reach the container, whatever the container writes is hostile input to the host, and only you approve a wider policy. Checks warn; they never decide for you. A change that needs a new listener, service or dependency says what needs it.

## Tests for a change

- **On your own platform**: the unit tests for every change (seconds, no Docker, AWS or model: [Unit tests](development.md#unit-tests)), and an end-to-end test for anything that touches the container, an agent, an editor or a platform ([End-to-end tests](development.md#end-to-end-tests)). Say in the pull request which platform you ran them on.
- **On GitHub's Linux runner**, at every push and pull request, and all required to merge (`.github/workflows/tests.yml`): the unit tests and the type checks, the [static analysis](#static-analysis), the end-to-end set without AWS on real Docker, the Web UI's browser tests (a live session included) and the extension's tests in VS Code.
- **The platform runs** ([tests/infra](../tests/infra/README.md): Ubuntu and WSL on AWS, macOS on a Scaleway Mac mini) are not needed for a contribution. They are worth their cost for a change to what differs from one platform or device to another (the container engine, how an editor attaches and closes, the host's paths, processes and desktop), and the maintainer runs them before a release.
- Tests that need AWS create nothing and use only `sts:GetCallerIdentity` and `sts:AssumeRole`; tests on paid infrastructure run only on purpose.

## Static analysis

Standard open-source analysers, configured in the repository (`pyproject.toml`, `.hadolint.yaml`). Install them in a virtual environment of their own, apart from Cactus's (semgrep pins libraries the Web UI's server also uses):

```bash
python3 -m venv ~/venv-lint && ~/venv-lint/bin/pip install ruff bandit pip-audit semgrep cfn-lint shellcheck-py hadolint-py zizmor
export PATH=~/venv-lint/bin:$PATH
```

Then, from the repository's root, each should report nothing (GitHub's runner checks all but the audits and semgrep, whose findings change with each day's advisories):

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

A finding is fixed, or, when it is a false positive, marked on its line with the reason first: `# <reason>  # nosec B108` (bandit), `# nosemgrep: <rule>` on the line above (semgrep), `# shellcheck disable=SC2016` (shellcheck), `# zizmor: ignore[<audit>]` (zizmor). Bandit's notices about `subprocess` are skipped in `pyproject.toml`: Cactus runs docker, git and the editors with argument lists, never through a shell. Packaging the extension (`npx vsce package`) needs Node.js 22 or later.

## Adding a sign-in mode, an agent or an editor

Not every way to sign in is supported yet: Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container and LLM gateways are not. Nor is every agent or editor. Each is a short description in the code, so adding one is mostly a matter of filling it in ([Adding an agent, an editor or a platform](development.md#adding-an-agent-an-editor-or-a-platform)), with these rules:

- **Credentials are short-lived and delivered read-only**, renewed by the host, never a copy of host credential files. What the user prepares outside Cactus (accounts, model access) is expected ready, not set up by the tool.
- **The session's rules and the journal's hooks go in the vendor's organization-level layer**, which user and project settings cannot override. A product that has none gets the strongest layer it offers, and its limits are documented.
- **The AWS side does not change**: policies, requests, revocation and reports work the same whatever the agent or editor.
- **Every prompt and tool call reaches the journal before it runs**, checked with a scripted model, alone and with the other agents.
- **Its network hosts** are added to the allowlist only for the sessions that use it.

## Cactus in Cactus

You can work on Cactus with an agent in a Cactus session: start one on your checkout, `cactus ~/cactus`. The agent edits, tests and commits there as in any project.

One risk to keep in mind: if that checkout, or the virtual environment inside it, is the one your machine runs Cactus from, the agent can change the code your next `cactus` command or Web UI start runs. Review the agent's changes (`git status`, `git diff`, its commits, and what git does not track) before you run Cactus again and before `cactus-ui --stop && cactus-ui`, or start it in [clone mode](git.md#clone-mode) (`--git clone=true`): the agent works on a copy, and its branches reach your checkout only when you approve them.

Inside the session:

- **Unit tests** work in a virtual environment in the workspace (name it differently from yours, such as `venv-container`); with the allowlist, keep `egress.packages` on for PyPI.
- **The end-to-end and platform tests** run on the host: the container has no Docker.
- **Pushing**: the container has none of your git credentials. Push from the host, or give the session a token scoped to the repository ([Git security](git.md)).
- **The API port**: VS Code does not forward port 8420 from the container, so a server started there is not the host's. Do not forward it by hand.
