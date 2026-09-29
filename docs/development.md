# Development

For people working on Cactus itself. Start with [AGENTS.md](../AGENTS.md) (where things are) and [PROMPT.md](../PROMPT.md) (stories, decisions, security invariants); every module starts with a docstring that explains its design.

**Topics**

- [Setting up](#setting-up)
- [Unit tests](#unit-tests)
- [End-to-end tests](#end-to-end-tests)
- [Working on the Web UI and the extension](#working-on-the-web-ui-and-the-extension)
- [Adding an agent, an editor or a platform](#adding-an-agent-an-editor-or-a-platform)

## Setting up

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev,ui]'          # the package `cactus` is the src/ directory itself
```

On Windows, from PowerShell:

```powershell
python -m venv venv
venv\Scripts\activate
pip install -e ".[dev,ui]"
```

**Working on Cactus inside a Cactus session:** a session can run on this checkout, the one Cactus runs from included; then read what the agent changed before your machine runs Cactus again. See [Contributing with Cactus](contributing.md).

## Unit tests

```bash
pytest
```

The same command on every platform (WSL, Linux, macOS, Windows). No Docker, AWS or model is needed: AWS is stubbed with `botocore.stub.Stubber`, Docker with an in-memory fake (`tests/conftest.py`), the model calls with fixed answers. The egress proxy and the git credential helper are exercised for real (local sockets, `bash`). The suite runs in seconds.

## End-to-end tests

Opt-in, against real Docker and the Dev Containers CLI (`devcontainer`, or `npx @devcontainers/cli`). They are split by what they need, so every machine runs what it can; anything missing is skipped with the reason.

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

The Dev Containers CLI needs Node.js (`npm install -g @devcontainers/cli`, or let the tests run it through `npx`).

| File | Checks | Needs |
|---|---|---|
| `test_platform_e2e.py` | The platform premises, with plain `docker run`: a read-only file blocks a socket path, internal networks have no route out, host-user files are readable in a container, the time zone exists; on WSL, UNC paths and PowerShell | Docker |
| `test_no_aws_git_e2e.py` | A `--no-aws` session: confinement; git reads only the session's config, serves the token for allowed repositories only, ignores a planted `~/.gitconfig`; the token is deleted at stop | Docker, Dev Containers CLI |
| `test_egress_e2e.py` | An allowlist session: allowed hosts answer, others get the proxy's 403, bypassing the proxy has no route, refusals are logged, stop removes the proxy; with AWS, the CLI reaches STS through the proxy | + internet; `aws` for the last class |
| `test_devcontainer_e2e.py` | The default AWS session: identity, profiles, read-only mounts, rotation, `cactus-perm` round trip, stop | + `aws sso login` (`aws` marker) |
| `test_agents_e2e.py` | The real Claude Code and Codex CLIs (`agent_cli: true`) driven by a scripted model (`mock_models.py`, in the container; no account, no tokens): each prompt and tool call is on the host's journal before it runs, a rewritten or truncated transcript is caught, nothing runs while the session process is paused (POSIX), Codex runs with the container as its sandbox. With Kiro installed: cactus starts Kiro's container itself, sshd answers over `docker exec` with nothing listening and no forwarding back | Docker, Dev Containers CLI; Kiro and the internet for the last test (`network`) |
| `test_analysis_e2e.py` | The analysis sandbox with the real model: the monitor's schema, and the sandbox behind its egress proxy | + a Claude login (and a Codex login for the Codex sandbox), `CACTUS_E2E_MODEL=1` |

Environment: `CACTUS_E2E_PROFILE` (default `default`) and `CACTUS_E2E_ROLE` (default: the role your `~/.cactus/cactus.yaml` assumes for that profile, from `roles:` or `role_name`, else `CactusAgentRole`). AWS calls are limited to `sts:GetCallerIdentity` and `sts:AssumeRole` with `ReadOnlyAccess`; nothing is created in AWS. Markers `wsl`, `macos` and `linux` select platform-specific tests; native Windows runs the platform-neutral ones. Run the whole set on each platform you ship to.

The unit tests and the end-to-end set without AWS (`-m "not aws"`) pass on:

| Platform | Tested on |
|---|---|
| Windows, WSL shell | Windows with WSL 2 and Ubuntu, Docker Engine inside WSL |
| Windows, native | Windows Server 2025 (build 26100), Podman 6.1.2 with the Docker CLI 29.8.1, Python 3.13 |
| macOS | macOS 26.7 (Apple M1), colima 0.10.3 (Docker Engine 29.5.2) with the Docker CLI 29.8.1, Python 3.13 |
| Linux | Ubuntu 24.04 LTS, Docker Engine 29.8.1, Python 3.12 |

On macOS, colima shares only your home directory with the containers, and pytest's temporary directories are under `/var/folders`: add `--basetemp ~/e2e-tmp` to the e2e command.

On Podman the confinement checks read the capability set as the kernel sees it in the container, since Podman reports dropped capabilities differently from Docker ([Container engines](container-engines.md#known-differences)).

To run them on a platform you do not have, [`tests/infra/`](../tests/infra/README.md) creates throwaway EC2 machines (Ubuntu, Windows, macOS) reached through SSM only. It costs money: run it only on purpose, with an AWS profile you choose, after looking up the expected cost; a Mac host is billed 24 hours at least.

## Working on the Web UI and the extension

Type-check both:

```bash
npx tsc --noEmit -p ui/web
npx tsc --noEmit -p ui/vscode-extension
```

**Web UI** (`ui/web/src`): `npm run build` in `ui/web`, then hard-reload the browser; the server picks up a new build without a restart. When a change to the API is one the Web UI or the extension relies on, raise `API_REVISION` in `api/main.py` together with `REQUIRED_API_REVISION` in `ui/web/src/App.tsx` and the `cactus-api-revision` tag in `ui/web/index.html` (a test checks they agree): a server older than the page then asks for a restart, and a page older than the server asks to be rebuilt. For hot reload, `npm run dev` serves on `http://localhost:3000` and proxies the API to the Web UI port; start the server with a fixed one, `CACTUS_UI_PORT=8421 CACTUS_DEV_ORIGIN=http://localhost:3000 cactus-ui --no-browser` (the API port turns browsers away, and the API accepts only its own page otherwise), and sign the dev page in with the address from `cactus-ui --url`, port changed to 3000.

**API** (`api/`): restart the server after a change: `cactus-ui --stop && cactus-ui --no-browser`; check with `curl http://127.0.0.1:8420/api/health` (public), and call the rest with the token: `curl -H "Authorization: Bearer $(cat ~/.cactus/api-token)" http://127.0.0.1:8420/api/sessions`. The token changes at every server start. The API's OpenAPI schema is at `http://127.0.0.1:8420/api/openapi.json` (no Swagger page: it would load scripts from a CDN into the origin that holds the token).

**Extension** (`ui/vscode-extension/src`): `npm run compile`, or `npm run package` and `code --install-extension cactus-*.vsix --force`, then **Developer: Reload Window**. For debugging, open `ui/vscode-extension` in VS Code and press F5.

## Adding an agent, an editor or a platform

| To add | Where | What it takes |
|---|---|---|
| A coding agent | An `Agent` record in [src/agents.py](../src/agents.py), its managed files in `managed_files`, its transcript parser in `report.collect_chat` | Its extension, state directory, managed directory (instructions, the journal's two hooks, Bedrock; file names that differ from the other agents', since a session with several shares one context directory), transcript globs, login file and its ranking in `login.py`, sign-in hosts. The AWS side is agent-independent. Check with a scripted model, alone and next to the other agents, as `tests/e2e/test_agents_e2e.py` does |
| A sign-in mode | `AUTH_MODES` and the Bedrock pattern in `agents.py`, `_start_agent_auth` in `session.py` | Short-lived credentials, delivered read-only and renewed; never a copy of host credential files. What the user prepared outside Cactus (accounts, model access) is expected ready, not set up by the tool |
| An editor | An `Editor` record in [src/launcher.py](../src/launcher.py) | Its command, how it attaches (its Dev Containers extension's URI, or SSH through [src/sshremote.py](../src/sshremote.py)), its server's directory (for the session window's extension in the Dockerfile), its window title, the hosts its server downloads from |
| A platform | [src/host.py](../src/host.py) | Detection, and anything that differs: paths the editor sees, the time zone, window handling. Add its checks to `tests/e2e/test_platform_e2e.py` |
