# Development

For people working on Cactus itself. Read [AGENTS.md](../AGENTS.md), the [security invariants](design/overview.md#security-invariants) and [Contributing](contributing.md) first; each module's docstring explains its design.

## Setting up

```bash
python3 -m venv venv && . venv/bin/activate
pip install -e '.[dev,ui]'          # the package `cactus` is the src/ directory itself
```

On Windows, work inside WSL, as on Linux. From a Cactus session: [Cactus in Cactus](contributing.md#cactus-in-cactus).

## Unit tests

```bash
pytest
```

Seconds, with no Docker, AWS or model: AWS stubbed with `botocore.stub.Stubber`, Docker faked in memory (`tests/conftest.py`), fixed model answers. The egress proxy and git credential helper run for real.

### Functional tests on AWS Emulator

`tests/functional/` (part of `pytest`) runs Cactus's AWS side end to end on [AWS Emulator](https://docs.aws.amazon.com/emulator/latest/userguide/what-is-service.html), AWS's own local emulator of its APIs: no account, nothing sent to AWS: `cactus setup` deploying the Athena stack, and sessions from start to stop on the emulator's IAM user (a session token of its keys, scoped as any IAM user's). The session scenarios first ask the emulator for `sts:GetScopedCredentials` and are skipped, saying so, while it does not implement it (1.0.545, November 2026: *unknown action*); until then the unit tests (stubbed STS) and the `aws` end-to-end tests (real STS) cover sessions.

Each test starts an emulator of its own on a free port of 127.0.0.1, with its keys and certificate under the test's tmp directory and telemetry off, and stops it at the end; your `~/.aws` and environment are never used. Where the emulator comes from:

```bash
# Debian, Ubuntu, WSL: the latest release, its signature checked, extracted without root
export CACTUS_AWS_EMULATOR=$(tests/functional/get-aws-emulator.sh)
pytest tests/functional
```

The latest release is what AWS recommends: security fixes go only there. If a new one changes the results, hold on to the one before while you look (`get-aws-emulator.sh ~/.local/aws-emulator 1.0.365`, versions in [versions.json](https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS/versions.json)): a release can fix a response the tests relied on, so the test may be the one to change. Its Linux package installed (`aws-emulator` on `PATH`) works as well. On macOS and Windows, build the image named `aws-emulator` from the [user guide's Dockerfile](https://docs.aws.amazon.com/emulator/latest/userguide/getting-started-docker.html): the tests run it with `docker run` (on macOS with colima, add `--basetemp ~/emulator-tmp`, as for the end-to-end tests). Without any of them the tests are skipped. GitHub's Linux runner gets the emulator with the script above.

What the emulator does not promise: it does not evaluate IAM as AWS does (its guide says not to use it to test security; today, for instance, it refuses an S3 or IAM write outside the session policy but not an EC2 one), its CloudTrail records IAM, STS and CloudFormation calls but not S3's, and it holds one account (`000000000000`) and one region. A passing test here says Cactus asks AWS for the right things and handles the answers; what a policy really allows or refuses stays with the `aws` end-to-end tests below.

## End-to-end tests

Opt-in, with real Docker and the Dev Containers CLI (`npm install -g @devcontainers/cli`, or `npx`). A test missing what it needs is skipped, with the reason. On macOS, colima shares only your home, not pytest's `/var/folders`: add `--basetemp ~/e2e-tmp`.

```bash
CACTUS_E2E=1 pytest tests/e2e -v -s                        # everything this machine can run
CACTUS_E2E=1 pytest tests/e2e -m "not aws" -v -s           # without an AWS login
CACTUS_E2E=1 CACTUS_E2E_MODEL=1 pytest tests/e2e -m model -v -s
```

| File | Checks | Needs |
|---|---|---|
| `test_platform_e2e.py` | Platform basics with `docker run`: a read-only file blocks a socket path, internal networks have no route out, host-user files are readable, the time zone; on WSL, UNC paths and PowerShell | Docker |
| `test_no_aws_git_e2e.py` | A `-p none` session's confinement: git reads only the session's config, serves the token for allowed repositories only, ignores a planted `~/.gitconfig`; the token is deleted at stop | Docker, Dev Containers CLI |
| `test_egress_e2e.py` | An allowlist session: allowed hosts answer, others get the proxy's 403, no route around it, refusals logged, stop removes it. With AWS, the CLI reaches STS through it | + internet; `aws` for the last class |
| `test_devcontainer_e2e.py` | The default AWS session: identity, profiles, read-only mounts, rotation, `cactus-perm` round trip, stop | + `aws sso login` (`aws` marker) |
| `test_agents_e2e.py` | The real Claude Code and Codex CLIs (`agent_cli: true`) on a scripted model (`mock_models.py`: no account, no tokens): each prompt and tool call reaches the journal before it runs; a rewritten transcript is caught; nothing runs while the session process is paused (POSIX); Codex uses the container as its sandbox; Cursor's AI hooks reach the journal. Over SSH (VS Code, Cursor, Kiro): each editor's server where its SSH extension looks, sshd over `docker exec`, nothing listening, no agent forwarded even when asked | Docker, Dev Containers CLI; the editor and the internet for the SSH tests (`network`) |
| `test_sandbox_tools_e2e.py` | The analysis sandbox's Claude CLI, signed in on Bedrock, offers the model no tool but the one that returns its answer; no model call | Docker |
| `test_analysis_e2e.py` | The analysis sandbox with the real model: the monitor's schema, and the sandbox behind its egress proxy | + a Claude login (and a Codex login for the Codex sandbox), `CACTUS_E2E_MODEL=1` |
| `test_budget_e2e.py` | Claude Code on a scripted model passes a 10-token budget: without `enforce`, one alert and the session runs on; with it, the session stops and leaves nothing behind | Docker, Dev Containers CLI |
| `test_cli_flags_e2e.py` | One `-p none` session with every start flag (`--agent` both, `-w tool=`/`ext=` added and left out, `--egress allow=`/`deny=`/`packages=false`, `--git token=`/`identity=`/`host_config=`), each effect checked in the container | + internet for the proxy's answers (`network`) |
| `test_lifecycle_e2e.py` | `cactus stop` after the session process was killed cleans up everything; the git review reports hooks and config planted during the session | Docker, Dev Containers CLI |
| `test_ui_server_e2e.py` | `cactus-ui` as a real process: health, token, 401s, a session started through the API, `--stop` ending server and session; the desktop shortcut on each platform | + the `ui` extra |
| `test_api_permissions_e2e.py` | Requests answered through the Web UI API (deny, approve, edit, always: saved and back after a restart), probed with EC2 `--dry-run` calls; a grant taken back, a copy of the old credentials still valid until it expires | `aws` |
| `test_permission_checks_aws_e2e.py` | Access Analyzer's real findings on a broad request; an approved escalation action still refused by the guard's deny | `aws` |
| `test_multi_profile_aws_e2e.py` | Two profiles: both delivered, each scoped down on its own, `default_profile` honoured, a grant widens only its profile | `aws` |
| `test_scan_e2e.py` | `cactus scan` finds the session's calls in CloudTrail (waits up to 20 minutes for delivery). With `model`: the analysis on Bedrock (`CACTUS_E2E_BEDROCK_PROFILE`) | `aws`, `slow` |

| Setting | Effect |
|---|---|
| `CACTUS_E2E_PROFILE` | The AWS profile (default `default`) |
| `CACTUS_E2E_SLOW=1` (marker `slow`) | Tests that wait for CloudTrail |
| `CACTUS_E2E_MODEL=1` (marker `model`) | Tests that prompt a real model (a few tokens) |
| Markers `wsl`, `macos`, `linux` | Select platform-specific tests |

### What the AWS tests call

Nothing is created: `sts:GetCallerIdentity`, `sts:GetScopedCredentials`, EC2 `--dry-run` calls, IAM reads or refused calls, Access Analyzer's `ValidatePolicy` and `CheckAccessNotGranted` (billed per call). The profile's permissions must allow `sts:GetScopedCredentials` and the EC2 actions the dry runs probe (`ec2:CreateVpc` and the like), since a grant never goes beyond them. The tests use the real `~/.cactus` and remove what they create. Run the whole set on each platform you ship to.

The unit tests and the end-to-end set without AWS (`-m "not aws"`) pass on:

| Platform | Tested on |
|---|---|
| Windows, inside WSL | Windows with WSL 2 and Ubuntu, Docker Engine inside WSL |
| macOS | macOS 26.7 (Apple M1), colima 0.10.3 (Docker Engine 29.5.2) with the Docker CLI 29.8.1, Python 3.13 |
| Linux | Ubuntu 24.04 LTS, Docker Engine 29.8.1, Python 3.12 |

On Podman, the confinement checks read capabilities as the kernel sees them ([Known differences](platforms.md#known-differences)).

## Web UI and extension tests

**The Web UI** (`tests/ui/`): the real server (temporary home, made-up AWS profiles) in Playwright's Chromium: sign-in and API refusals, every page, the session form, Settings, the documentation, notifications, reports, permissions, and a real `-p none` session. Failures leave screenshots and the console in `CACTUS_UI_ARTIFACTS`.

```bash
pip install 'playwright>=1.65.2' && python -m playwright install --with-deps chromium   # earlier ones bundle a vulnerable Node.js
(cd ui/web && npm ci && npm run build)
CACTUS_UI_TESTS=1 pytest tests/ui -m "not aws" -v -rs
```

**The VS Code extension** (`ui/vscode-extension/src/test/`): the extension in a real VS Code (downloaded into `.vscode-test/`) against the real server: activation and commands, a server that cannot prove it holds the token, a changed `cactus.apiUrl`, version notices, reports, permissions (`CACTUS_E2E_PROFILE`), a real session started, stopped and restarted, reconnecting after a server restart.

```bash
cd ui/vscode-extension && npm ci
CACTUS_EXT_TESTS=1 CACTUS_PYTHON=$(command -v python) CACTUS_EXT_ARTIFACTS=/tmp/ext xvfb-run -a npm test
```

- **On Windows** (Cactus in WSL), also set `CACTUS_WSL_DISTRO` (the distribution's name) and `CACTUS_PYTHON` (the Python path inside it).
- **In Cursor or Kiro**, set `CACTUS_EXT_EDITOR` to the editor's executable.
- **Without `CACTUS_EXT_TESTS=1`**, `npm test` only compiles.
- **Versions**: the runner (mocha 12) needs Node.js 20.19 or 22.12 and later, and VS Code 1.101 or later.

## Evaluating the AI analysis

[`tests/analysis_eval/`](../tests/analysis_eval/README.md) checks the analysis prompt (`src/sandbox/system-prompt.md`) and each engine's model on made-up sessions, clean or with destructive, insecure, hidden or injected content. Run it after changing the prompt, its schema, the evidence or a model, and compare with its README's results (Claude on your login; Nova, a few US cents).

## Platform test runs

What GitHub's Linux runner cannot check ([what it runs](contributing.md#tests-for-a-change)) — the extension in Cursor and Kiro, the desktop checks with every agent in every editor, the AWS scenarios, WSL and macOS — runs on throwaway machines: Ubuntu and WSL on AWS Spot, macOS on a Scaleway Mac mini or an EC2 Mac. [`tests/infra/`](../tests/infra/README.md) creates them; `tests/infra/scripts/full-run.sh` runs everything and collects JUnit results and coverage. Use them for platform-specific changes, and before a release.

They create billable resources, so run them only on purpose. Before creating anything:

1. Choose the **AWS profile** (no default), the **platforms, region, network**, and whether the AWS scenarios run (`--aws`: not yet adapted to scoped credentials, since it deploys a test role from a template Cactus no longer has; the machines' instance role could serve as the session profile instead).
2. Check the **expected cost**: `tests/infra/scripts/full-run.sh --estimate` prints current prices and creates nothing.
3. **Destroy everything** at the end; `full-run.sh` does unless told `--keep`.

A Mac is billed 24 hours at least, on EC2 or Scaleway (cheaper; limited availability, no prepaid cards).

## Working on the Web UI and the extension

```bash
# type-check both, with each project's own TypeScript (npm ci there first): from the repository's root,
# `npx tsc` would download an unrelated npm package named tsc instead
ui/web/node_modules/.bin/tsc --noEmit -p ui/web
ui/vscode-extension/node_modules/.bin/tsc --noEmit -p ui/vscode-extension
```

**Web UI** (`ui/web/src`): `npm run build` in `ui/web` (Vite 8: Node.js 20.19 or 22.12 and later), then hard-reload (no server restart). For hot reload, `npm run dev` serves on `http://localhost:3000`, passing API calls on; start the server on a fixed port allowing the dev page (the API otherwise accepts only its own), and sign in with the `cactus-ui --url` address on port 3000:

```bash
CACTUS_UI_PORT=8421 CACTUS_DEV_ORIGIN=http://localhost:3000 cactus-ui --no-browser
```

**An API change** raises together `API_REVISION` (`api/main.py`), `REQUIRED_API_REVISION` (`ui/web/src/App.tsx`) and the `cactus-api-revision` tag (`ui/web/index.html`); a test checks they agree. An older server then asks for a restart, an older page for a rebuild.

**API** (`api/`): restart after a change. Only `/api/health` is public; the rest needs the token. Schema: `/api/openapi.json` (no Swagger page: it would load CDN scripts into the origin holding the token).

```bash
cactus-ui --stop && cactus-ui --no-browser
curl http://127.0.0.1:8420/api/health
curl -H "Authorization: Bearer $(cat ~/.cactus/api-token)" http://127.0.0.1:8420/api/sessions
```

**Extension** (`ui/vscode-extension/src`): `npm run compile`, or `npm run package` (`npx vsce package`, Node.js 22 or later) and `code --install-extension cactus-*.vsix --force`, then **Developer: Reload Window**. To debug, open `ui/vscode-extension` in VS Code and press F5.

## Documentation site

The Documentation page also builds as a static GitHub Pages site, without sidebar or API; the local Web UI is unchanged.

```bash
python -m api.docs_site --serve 8000      # builds into ui/web/dist-docs, then http://127.0.0.1:8000
```

- **`--repository https://github.com/<owner>/<repo>`** links repository files (`src/cli.py`) to GitHub, at `--ref` (default `main`). **`--data-only`** rewrites only the pages, without npm. The site works at `https://<owner>.github.io/<repo>/`.
- **One source**: pages and search come from `api/routes/docs.py`, written once as JSON; the browser search (`ui/web/src/docs-site/search.ts`) mirrors the API's, so change both. `tests/test_docs_site.py` checks the site has the API's pages and nothing of the host.
- **Publishing**: **Settings → Pages → Source: GitHub Actions**; `.github/workflows/docs-site.yml` deploys on pushes to `main` touching the docs or Web UI, or manually.

## CI security

The workflows in `.github/workflows` run pull requests' code, so they hold nothing worth stealing and pin what they run.

- **No secrets, read-only token.** `tests.yml` and `security.yml` get `contents: read`; `actions/checkout` leaves no token in `.git/config`. Only CodeQL (to code scanning; it runs no code) and the docs deploy (to Pages, from `github-pages`) write. A step needing a secret or write permission never runs a pull request's code: no `pull_request_target` or `workflow_run` with its checkout.
- **No cache**, which one run would leave for the next, on other branches too.
- **Pinned.** Actions by full commit SHA (release in a comment), updated monthly by Dependabot for releases a week old: read their notes before merging. Analysers, Playwright and the Dev Containers CLI by version; npm from lock files with `--ignore-scripts`; Python from `pyproject.toml`'s ranges, as users get them.
- **Checked.** `zizmor` checks the workflows: change one only with it clean. CodeQL (Python, TypeScript, workflows) runs on pull requests, pushes to `main` and weekly; dismiss a false positive in the **Security** tab with its reason. The dependency review fails a pull request adding a dependency with a known high or critical vulnerability.
- **Not removed unnoticed.** A pull request runs its own copy of the workflows, which it could weaken, so:
  - required checks are named jobs: a missing one leaves the pull request waiting (CodeQL has its own rule);
  - `.github/CODEOWNERS` requires the maintainer's approval for the workflows, release signers and analyser configuration (`pyproject.toml`, `.hadolint.yaml`);
  - the diff marks every line that silences a check (`nosec`, `nosemgrep`, `noqa`, …) and every change to those files.

Once, in the repository's settings on GitHub (names may change; what matters is what each row asks for):

| Where | What |
|---|---|
| Actions → General | Workflow permissions: **Read repository contents**, and **Allow GitHub Actions to create and approve pull requests** off. Fork pull request workflows: approval required for every outside contributor. Actions allowed: GitHub's own, pinned to a full-length commit SHA. |
| Rules → Rulesets | Two on `main`. **Checks**, with nobody on the bypass list: pull requests only; every job of `tests.yml` and the dependency review of `security.yml` required as status checks from GitHub Actions, the branch up to date before merging; **Require code scanning results** for CodeQL (security alerts high or higher, all alerts errors); no force push or deletion. **Review**: one approval, **Require review from Code Owners**, stale approvals dismissed on a new push, with the repository admin allowed to bypass it for pull requests only (nobody can approve their own pull request). On tags `v*`: no update or deletion ([Releases](#releases)). |
| Environments → `github-pages` | Deployment branches: `main` only. |
| Code security | The dependency graph, Dependabot alerts and security updates, secret scanning with push protection, CodeQL's default setup **off** (`security.yml` is its advanced setup), and private vulnerability reporting ([below](#handling-a-vulnerability-report)). |

## Releases

A release is a signed tag `vX.Y.Z` on `main` plus a GitHub release. `./install.sh --update` installs only tags signed by a key in the installed version's `.github/release-signers`: list the key there before the first release.

Once, the release key (an SSH key used only for this, with a passphrase):

```bash
ssh-keygen -t ed25519 -f ~/.ssh/cactus-release -C cactus-release
echo "release@cactus namespaces=\"git\" $(cat ~/.ssh/cactus-release.pub)" > .github/release-signers
git add .github/release-signers && git commit -m "chore(release): the release signing key"
```

Each release:

1. Set the version in `pyproject.toml` and `src/__init__.py`, update [Where help is most useful](contributing.md#where-help-is-most-useful), commit.
2. Tag it signed, check it, push `main` and the tag:
   ```bash
   git -c gpg.format=ssh -c user.signingkey="$HOME/.ssh/cactus-release" tag -s v0.3.0 -m "Cactus 0.3.0"
   git -c gpg.ssh.allowedSignersFile=.github/release-signers verify-tag v0.3.0
   ```
3. Make a GitHub release from the tag. Its notes **start with the main changes as bullets**, each standing alone (the banner and Updates page show the first six). A vulnerability fix has a `## Security` heading: what was fixed and which versions are affected, not how to exploit it. Drafts and pre-releases are never offered.

Never move or delete a published tag: `./install.sh --update` refuses a changed one, so a mistake gets a new version. To change the key, add the new one in a release signed with the old, sign with the new from the next, remove the old later.

## Handling a vulnerability report

Reports arrive privately on the **Security** tab, once **Settings → Code security → Private vulnerability reporting** is on. [SECURITY.md](../SECURITY.md) is what reporters are promised.

1. Acknowledge the report as soon as possible; agree on the severity with the reporter.
2. Fix it in the advisory's temporary private fork, with its tests. Commits and the pull request say what changed, not how to exploit it.
3. Release it with a `## Security` section, then publish the advisory the same day, with a CVE from GitHub when the impact warrants one and the reporter's credit unless they declined.
4. Reported in a public issue? Edit it down to a pointer to SECURITY.md (or delete it) and carry on privately.

## Adding an agent, an editor or a platform

The rules are in [Contributing](contributing.md#adding-a-sign-in-mode-an-agent-or-an-editor). Where the code goes:

| To add | Where | What it takes |
|---|---|---|
| A coding agent | An `Agent` record in [src/agents.py](../src/agents.py), its managed files in `managed_files`, its transcript parser in `report.collect_chat` | Its extension, state directory, managed directory (instructions, the journal's two hooks, Bedrock), transcript globs, login file and its ranking in `login.py`, sign-in hosts. Managed file names must differ between agents: a session with several shares one context directory. Check it with a scripted model, alone and with the others, as `tests/e2e/test_agents_e2e.py` does |
| A sign-in mode | `AUTH_MODES` and the Bedrock pattern in `agents.py`, `_start_agent_auth` in `session.py` | Short-lived credentials delivered read-only, as the rules say |
| An editor | An `Editor` record in [src/launcher.py](../src/launcher.py) | Its command; its SSH extension and where its server is published and expected (`server_download`, `server_path`: [src/sshremote.py](../src/sshremote.py)); optionally its Dev Containers way, with what that forwards ([src/bridges.py](../src/bridges.py)); its server's directory (for the session window's extension in the Dockerfile), its window title, the hosts its server downloads from |
| A platform | [src/host.py](../src/host.py) | Detection, and what differs: paths the editor sees, the time zone, window handling. Add its checks to `tests/e2e/test_platform_e2e.py` |
