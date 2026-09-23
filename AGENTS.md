# AGENTS.md — orientation for coding agents

Read this first; it saves reading the whole repository. The details are in the code (every module starts with a docstring that explains its design) and in `docs/`.

## What this is

**cactus** (Coding Agents Cloud Temporary User Sessions) runs a coding agent — Claude Code in VS Code — inside a devcontainer with temporary, restricted, auto-rotated AWS credentials, decided on the host. The agent can ask the user for extra permissions (`cactus-perm`); every session can be reviewed afterwards from CloudTrail and the chat. Status and roadmap: [PROMPT.md](PROMPT.md) (stories, decisions, security invariants). User documentation: [README.md](README.md), [docs/SETUP.md](docs/SETUP.md), [docs/SECURITY.md](docs/SECURITY.md), [docs/AUDIT.md](docs/AUDIT.md), [docs/EXTENDING.md](docs/EXTENDING.md).

## Where things are

| Area | Files |
|---|---|
| CLI (`start`, `stop`, `report`, `setup`) — package `cactus` = directory `src/` | `src/cli.py` |
| Config file, host layout under `~/.cactus` | `src/config.py`, `examples/cactus.yaml` |
| Session lifecycle: assume, deliver, rotate, requests, revoke, stop | `src/session.py` (the centre), `credentials.py`, `revoke.py` |
| Session policies, escalation guard | `policies.py`, `escalation.py` |
| Permission requests (`cactus-perm`) and their checks | `permissions.py`, `container-bin/cactus-perm`, `policycheck.py` (Access Analyzer), `review.py` (AI review) |
| What the container sees | `devcontainer.py`, `devcontainer-image/Dockerfile`, `context.py` (managed CLAUDE.md) |
| Agent, sign-in (login / Bedrock), editor, platform | `agents.py`, `login.py`, `launcher.py`, `host.py` |
| Activity report | `report.py`, `analyzer.py` + `sandbox/` (locked-down Claude CLI), `identity.py`, `athena.py`, `bedrock.py`, `notify.py` |
| AWS side (roles, Athena) | `deploy.py`, `iam/*.yaml`, `examples/setup/` |
| Git protection | `gitguard.py` |
| Web UI / VS Code extension | `api/` (FastAPI on 127.0.0.1; `session_manager.py` drives `Session`), `ui/web/src`, `ui/vscode-extension/src` |

## Working on it

- Tests: `pytest` (unit tests; AWS stubbed with `botocore.stub.Stubber`, Docker faked in `tests/conftest.py`, the AI review stubbed). Install first with `pip install -e '.[dev,ui]'`: the package `cactus` is the `src/` directory itself (mapped in `pyproject.toml`), so it is importable only once installed. `CACTUS_E2E=1 pytest tests/e2e -m e2e` is the opt-in end-to-end test (real Docker and AWS, only `sts:GetCallerIdentity`/`AssumeRole`).
- TypeScript: `npx tsc --noEmit -p ui/web` and `-p ui/vscode-extension`.
- Commits on the local `test` branch, conventional prefixes: `feat(area): …`, `fix(area): …`, `docs(area): …`, a body that says why.
- Keep README, `docs/` and the statuses in PROMPT.md in sync with the code.

## Rules that matter here

- **KISS, but secure.** No new services, listeners or dependencies without a story that needs them.
- **Security invariants** (PROMPT.md §4.6): host credentials and config never reach the container; everything the container writes is hostile input to the host; policies are decided on the host and only the user approves a change; model calls on session data run only in the analysis sandbox and only when the analysis is enabled.
- **The tool warns, the user decides**: checks and reviews are advice, never an automatic approval or denial.
- **Platform-neutral**: WSL is the tested platform, Linux and macOS must keep working; platform specifics go in `host.py`, the agent in `agents.py`, the editor in `launcher.py`.
- Style: comments and docstrings explain *why*; user-facing text is plain English; match the surrounding code.
