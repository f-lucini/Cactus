# Contributing

Issues and pull requests are welcome. This page says what a change needs and where help is most useful. Setup, tests and conventions are in [Development](development.md).

**In short:**

1. Run the unit tests (`pytest`), and the end-to-end tests if you touch the container, an agent, an editor or a platform.
2. Run every [static analyser](#static-analysis) and fix what it finds.
3. Sign off each commit (`git commit -s`), with a conventional prefix.
4. Open a pull request that does one thing and says why.

Found a vulnerability? Do not open an issue: [report it privately](#reporting-a-vulnerability).

## Tests for a change

- **On your own platform.** Run the unit tests for every change: seconds, no Docker, AWS or model ([Unit tests](development.md#unit-tests)). Add an end-to-end test for anything that touches the container, an agent, an editor or a platform ([End-to-end tests](development.md#end-to-end-tests)). Say in the pull request which platform you ran them on.
- **On GitHub's Linux runner.** It runs at every push and pull request (`.github/workflows/tests.yml`), and every check is required to merge:
  - the unit tests and the type checks;
  - the [static analysis](#static-analysis);
  - CodeQL, and the review of the dependencies the pull request adds;
  - the sign-off of its commits;
  - the end-to-end set without AWS, on real Docker;
  - the Web UI's browser tests, a live session included;
  - the extension's tests in VS Code.
- **The platform runs** ([tests/infra](../tests/infra/README.md): Ubuntu and WSL on AWS, macOS on a Scaleway Mac mini) are not needed for a contribution. They are worth their cost for a change to what differs from one platform or device to another: the container engine, how an editor attaches and closes, the host's paths, processes and desktop. The maintainer runs them before a release. The rules for running them are in [Platform test runs](development.md#platform-test-runs).
- **AWS and paid infrastructure.** Tests that need AWS create nothing, apart from the opt-in inline policy they remove afterwards ([What the AWS tests call](development.md#what-the-aws-tests-call)). Tests on paid infrastructure run only on purpose.

## Static analysis

Standard open-source analysers, configured in the repository (`pyproject.toml`, `.hadolint.yaml`). Install them in a virtual environment of their own, apart from Cactus's: semgrep pins libraries the Web UI's server also uses.

```bash
python3 -m venv ~/venv-lint && ~/venv-lint/bin/pip install ruff bandit pip-audit semgrep cfn-lint shellcheck-py hadolint-py zizmor
export PATH=~/venv-lint/bin:$PATH
```

Then, from the repository's root, each should report nothing:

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

- **What the runner checks.** GitHub's runner checks all of these but the audits and semgrep. Their findings change with each day's advisories. A pull request that fails the runner's checks cannot be merged.
- **Fix, or mark with a reason.** Fix a finding. If it is a false positive, mark it on its line, with the reason first:

  | Analyser | Mark |
  |---|---|
  | bandit | `# <reason>  # nosec B108` |
  | semgrep | `# nosemgrep: <rule>` on the line above |
  | shellcheck | `# shellcheck disable=SC2016` |
  | zizmor | `# zizmor: ignore[<audit>]` |

- **Marks are reviewed.** On GitHub, the lines a pull request adds that silence a check are marked on its diff for the review. So are its changes to the workflows or to the analysers' configuration. They are allowed, but each needs its reason.
- **`subprocess` notices.** Bandit's notices about `subprocess` are skipped in `pyproject.toml`. Cactus runs docker, git and the editors with argument lists, never through a shell.

## Issues and pull requests

- **An issue** says the platform, container engine, agent and editor, what you ran, and what you expected. Logs help: `~/.cactus/api.log` for the Web UI, the session's terminal output, the editor's Dev Containers log. Remove account ids, user names and tokens first.
- **Each commit is signed off** (`git commit -s`). Its `Signed-off-by:` line, with the commit's author name and email, certifies the [Developer Certificate of Origin](https://developercert.org/). That means you wrote the change, or otherwise have the right to submit it under the project's license, the [Apache License 2.0](../LICENSE). A check on the pull request refuses a commit without it. `git rebase --signoff main` adds it to the commits you already made.
- **A pull request does one thing.** It says why in its description. It keeps the user guide, the design pages and the tests in step with the code. Commits use conventional prefixes (`feat(area): …`, `fix(area): …`, `docs(area): …`).
- **Security first.** A change must keep the [security invariants](design/overview.md#security-invariants). Your credentials and configuration never reach the container. Whatever the container writes is hostile input to the host. Only you approve a wider policy. Checks warn; they never decide for you.
- **Simple, but secure.** The simplest design that keeps the invariants wins. A change that needs a new listener, service, daemon or dependency says what needs it. A design that needs more complexity is proposed in an issue, with its options, before it is built.
- **Design decisions change on purpose**, not along the way ([Architecture and design](design/overview.md), including [what Cactus does not do](design/overview.md#what-cactus-does-not-do)). A pull request that finds one wrong or impossible says why, and what it proposes instead.
- **Done** means three things. The tests above pass. The user guide and the design pages say what the code does. The pull request says what was built, how it was tested and its known limits.

## Adding a sign-in mode, an agent or an editor

Not every way to sign in is supported yet. Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container and LLM gateways are not. Nor is every agent or editor. Each is a short description in the code, so adding one is mostly a matter of filling it in ([where the code goes](development.md#adding-an-agent-an-editor-or-a-platform)). The rules:

- **Credentials are short-lived and delivered read-only.** The host renews them. They are never a copy of host credential files. What the user prepares outside Cactus (accounts, model access) is expected ready, not set up by the tool.
- **Rules and hooks go in the vendor's organization-level layer.** That covers the session's rules and the journal's hooks. User and project settings cannot override that layer. A product that has none gets the strongest layer it offers, and its limits are documented.
- **The AWS side does not change.** Policies, requests, revocation and reports work the same whatever the agent or editor.
- **Every prompt and tool call reaches the journal before it runs.** Check it with a scripted model, alone and with the other agents.
- **Its network hosts** are added to the allowlist only for the sessions that use it.

## Cactus in Cactus

You can work on Cactus with an agent in a Cactus session. Start one on your checkout: `cactus ~/cactus`. The agent edits, tests and commits there as in any project.

**The risk.** If that checkout, or the virtual environment inside it, is the one your machine runs Cactus from, the agent can change the code your next `cactus` command or Web UI start runs. Two ways to handle it:

- **Review before you run Cactus again.** Check the agent's changes (`git status`, `git diff`, its commits, and what git does not track). Do it before any `cactus` command and before `cactus-ui --stop && cactus-ui`.
- **Or use [clone mode](git.md#clone-mode)** (`--git clone=true`). The agent works on a copy, and its branches reach your checkout only when you approve them.

Inside the session:

- **Unit tests** work in a virtual environment in the workspace. Name it differently from yours, such as `venv-container`. With the allowlist, keep `egress.packages` on for PyPI.
- **The end-to-end and platform tests** run on the host: the container has no Docker.
- **Pushing.** The container has none of your git credentials. Push from the host, or give the session a token scoped to the repository ([Git security](git.md)).
- **The API port.** VS Code does not forward port 8420 from the container, so a server started there is not the host's. Do not forward it by hand.

## What is tested where

- **Claude Code in VS Code** is tested with every feature on every platform: WSL, Ubuntu and macOS with colima.
- **Codex, Cursor and Kiro are experimental.** Unit and end-to-end tests cover them, but not with every feature on every platform ([Support status](agents-and-editors.md#support-status)).
- **Reports welcome.** What works or fails on a combination not listed there is a useful issue in itself.

## Where help is most useful

What Cactus does not do yet, or has not been checked on yet. Each is a pull request of its own. For a large one, open an issue first to agree on the design.

- **Agents, editors and sign-in**: Gemini CLI; JetBrains Gateway; the sign-in modes listed [above](#adding-a-sign-in-mode-an-agent-or-an-editor), and Claude on Bedrock's Mantle endpoint.
- **Closing the window at stop** outside WSL, with Cursor signed in and Kiro's workspace trusted ([Support status](agents-and-editors.md#support-status)).
- **Editors' own AI, checked in the editor**: Kiro's own AI signed in inside the container, and Cursor's hooks in its window. Today only the end-to-end suite checks them.
- **The container**: further hardening against reaching the host.
- **Live monitoring**: alerts outside the Web UI, VS Code and the terminal (e-mail, chat).
- **Sessions side by side**: telling a push from a fetch in the review at stop; finding two sessions that share a git token by the token, not by its `remotes`; following code another session wrote to AWS into the session that runs it ([Sessions side by side](design/container.md#sessions-side-by-side)).
- **The journal**: telling a record the agent forged from a real one. Today it can add records, not remove them.
- **The budget**: a limit over several sessions; real costs from the billing data, which arrives hours late.
- **The network allowlist** behind a real company proxy (`egress.upstream`), tested end to end.
- **The VS Code extension**: the update banner the Web UI has, and an update that rebuilds it.
- **Remote sessions and Telegram** (experimental):
  - the role way, and Kiro's and Cursor's CLIs on the instance, run for real;
  - Telegram, its managed session bots and the companion (its page on Telegram Serverless) on a real mobile device;
  - answers from the mobile device for local sessions;
  - Set up's network, NAT gateway and image, run for real;
  - whether the Spot service's use of the disk key can be narrowed ([How remote sessions work](design/remote.md)).

## Reporting a vulnerability

Not in an issue: report it privately, on the repository's **Security** tab (**Report a vulnerability**).

- **[SECURITY.md](../SECURITY.md)** says what counts, what to include and what happens next.
- **The fix** is prepared in the advisory's private fork, not in a public pull request.
- **How the maintainer handles it**: [Handling a vulnerability report](development.md#handling-a-vulnerability-report).
