# Development

For people working on Cactus itself. Start with [AGENTS.md](../AGENTS.md), where things are, and [PROMPT.md](../PROMPT.md), the stories, decisions and security invariants. Each module's docstring explains its design.

**Topics**

- [Setting up](#setting-up)
- [Unit tests](#unit-tests)
- [End-to-end tests](#end-to-end-tests)
- [Working on the Web UI and the extension](#working-on-the-web-ui-and-the-extension)
- [Adding an agent, an editor or a platform](#adding-an-agent-an-editor-or-a-platform)

## Setting up

```bash
python3 -m venv venv && . venv/bin/activate
pip install -e '.[dev,ui]'          # the package `cactus` is the src/ directory itself
```

On Windows, from PowerShell:

```powershell
python -m venv venv
venv\Scripts\activate
pip install -e ".[dev,ui]"
```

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

On Windows, set the variable in PowerShell first:

```powershell
$env:CACTUS_E2E = "1"
pytest tests/e2e -m "not aws" -v -s
```

| File | Checks | Needs |
|---|---|---|
| `test_platform_e2e.py` | The platform's basics, with `docker run`: a read-only file blocks a socket path, internal networks have no route out, host-user files are readable in a container, the time zone exists. On WSL, UNC paths and PowerShell | Docker |
| `test_no_aws_git_e2e.py` | A `-p none` session: confinement. Git reads only the session's config, serves the token for allowed repositories only, ignores a planted `~/.gitconfig`. The token is deleted at stop | Docker, Dev Containers CLI |
| `test_egress_e2e.py` | An allowlist session: allowed hosts answer, others get the proxy's 403, there is no route around the proxy, refusals are logged, stop removes the proxy. With AWS, the CLI reaches STS through it | + internet; `aws` for the last class |
| `test_devcontainer_e2e.py` | The default AWS session: identity, profiles, read-only mounts, rotation, `cactus-perm` round trip, stop | + `aws sso login` (`aws` marker) |
| `test_agents_e2e.py` | The real Claude Code and Codex CLIs (`agent_cli: true`), driven by a scripted model in the container (`mock_models.py`: no account, no tokens). Each prompt and tool call reaches the host's journal before it runs. A rewritten or truncated transcript is caught. Nothing runs while the session process is paused (POSIX). Codex uses the container as its sandbox. With Kiro installed, Cactus starts Kiro's container, and sshd answers over `docker exec` with nothing listening and no forwarding back | Docker, Dev Containers CLI; Kiro and the internet for the last test (`network`) |
| `test_sandbox_tools_e2e.py` | The analysis sandbox's Claude CLI, signed in on Bedrock, offers the model no tool but the one that returns its answer; no model call | Docker |
| `test_analysis_e2e.py` | The analysis sandbox with the real model: the monitor's schema, and the sandbox behind its egress proxy | + a Claude login (and a Codex login for the Codex sandbox), `CACTUS_E2E_MODEL=1` |

`CACTUS_E2E_PROFILE` sets the profile (default `default`), `CACTUS_E2E_ROLE` the role (default: the one your `~/.cactus/cactus.yaml` assumes for that profile, else `CactusAgentRole`). AWS calls are only `sts:GetCallerIdentity` and `sts:AssumeRole` with `ReadOnlyAccess`: nothing is created. The markers `wsl`, `macos` and `linux` select platform-specific tests, and native Windows runs the platform-neutral ones. Run the whole set on each platform you ship to.

The unit tests and the end-to-end set without AWS (`-m "not aws"`) pass on:

| Platform | Tested on |
|---|---|
| Windows, WSL shell | Windows with WSL 2 and Ubuntu, Docker Engine inside WSL |
| Windows, native | Windows Server 2025 (build 26100), Podman 6.1.2 with the Docker CLI 29.8.1, Python 3.13 |
| macOS | macOS 26.7 (Apple M1), colima 0.10.3 (Docker Engine 29.5.2) with the Docker CLI 29.8.1, Python 3.13 |
| Linux | Ubuntu 24.04 LTS, Docker Engine 29.8.1, Python 3.12 |

On macOS, colima shares only your home directory with containers, but pytest's temporary directories are under `/var/folders`: add `--basetemp ~/e2e-tmp` to the e2e command.

On Podman, the confinement checks read capabilities as the kernel sees them ([Known differences](platforms.md#known-differences)).

For a platform you do not have, [`tests/infra/`](../tests/infra/README.md) creates throwaway EC2 machines (Ubuntu, Windows, macOS), reached through SSM only. It costs money: run it on purpose, with a profile you choose, after looking up the cost. A Mac host is billed 24 hours at least.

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

## Adding an agent, an editor or a platform

| To add | Where | What it takes |
|---|---|---|
| A coding agent | An `Agent` record in [src/agents.py](../src/agents.py), its managed files in `managed_files`, its transcript parser in `report.collect_chat` | Its extension, state directory, managed directory (instructions, the journal's two hooks, Bedrock), transcript globs, login file and its ranking in `login.py`, sign-in hosts. Managed file names must differ between agents: a session with several shares one context directory. Check it with a scripted model, alone and with the others, as `tests/e2e/test_agents_e2e.py` does |
| A sign-in mode | `AUTH_MODES` and the Bedrock pattern in `agents.py`, `_start_agent_auth` in `session.py` | Short-lived credentials, delivered read-only and renewed, never a copy of host credential files. What the user prepares outside Cactus (accounts, model access) is expected ready, not set up by the tool |
| An editor | An `Editor` record in [src/launcher.py](../src/launcher.py) | Its command, how it attaches (its Dev Containers extension's URI, or SSH through [src/sshremote.py](../src/sshremote.py)), its server's directory (for the session window's extension in the Dockerfile), its window title, the hosts its server downloads from |
| A platform | [src/host.py](../src/host.py) | Detection, and what differs: paths the editor sees, the time zone, window handling. Add its checks to `tests/e2e/test_platform_e2e.py` |
