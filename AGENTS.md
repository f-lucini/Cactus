# AGENTS.md — orientation for coding agents

Read this first; it saves reading the whole repository. The details are in the code (every module starts with a docstring that explains its design) and in `docs/`.

## What this is

**cactus** (Coding Agents Cloud Temporary User Sessions) runs a coding agent — Claude Code or Codex, in VS Code, Cursor or Kiro — inside a devcontainer with temporary, restricted, auto-rotated AWS credentials, decided on the host. The agent can ask the user for extra permissions (`cactus-perm`); every session can be reviewed afterwards from CloudTrail and the chat, which the host records as it happens (the journal). User documentation: [README.md](README.md) (overview) and [docs/](docs/), one page per task or feature, written as a user guide: usage first, implementation left to the code. How it works and why, per area and per platform, with the security invariants and what Cactus deliberately does not do: [docs/design/](docs/design/overview.md). Contributors: [docs/development.md](docs/development.md) (setup, tests, CI security, releases); what a change needs, the work still open and working on Cactus from a Cactus session: [docs/contributing.md](docs/contributing.md).

## Where things are

| Area | Files |
|---|---|
| CLI (`start`, `stop`, `schedule`, `scan`, `setup`, `settings`; update: `./install.sh --update`) — package `cactus` = directory `src/` | `src/cli.py` |
| Config file, host layout under `~/.cactus` | `src/config.py`, `examples/cactus.yaml` |
| Session lifecycle: scope (sts:GetScopedCredentials) or, on the optional cactus role (`role_name`, `roles`), assume; deliver, rotate, requests, take back (a role's: revoked in IAM), stop | `src/session.py` (the centre), `credentials.py`, `revoke.py` |
| Session policies, escalation and exfiltration guards | `policies.py`, `escalation.py`, `exfiltration.py` |
| Permission requests (`cactus-perm`) and their checks | `permissions.py`, `container-bin/cactus-perm`, `policycheck.py` (Access Analyzer), `review.py` (AI review) |
| What the container sees | `devcontainer.py`, `devcontainer-image/Dockerfile` (+ `ssh/sshd_config`), `context.py` (the managed instructions) |
| Agents (Claude Code, Codex: extension, state, managed files, sign-in), editors (VS Code, Cursor, Kiro), platform | `agents.py`, `login.py`, `launcher.py`, `sshremote.py` (Kiro over SSH through `docker exec`), `host.py` |
| Chat journal: the host's copy of the transcripts, the hooks' records, tamper checks | `journal.py`, `container-bin/cactus-record`; read by `report.py` (`collect_chat`, `journal_findings`), `review.py`, `monitor.py` |
| Activity report, live monitoring, session timeline | `report.py`, `monitor.py`, `timeline.py`, `analyzer.py` + `sandbox/` (locked-down Claude CLI), `identity.py`, `athena.py`, `bedrock.py`, `notify.py` |
| Session budget (tokens from the journal, AWS spend from the monitor's review, alerts, `enforce`) | `budget.py`; wired in `session.py`, `monitor.py`, `context.py` |
| Releases: the daily check for a new one, `./install.sh --update` (signature against the installed version's signers) | `updates.py`, `api/routes/updates.py`, `ui/web/src/components/UpdateBanner.tsx`, `pages/UpdatesPage.tsx`; vulnerability reports: `SECURITY.md` |
| Help assistant (Web UI): documentation sections and excerpts of the checkout's own source picked on the host, on the analyses' engine (`assistant_model`) | `assistant.py`, `sandbox/assistant-*`, `api/routes/assistant.py`, `ui/web/src/components/AssistantPanel.tsx` |
| AWS side (the optional Athena table, the companion's hosting; the optional cactus role's template, deployed with CloudFormation; nothing else for sessions) | `deploy.py`, `templates/*.yaml`, `examples/setup/` |
| Git: protection of the host's git, git inside the container (identity, tokens); the review of what runs outside the container (agent and editor files, the agent home, remote branches) | `gitguard.py`, `gitaccess.py`, `container-bin/cactus-git-credential` |
| Remote sessions on EC2 (the computer's side, the instance's side; reached by SSH through an EC2 Instance Connect Endpoint, no Systems Manager), Set up (network, NAT, image), the user's disk key, the folder's shadow repository | `remote.py`, `remotehost.py`, `remotesetup.py`, `diskkey.py`, `shadow.py`, `templates/cactus-remote-host.yaml` |
| The mobile channel on Telegram, a bot of its own per remote session and per local one with `channel.notify` (managed by the user's cactus bot), permission requests answered there (shared by both), authenticator codes, voice | `channel.py`, `channel_telegram.py`, `sessionbots.py`, `requestchat.py`, `localchat.py` (wired in `session.py`, `api/session_manager.py`), `totp.py`, `transcribe.py` |
| Signing in to AWS on the mobile device: the companion (the cactus bot's Mini App, its page in a private S3 bucket behind CloudFront in the `remote.profile` account) and both sides of its protocol | `companion/` (the page's sources), `companion.py` (computer and instance, the page as one file), `templates/cactus-companion.yaml`; wired in `remote.py`, `remotehost.py` |
| Network allowlist (egress proxy container) | `egress.py`, `egress-proxy/` |
| Web UI / VS Code extension | `api/` (FastAPI on 127.0.0.1; `auth.py` the token, `security.py` the browser guards; `session_manager.py` drives `Session`), `ui/web/src`, `ui/vscode-extension/src` |

## Working on it

- Tests: `pytest` (unit tests; AWS stubbed with `botocore.stub.Stubber`, Docker faked in `tests/conftest.py`, the AI review stubbed; `tests/functional/`, AWS Emulator, is skipped until the emulator can run `sts:GetScopedCredentials`). Install first with `pip install -e '.[dev,ui]'`: the package `cactus` is the `src/` directory itself (mapped in `pyproject.toml`), so it is importable only once installed. The opt-in suites, `CACTUS_E2E=1 pytest tests/e2e` (real Docker; AWS, internet and model only where marked), `CACTUS_UI_TESTS=1 pytest tests/ui` (the Web UI in Playwright's Chromium) and `CACTUS_EXT_TESTS=1 npm test` in `ui/vscode-extension` (the extension in a real VS Code), run on the platform test machines, not on a developer's machine; see `docs/development.md`.
- TypeScript: `npx tsc --noEmit -p ui/web` and `-p ui/vscode-extension`.
- **Static analysis before every commit**: run every analyser in [docs/contributing.md](docs/contributing.md#static-analysis) (the audits and semgrep included) and fix what they find; a false positive is marked on its line with the reason. Never remove, skip or loosen a check, a rule or an analyser's configuration to make it pass unless the user agrees.
- **Platform tests on AWS Spot** (`tests/infra/`, see its README; `tests/infra/scripts/full-run.sh` runs them all): optional, not needed for a contribution (GitHub's Linux runner runs `.github/workflows/tests.yml`), and **never run unless the user explicitly asks**. Before creating anything, have the user name the AWS profile to use (there is no default), agree on the platforms, the region, the network and whether the AWS scenarios run (`--aws`: not yet adapted to scoped credentials), give them the expected cost of the run (`full-run.sh --estimate`; a Mac, EC2 or Scaleway, is billed 24 hours at least) and wait for their confirmation; destroy everything at the end.
- Commits on the local `test` branch, conventional prefixes: `feat(area): …`, `fix(area): …`, `docs(area): …`, a body that says why.
- Keep README and `docs/` in sync with the code, the open work in `docs/contributing.md` (Where help is most useful) included. The docs are a user guide: usage and configuration first, no implementation history; design choices go in `docs/design/` (how it works, without code details), linked from the page's closing line (*How it works and why:*), not from a section of its own; no section that only links elsewhere. A new page is listed in `api/routes/docs.py` (the Web UI's documentation) and in the README.

## Rules that matter here

- **KISS, but secure.** No new services, listeners or dependencies unless the task needs them; if it seems to need extra complexity, propose the options to the user before building.
- **New features only on request**, one at a time. The decisions in `docs/design/` do not change silently: if one turns out wrong or impossible, explain why and propose an alternative.
- **Security invariants** ([docs/design/overview.md](docs/design/overview.md#security-invariants)): host credentials and config never reach the container (the agents' logins and, with Kiro, Kiro's own login are the shared exceptions); everything the container writes is hostile input to the host (transcripts and hook records included: no symlink followed, sizes capped); policies are decided on the host and only the user approves a change; model calls on session data (report, request review, live monitoring) run only in the analysis sandbox or as one tool-less Bedrock call, and only when the user enabled them.
- **The tool warns, the user decides**: checks and reviews are advice, never an automatic approval or denial.
- **Platform-neutral**: WSL, native Linux (Ubuntu) and macOS (colima) are tested, each with the unit and e2e suites; on Windows cactus runs only inside WSL (native Windows was dropped: [why](docs/design/container.md#the-same-session-everywhere)); any Docker-compatible engine reached with the `docker` CLI must keep working. Platform specifics go in `host.py`, the agent in `agents.py`, the editor in `launcher.py` (and `sshremote.py` for SSH editors).
- Style: comments and docstrings explain *why*; user-facing text is plain English; match the surrounding code.
- **UI choices** (Web UI, VS Code extension): an option the config (or the tool) already picks is listed once, as `<label> (config default)`, never as a "From config" entry next to the same choice; choosing it keeps the config's value. In the Web UI use `DefaultSelect` (`ui/web/src/ui.tsx`).
