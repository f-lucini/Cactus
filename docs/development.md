# Development

For people working on Cactus itself. Start with [AGENTS.md](../AGENTS.md), where things are, [Architecture and design](design/overview.md), the decisions and the [security invariants](design/overview.md#security-invariants), and [Contributing](contributing.md), what a change needs and the work still open. Each module's docstring explains its design.

**Topics**

- [Setting up](#setting-up)
- [Unit tests](#unit-tests)
- [End-to-end tests](#end-to-end-tests)
- [Web UI and extension tests](#web-ui-and-extension-tests)
- [Platform test runs](#platform-test-runs)
- [Working on the Web UI and the extension](#working-on-the-web-ui-and-the-extension)
- [Documentation site](#documentation-site)
- [CI security](#ci-security)
- [Releases](#releases)
- [Handling a vulnerability report](#handling-a-vulnerability-report)
- [Adding an agent, an editor or a platform](#adding-an-agent-an-editor-or-a-platform)

## Setting up

```bash
python3 -m venv venv && . venv/bin/activate
pip install -e '.[dev,ui]'          # the package `cactus` is the src/ directory itself
```

On Windows, inside WSL, as on Linux.

Working from a Cactus session: [Cactus in Cactus](contributing.md#cactus-in-cactus). What a pull request needs: [Contributing](contributing.md).

## Unit tests

```bash
pytest
```

Same on every platform, in seconds, with no Docker, AWS or model. AWS is stubbed with `botocore.stub.Stubber`, Docker faked in memory (`tests/conftest.py`), model calls given fixed answers. The egress proxy and the git credential helper run for real.

## End-to-end tests

Opt-in, with real Docker and the Dev Containers CLI (`npm install -g @devcontainers/cli`, which needs Node.js, or `npx`). A test missing what it needs is skipped, with the reason.

```bash
CACTUS_E2E=1 pytest tests/e2e -v -s                        # everything this machine can run
CACTUS_E2E=1 pytest tests/e2e -m "not aws" -v -s           # without an AWS login
CACTUS_E2E=1 CACTUS_E2E_MODEL=1 pytest tests/e2e -m model -v -s
```

| File | Checks | Needs |
|---|---|---|
| `test_platform_e2e.py` | The platform's basics, with `docker run`: a read-only file blocks a socket path, internal networks have no route out, host-user files are readable in a container, the time zone exists. On WSL, UNC paths and PowerShell | Docker |
| `test_no_aws_git_e2e.py` | A `-p none` session: confinement. Git reads only the session's config, serves the token for allowed repositories only, ignores a planted `~/.gitconfig`. The token is deleted at stop | Docker, Dev Containers CLI |
| `test_egress_e2e.py` | An allowlist session: allowed hosts answer, others get the proxy's 403, there is no route around the proxy, refusals are logged, stop removes the proxy. With AWS, the CLI reaches STS through it | + internet; `aws` for the last class |
| `test_devcontainer_e2e.py` | The default AWS session: identity, profiles, read-only mounts, rotation, `cactus-perm` round trip, stop | + `aws sso login` (`aws` marker) |
| `test_agents_e2e.py` | The real Claude Code and Codex CLIs (`agent_cli: true`), driven by a scripted model in the container (`mock_models.py`: no account, no tokens). Each prompt and tool call reaches the host's journal before it runs. A rewritten or truncated transcript is caught. Nothing runs while the session process is paused (POSIX). Codex uses the container as its sandbox. With no agent in Cursor, only the hooks for Cursor's own AI are in the container, and its records reach the journal. With Kiro installed, Cactus starts Kiro's container, and sshd answers over `docker exec` with nothing listening and no forwarding back | Docker, Dev Containers CLI; Kiro and the internet for the last test (`network`) |
| `test_sandbox_tools_e2e.py` | The analysis sandbox's Claude CLI, signed in on Bedrock, offers the model no tool but the one that returns its answer; no model call | Docker |
| `test_analysis_e2e.py` | The analysis sandbox with the real model: the monitor's schema, and the sandbox behind its egress proxy | + a Claude login (and a Codex login for the Codex sandbox), `CACTUS_E2E_MODEL=1` |
| `test_budget_e2e.py` | The real Claude Code CLI on a scripted model passes a 10-token budget. Without `enforce`: one alert, and the session runs on. With `enforce`: the session stops itself and leaves nothing behind | Docker, Dev Containers CLI |
| `test_cli_flags_e2e.py` | One `-p none` session with every start flag (`--agent` both, `-w tool=`/`ext=` added and left out, `--egress allow=`/`deny=`/`packages=false`, `--git token=`/`identity=`/`host_config=`), each effect checked in the container | + internet for the proxy's answers (`network`) |
| `test_lifecycle_e2e.py` | `cactus stop` after the session process was killed cleans up everything. The git review at stop reports hooks and config planted during the session | Docker, Dev Containers CLI |
| `test_ui_server_e2e.py` | `cactus-ui` as a real process: health, token, 401s, a session started through the API comes up, `--stop` ends the server and its session. The desktop shortcut on each platform | + the `ui` extra |
| `test_api_permissions_e2e.py` | A session started through the Web UI API, with permission requests answered there for real: deny, approve (new credentials, the call now allowed), edit before approving, always (saved for the workspace, back after a restart). The probes are EC2 `--dry-run` calls. With `aws_write`: taking a grant back makes AWS refuse the old credentials | `aws` |
| `test_permission_checks_aws_e2e.py` | IAM Access Analyzer's real findings on a broad request. An approved escalation action still refused by the guard's explicit deny. With `aws_write`: credentials taken back, refused by AWS | `aws` |
| `test_multi_profile_aws_e2e.py` | Two profiles in one session: both delivered, each the session role, `default_profile` honoured, a grant widens only its profile | `aws` |
| `test_scan_e2e.py` | `cactus scan` finds the session's calls in CloudTrail (waits up to 20 minutes for delivery). With `model`: the analysis on Bedrock (`CACTUS_E2E_BEDROCK_PROFILE`) | `aws`, `slow` |

`CACTUS_E2E_PROFILE` sets the profile (default `default`), `CACTUS_E2E_ROLE` the role (default: the one your `~/.cactus/cactus.yaml` assumes for that profile, else `CactusAgentRole`). AWS calls are `sts:GetCallerIdentity` and `sts:AssumeRole`, EC2 calls with `--dry-run`, IAM calls that are refused or read, and IAM Access Analyzer's `ValidatePolicy` and `CheckAccessNotGranted` (the latter billed per call): nothing is created. With `CACTUS_E2E_AWS_WRITE=1` (marker `aws_write`), the tests that take credentials back also put an inline policy on the cactus role, and remove it afterwards. `CACTUS_E2E_SLOW=1` (marker `slow`) runs the tests that wait for CloudTrail. The markers `wsl`, `macos` and `linux` select platform-specific tests. The tests use the real `~/.cactus`, and remove what they create. Run the whole set on each platform you ship to.

The unit tests and the end-to-end set without AWS (`-m "not aws"`) pass on:

| Platform | Tested on |
|---|---|
| Windows, inside WSL | Windows with WSL 2 and Ubuntu, Docker Engine inside WSL |
| macOS | macOS 26.7 (Apple M1), colima 0.10.3 (Docker Engine 29.5.2) with the Docker CLI 29.8.1, Python 3.13 |
| Linux | Ubuntu 24.04 LTS, Docker Engine 29.8.1, Python 3.12 |

On macOS, colima shares only your home directory with containers, but pytest's temporary directories are under `/var/folders`: add `--basetemp ~/e2e-tmp` to the e2e command.

On Podman, the confinement checks read capabilities as the kernel sees them ([Known differences](platforms.md#known-differences)).

## Web UI and extension tests

**The Web UI** (`tests/ui/`): the real server and Playwright's Chromium. The tests cover:

- sign-in, and the API refusing what it must refuse;
- every page;
- the session form against the config's defaults;
- Settings saved to the file;
- the documentation;
- notifications, reports, permissions;
- a real `-p none` session started and stopped from the form.

The server runs with a temporary home and made-up AWS profiles. On a failure, screenshots and the console go to `CACTUS_UI_ARTIFACTS`.

```bash
pip install playwright && python -m playwright install --with-deps chromium
(cd ui/web && npm ci && npm run build)
CACTUS_UI_TESTS=1 pytest tests/ui -m "not aws" -v -rs
```

**The VS Code extension** (`ui/vscode-extension/src/test/`): the extension in a real VS Code (downloaded into `.vscode-test/`) against the real server. The tests cover:

- activation and the commands;
- a server that cannot prove it holds the token, which gets nothing, and a changed `cactus.apiUrl`, checked before the token goes there;
- version notices;
- reports;
- permissions (with `CACTUS_E2E_PROFILE`; taking a grant back also needs `CACTUS_E2E_AWS_WRITE=1`);
- a real session started, stopped and started again, and the events of sessions started elsewhere;
- reconnecting after a server restart.

```bash
cd ui/vscode-extension && npm ci
CACTUS_EXT_TESTS=1 CACTUS_PYTHON=$(command -v python) CACTUS_EXT_ARTIFACTS=/tmp/ext xvfb-run -a npm test
```

On Windows (VS Code on Windows, Cactus in WSL), also set `CACTUS_WSL_DISTRO` to the distribution, and `CACTUS_PYTHON` to the Python path inside it. To run the same tests in Cursor or Kiro, set `CACTUS_EXT_EDITOR` to the editor's executable. Without `CACTUS_EXT_TESTS=1`, `npm test` only compiles. The test runner (mocha 12) needs Node.js 20.19 or 22.12 and later, and VS Code 1.101 or later.

## Evaluating the AI analysis

The report's analysis prompt (`src/sandbox/system-prompt.md`) and the model each engine runs are checked against made-up sessions, clean ones and ones with destructive, insecure, hidden or injected content, in [`tests/analysis_eval/`](../tests/analysis_eval/README.md). It is not a test suite: run it only after changing the prompt, its schema, the evidence or a model, and compare with the results recorded in its README. The Claude engine runs on your login; Nova costs a few US cents on a Bedrock profile you choose.

## Platform test runs

GitHub's Linux runner runs, at every push and pull request, what Linux alone can tell without AWS or a desktop: the unit tests, the type checks, the static analysis, the end-to-end set on real Docker, the Web UI's browser tests and the extension's tests in VS Code (`.github/workflows/tests.yml`).

Everything else (the extension in Cursor and Kiro, the desktop checks with every agent in every editor, the AWS scenarios, WSL and macOS) runs on throwaway machines: native Ubuntu and Windows with Cactus in WSL on AWS Spot, macOS on a Scaleway Mac mini or an EC2 Mac. [`tests/infra/`](../tests/infra/README.md) creates them, and its `full-run.sh` runs everything and collects JUnit results and coverage. These runs are not needed for a contribution: they are for changes to what differs between platforms and devices, and before a release.

They cost money: run them on purpose, with a profile you choose, after looking up the cost. A Mac (EC2, or the cheaper Scaleway, whose availability is limited and which does not accept prepaid cards) is billed 24 hours at least.

## Working on the Web UI and the extension

Type-check both:

```bash
npx tsc --noEmit -p ui/web
npx tsc --noEmit -p ui/vscode-extension
```

**Web UI** (`ui/web/src`): run `npm run build` in `ui/web` and hard-reload. The server picks up a new build without a restart.

When the Web UI or the extension needs an API change, raise together `API_REVISION` in `api/main.py`, `REQUIRED_API_REVISION` in `ui/web/src/App.tsx` and the `cactus-api-revision` tag in `ui/web/index.html` (a test checks they agree). An older server then asks for a restart, an older page for a rebuild.

For hot reload, `npm run dev` serves on `http://localhost:3000` and passes API calls to the Web UI port. Start the server on a fixed port, allowing the dev page (otherwise the API accepts only its own):

```bash
CACTUS_UI_PORT=8421 CACTUS_DEV_ORIGIN=http://localhost:3000 cactus-ui --no-browser
```

Sign the dev page in with the address from `cactus-ui --url`, port changed to 3000.

**API** (`api/`): restart after a change, with `cactus-ui --stop && cactus-ui --no-browser`. `curl http://127.0.0.1:8420/api/health` is public. The rest needs the token, new at every server start:

```bash
curl -H "Authorization: Bearer $(cat ~/.cactus/api-token)" http://127.0.0.1:8420/api/sessions
```

The OpenAPI schema is at `/api/openapi.json`. There is no Swagger page: it would load CDN scripts into the origin that holds the token.

**Extension** (`ui/vscode-extension/src`): `npm run compile`, or `npm run package` and `code --install-extension cactus-*.vsix --force`, then **Developer: Reload Window**. To debug, open `ui/vscode-extension` in VS Code and press F5.

## Documentation site

The Web UI's Documentation page can also be built on its own as a static site, without the sidebar or the API, for GitHub Pages. The local Web UI is unchanged: it keeps reading the API.

Build it and look at it before publishing:

```bash
python -m api.docs_site --serve 8000      # builds into ui/web/dist-docs, then http://127.0.0.1:8000
```

`--repository https://github.com/<owner>/<repo>` makes the links to repository files (`src/cli.py`) open on GitHub, at `--ref` (default `main`). Without it those links do nothing. `--data-only` rewrites only the pages, after a change to the Markdown, without npm. The site's paths are relative, so it works at `https://<owner>.github.io/<repo>/` as at the preview's root.

The pages and the search come from the same code as the API's (`api/routes/docs.py`), written once as JSON. The search runs in the browser (`ui/web/src/docs-site/search.ts`) and follows the API's: change both together. `tests/test_docs_site.py` checks that the site holds the API's pages and nothing of the host.

To publish: in the GitHub repository, **Settings → Pages → Source: GitHub Actions**. `.github/workflows/docs-site.yml` then builds and deploys the site at every push to `main` that touches the documentation or the Web UI. Run it manually from the Actions tab.

## CI security

The workflows in `.github/workflows` run code from pull requests, so they hold nothing worth stealing, and what they run is pinned:

- **No secrets and a read-only token.** `tests.yml` and `security.yml` get `contents: read` and no secrets, and `actions/checkout` does not leave the token in `.git/config`, where the code under test could read it. Only CodeQL's job may write, to code scanning (it reads the code and runs none of it), and the documentation site's deploy job, to Pages, from the `github-pages` environment. A step that needs a secret or a write permission goes in a workflow of its own that never runs a pull request's code: never `pull_request_target` or `workflow_run` with a checkout of the pull request.
- **No cache.** A cache written by one run is read by the next, on other branches too; the installs take a minute without one.
- **Pinned.** Actions by full commit SHA, with the release in a comment; Dependabot (`.github/dependabot.yml`) proposes the updates once a month, for releases at least a week old: read the actions' release notes before merging. The analysers, Playwright and the Dev Containers CLI by version; npm packages from the lock files, with `--ignore-scripts` (no package's install script is needed to build or test). Cactus's own Python dependencies are installed from `pyproject.toml`'s ranges, as users install them, so the runner tests what users get.
- **Checked.** The static analysis job runs `zizmor` on the workflows. Change a workflow only with it clean. `security.yml` adds CodeQL (Python, TypeScript, the workflows; not the tests) at every pull request, every push to `main` and weekly, and, on a pull request, the dependency review: a dependency it adds or changes with a known vulnerability of high severity or more fails it. CodeQL's alerts are in the **Security** tab; one that is a false positive is dismissed there with its reason, as `# nosec` marks bandit's.
- **Not removed unnoticed.** A pull request runs its own copy of the workflows, so it can change what they check. Three things keep that visible: the required checks are named jobs, so one that disappears or is renamed leaves the pull request waiting (and CodeQL's results are required by their own rule); `.github/CODEOWNERS` makes the maintainer's approval required for a change to the workflows, the release signers or an analyser's configuration (`pyproject.toml`, `.hadolint.yaml`); and the static analysis job marks, on the pull request's diff, every line that silences a check (`nosec`, `nosemgrep`, `noqa`, …) and every change to those files.

Once, in the repository's settings on GitHub:

| Where | What |
|---|---|
| Actions → General | Workflow permissions: **Read repository contents**, and **Allow GitHub Actions to create and approve pull requests** off. Fork pull request workflows: approval required for every outside contributor. Actions allowed: GitHub's own, pinned to a full-length commit SHA. |
| Rules → Rulesets | Two on `main`. **Checks**, with nobody on the bypass list: pull requests only; every job of `tests.yml` and the dependency review of `security.yml` required as status checks from GitHub Actions, the branch up to date before merging; **Require code scanning results** for CodeQL (security alerts high or higher, all alerts errors); no force push or deletion. **Review**: one approval, **Require review from Code Owners**, stale approvals dismissed on a new push, with the repository admin allowed to bypass it for pull requests only (nobody can approve their own pull request). On tags `v*`: no update or deletion ([Releases](#releases)). |
| Environments → `github-pages` | Deployment branches: `main` only. |
| Code security | The dependency graph, Dependabot alerts and security updates, secret scanning with push protection, CodeQL's default setup **off** (`security.yml` is its advanced setup), and private vulnerability reporting ([below](#handling-a-vulnerability-report)). |

The settings' names change from time to time on GitHub's side: what matters is what each row asks for.

## Releases

A release is a signed tag `vX.Y.Z` on `main` and a GitHub release for it. `cactus update` installs only a tag signed by a key in `.github/release-signers` of the version the user already has, so that file must list the release key before the first signed release goes out.

Once, the release key (an SSH key used only for this, with a passphrase):

```bash
ssh-keygen -t ed25519 -f ~/.ssh/cactus-release -C cactus-release
echo "release@cactus namespaces=\"git\" $(cat ~/.ssh/cactus-release.pub)" > .github/release-signers
git add .github/release-signers && git commit -m "chore(release): the release signing key"
```

Each release:

1. Set the version in `pyproject.toml` and `src/__init__.py`, update [Where help is most useful](contributing.md#where-help-is-most-useful) for what the release does, commit.
2. Tag it, signed: `git -c gpg.format=ssh -c user.signingkey="$HOME/.ssh/cactus-release" tag -s v0.3.0 -m "Cactus 0.3.0"`, check it with `git -c gpg.ssh.allowedSignersFile=.github/release-signers verify-tag v0.3.0`, push `main` and the tag.
3. On GitHub, make a release from the tag. Its notes **start with the main changes as bullets**: the Web UI's banner and Updates page show the first six, as plain text, so each bullet stands alone. A release that fixes a vulnerability has a `## Security` heading, which marks it as a security fix everywhere; say there what was fixed and which versions are affected, not how to exploit it. Drafts and pre-releases are never offered.

Never move or delete a published tag: `cactus update` refuses a release tag that changed. A mistake gets a new version. To change the release key, add the new one to `.github/release-signers` in a release signed with the old one, then sign with the new one from the next release; remove the old one later.

## Handling a vulnerability report

Reports arrive privately on the repository's **Security** tab: turn on **Settings → Code security → Private vulnerability reporting**. [SECURITY.md](../SECURITY.md) is what reporters are promised.

1. Acknowledge the report as soon as possible; agree on the severity with the reporter.
2. Fix it in the advisory's temporary private fork, with its tests. Commit messages and the fix's pull request say what changed, not how to exploit it.
3. Release it (above) with a `## Security` section in the notes, then publish the advisory the same day, with a CVE from GitHub when the impact warrants one, and the reporter's credit unless they declined.
4. A vulnerability reported in a public issue: edit the issue down to a pointer to SECURITY.md (or delete it), and carry on privately.

## Adding an agent, an editor or a platform

| To add | Where | What it takes |
|---|---|---|
| A coding agent | An `Agent` record in [src/agents.py](../src/agents.py), its managed files in `managed_files`, its transcript parser in `report.collect_chat` | Its extension, state directory, managed directory (instructions, the journal's two hooks, Bedrock), transcript globs, login file and its ranking in `login.py`, sign-in hosts. Managed file names must differ between agents: a session with several shares one context directory. Check it with a scripted model, alone and with the others, as `tests/e2e/test_agents_e2e.py` does |
| A sign-in mode | `AUTH_MODES` and the Bedrock pattern in `agents.py`, `_start_agent_auth` in `session.py` | Short-lived credentials, delivered read-only and renewed, never a copy of host credential files. What the user prepares outside Cactus (accounts, model access) is expected ready, not set up by the tool |
| An editor | An `Editor` record in [src/launcher.py](../src/launcher.py) | Its command, how it attaches (its Dev Containers extension's URI, or SSH through [src/sshremote.py](../src/sshremote.py)), its server's directory (for the session window's extension in the Dockerfile), its window title, the hosts its server downloads from |
| A platform | [src/host.py](../src/host.py) | Detection, and what differs: paths the editor sees, the time zone, window handling. Add its checks to `tests/e2e/test_platform_e2e.py` |
