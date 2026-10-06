## 1. Working agreement (read first)

Work is tracked as **stories** in four priority groups: **Main**, **Improve**, **Optional** and **Low priority**, plus the **Extras** added along the way. Each story carries a status: ✅ done, ◐ partly done, ☐ to do. This file tracks *what* the tool must do and *why*; *how* it is done lives in the code, the README and `docs/`.

1. Main, Improve and Optional are done. New work is a Low priority story, or a new story the user asks for.
2. **Low priority** items are implemented only on explicit request, one at a time.
3. **KISS.** Always pick the simplest design that is still secure. Avoid new services, daemons, network listeners or dependencies unless a story requires them. If a story seems to need extra complexity, propose the options to the user before building.
4. Do not change the decisions in section 4 silently. If one turns out to be wrong or impossible, explain why and propose an alternative.
5. Keep the README and `docs/` in sync with the code, and this file's statuses in sync with the stories.
6. Commit on the local `test` branch.

## 2. Goal

Run a **coding agent (Claude Code in VS Code; experimentally OpenAI Codex, and Cursor or Kiro as the editor) inside a devcontainer** with AWS credentials that are:

- **temporary**: role-chained STS credentials, 1 hour maximum;
- **restricted** by an STS session policy decided on the host;
- **rotated automatically** while the session is open;
- **traceable** to the user who ran the session, and reviewable afterwards.

Everything runs locally on the user's machine. In AWS the tool only needs the IAM role the agent assumes in each account, plus, optionally, an Athena table over the organization trail for the reports.

## 3. Prerequisites and environment

- AWS CLI v2, a Docker-compatible container engine reached with the `docker` CLI (Docker Engine, colima, Podman, Docker Desktop), and an editor: VS Code with the Dev Containers extension, Cursor with its Dev Containers extension, or Kiro with Open Remote - SSH and the Dev Containers CLI (Node.js).
- The user signs in **manually** on the host with an AWS CLI profile allowed to assume the cactus role: by default an IAM Identity Center permission set (`aws sso login`), or IAM roles or users the role trusts by ARN.
- The cactus role exists in each target account (`cactus setup` deploys it, as a stack or as StackSets on OUs).

Tested environments:

- **Windows with WSL Ubuntu** (cactus, Docker Engine or Docker Desktop's WSL integration and the AWS CLI inside WSL, the editor on Windows), the longest tested;
- **native Linux**: Ubuntu 24.04 LTS, Docker Engine 29.8.1, VS Code 1.139.1;
- **macOS**: macOS 26.7 on Apple silicon (M1), colima 0.10.3 (`--vm-type vz --mount-type virtiofs`, Docker Engine 29.5.2) with the Docker CLI 29.8.1, Python 3.13, VS Code 1.139.1.

**Windows only through WSL** (decided): native Windows (cactus in Windows' Python, from PowerShell, with Podman on WSL 2) was supported and tested, then dropped. It needed WSL 2 anyway, for Podman's machine, and that machine and the NTFS bind mounts kept failing: the AWS CLI hanging in containers, the analysis sandbox's attach refused, Codex's home on NTFS, mounted files at mode 0777 (so no sshd StrictModes and no `git.ssh_key`), no resource limits, containers unable to reach the API, and only a hard kill to stop a process. `cactus` and `cactus-ui` refuse to start there and point to WSL.

The recommended engines are licence-free (Docker Engine, colima); Docker Desktop works where the organization is licensed. The implementation must not depend on any one platform or engine (any engine the `docker` CLI reaches, Podman included). Hence:

- only paths under the user's home directory on the host, bind mounts only;
- no host network listener for the session (the optional Web UI binds to 127.0.0.1 only and answers only its own page, never another localhost port a container's server may be forwarded to), no `host.docker.internal`;
- everything platform-specific in one module (`host.py`), the shortcut in `api/launcher.py`; platform notes in the documentation;
- containers only through the `docker` CLI, so any engine behind it works.

## 4. Architecture (decided)

### 4.1 Overview

```
host (Linux / WSL / macOS)                              devcontainer
────────────────────────────────────────────────        ───────────────────────────────────────
aws sso login  (manual)
cactus start <workspace>   (or the Web UI / VS Code extension)
  ├─ reads ~/.cactus/cactus.yaml (+ an organization's file)
  ├─ per profile: sts:AssumeRole on the cactus role + session policy
  ├─ ~/.cactus/sessions/<id>/aws/ ─────────────────────▶ ~/.aws (read-only: session profiles only)
  ├─ ~/.cactus/workspaces/<hash>/<agent>-data ─────────▶ ~/.claude or ~/.codex (per workspace, kept between sessions)
  ├─ agent sign-in: its login copied host-side, or Bedrock credentials (read-only)
  ├─ managed instructions, hooks + cactus-perm ────────▶ /etc/claude-code or /etc/codex, /usr/local/bin (read-only)
  ├─ permission requests ◀── requests/ (container writes)   answers ──▶ responses/ (read-only)
  └─ chat journal ◀── record/ (the agent's hooks)   acks ──▶ record-ack/ (read-only); transcripts copied to journal/
```

Credentials are per session and agent state is per workspace, so the same project can be opened in successive sessions with different policies while keeping its history. One session per workspace runs at a time.

### 4.2 Configuration

- `~/.cactus/cactus.yaml` (or `--config`), optionally with an organization's file laid over it (`--org`, or the one selected in the UI).
- Precedence: **CLI flag > organization file > config file > built-in default**. Every setting works without flags.
- The file lives on the host only and is **never** mounted into the container.
- Unknown keys produce a warning; invalid values fail before any AWS call.
- The annotated schema is `examples/cactus.yaml`.

### 4.3 Credentials

- **Delivery**: one `credential_process` file per profile in a per-session directory, mounted read-only as `~/.aws`, with a generated config listing only the session profiles. No HTTP server, no token, no `~/.aws/credentials`.
- **Rotation**: renewed every 45 minutes (15 minutes before the one-hour role-chaining maximum), atomic writes. Half an hour before the SSO login behind a profile ends (the cache's `expiresAt`; for an `sso_session` profile only once an early token refresh fails), the terminal and the UI say so with the `aws sso login --profile` to run; the new login is noticed within 30 s and the credentials are renewed at once.
- **Traceability**: `RoleSessionName = claude-<session-id>` identifies the session, never the user; the user comes from `sts:SourceIdentity` (bound to the caller by the trust policy) or from the AssumeRole event in CloudTrail. `meta.json` records every key issued.
- **Session end** (Ctrl-C, `cactus stop`, the UI): credential files deleted, container and network removed, git review, end time recorded; the same, git review included, when `cactus stop` or the Web UI's server cleans up after a session whose process died.
- **Revocation**: taking a grant back or revoking the session also denies the credentials issued before, from the host, with the user's own credentials.

### 4.4 Agent, sign-in and editor

- The agent is a record (`agents.py`): its extension, state directory, managed directory and files, transcripts, login file and sign-in hosts. Claude Code (default) and OpenAI Codex (`agent:`, `--agent`), or both in one session (`agent: [claude-code, codex]`, `--agent claude-code,codex`): each keeps its home, login and managed files (their names differ, so one read-only context directory is mounted as each managed directory), the journal copies each one's transcripts to `transcripts/<agent>/` and tags its hook records, and the report and monitoring read both chats merged; the first agent is the primary one, which only orders what is shown. The managed configuration follows each vendor's organization-level layer, read-only: Claude Code's `/etc/claude-code` (CLAUDE.md, managed-settings.json), Codex's `/etc/codex/requirements.toml` (`additional_developer_instructions`, hooks, the Bedrock provider pinned to the agent profile), plus `/etc/codex/config.toml` for defaults. Codex's own sandbox (bubblewrap, Landlock) cannot run in the confined container, so Codex runs in full access and the container is its sandbox, as for Claude Code; `requirements.toml` refuses the modes that would only fail.
- Sign-in, one mode per user (`auth`): the agent's own login (claude.ai or a Console account; ChatGPT or an OpenAI API key for Codex), shared between workspaces by copying on the host; or Amazon Bedrock through a host profile the user prepared for the agent beforehand (`auth.agent_profile`, formerly `claude_profile`; Codex uses its built-in `amazon-bedrock` provider on the Mantle endpoint) (model access, Marketplace, use-case form: none of it done by the tool), copied into the container's AWS config with its temporary credentials, renewed by the host. The analyses are a separate choice: on the agent, whose CLI in the sandbox signs in the same way (the agent profile's temporary credentials, read-only, for the run), or on Nova with another host profile (`analysis.profile`) that stays on the host. **Host credential files are never copied into a container.**
- The editor is a record too (`launcher.py`, `ide:`, `--ide`): VS Code and Cursor attach with their own Dev Containers extension (each its own authority format; Cursor's resolves the container inside WSL). Kiro has no Dev Containers support: cactus starts the container with the Dev Containers CLI (the reference implementation) and Kiro attaches with Open Remote - SSH (jeanp413's, MIT, from Open VSX, 0.4.0 or later: earlier releases lack a security fix; Kiro lets its id use the remote resolver API) through a ProxyCommand that runs `sshd -i` on the stdin/stdout of `docker exec`: no daemon and no port anywhere; sshd refuses agent/X11 forwarding, remote forwards and tunnels and permits forwarding to the container's loopback only (`sshremote.py`). The Dev Containers extensions apply devcontainer.json's editor settings, an SSH remote does not: cactus writes them as the Kiro server's machine settings, with no automatic port forwarding. DevPod was rejected: unmaintained since 2025, and it forwards git credentials and the SSH agent by default.
- Support level: Claude Code in VS Code is the supported combination, tested with every feature on every platform. Codex, Cursor and Kiro are experimental: covered by unit and end-to-end tests and tried on the platforms listed in L9/L10, not with every feature; their limits and impacts are in docs/agents-and-editors.md (Support status), and fixes come as pull requests following docs/contributing.md.

### 4.5 Compatibility

`credential_process` is part of the standard credential chain of AWS CLI v2 and the current SDKs, so Terraform, CDK and SDK-based MCP servers work, as long as they run **inside** the container. Tools that need a static `~/.aws/credentials` do not, by design.

### 4.6 Security invariants

- The host `~/.aws`, the SSO token cache and the tool configuration are **never** mounted or copied into the container. One exception, chosen by the user for `ide: kiro`: Kiro's own login (`kiro-auth-token.json` and the IAM Identity Center client registration it names, nothing else of the cache), shared like the agents' logins, because Kiro's AI runs in the container; it is scoped to Kiro, not to AWS accounts.
- The container sees only the session profiles; each is restricted by a resolved session policy. **Fail-closed**: a profile without a resolvable policy gets no credentials.
- Credentials exist only while a session is active.
- Session policies are decided on the host; the container can only *request* changes, and only the user approves them.
- Container-writable paths shared with the host: the workspace, its own agent home (`~/.claude`, `~/.codex`), Kiro's login directory (`~/.aws/sso/cache`, `ide: kiro`), the permission-request directory and the journal's record directory. The host treats everything read from them as untrusted input (no symlink followed, sizes capped).
- The chat the analyses read is the host's journal of it, never the agent's own transcript; every prompt and tool call runs only once the host holds its record (fail-closed).
- The container cannot change its own confinement (`.devcontainer/`, `.git/config` and `.git/hooks` are read-only; `commondir` and `config.worktree`, which git also reads and the container can create, are covered by the git review at stop, and at every check of live monitoring) and gets no Docker socket, gpg-agent or X11 socket; git uses neither the host's git credentials nor an SSH agent VS Code may forward (only tokens named in `git.credentials`).
- The tool never uses the agent's credentials for its own operations.
- Every model call on session data (report, request review, live monitoring) runs in the analysis sandbox (4.7) or as one tool-less Bedrock call, and only when the user enabled it. The Web UI's help assistant (on by default) runs the same way and is sent no session data: the question, the last turns and documentation sections picked on the host.
- The role always denies `sts:AssumeRole*` and changes to itself; every other escalation deny is per session. The session policy repeats the AssumeRole deny unless the policy simulator shows the role denies both; a session that the role and its policy allow IAM escalation gets a deny on changing its own role, whatever the guard level.

### 4.7 Analysis sandbox

A disposable, locked-down container with only one agent's CLI, Claude's (`cactus-analyzer`) or Codex's (`cactus-analyzer-codex`, `analysis.engine: codex`, the default with Codex alone): read-only root, tmpfs home, no capabilities, resource limits, non-root; only the prompt file (and for Codex the system prompt and schema) mounted; tools, settings, hooks and MCP disabled (Codex: every tool feature by name, version pinned, no config file, no session kept); JSON output validated against a schema. The evidence is untrusted: nonce-delimited, the model is told never to follow instructions in it and to report them as prompt injection; deterministic findings are computed in code and always shown.

### 4.8 Permission request channel

A **shared-directory channel** (requests one way, answers the other) instead of a network endpoint: no listener, identical on every platform, 1–2 s polling. Requests are parsed as hostile input (regular files only, name and size caps, field-by-field validation). The tool warns, the user decides.

### 4.8b Chat journal

The agent must write its transcript, and whatever it runs can write it too (same user; an append-only file needs a capability the container lacks and a file system that supports it everywhere). So a host thread copies every line appended to the agent's transcripts into `sessions/<id>/journal/` (never mounted), and both agents' managed hooks (`UserPromptSubmit`, `PreToolUse`) run `cactus-record`, which drops the hook's input in a container-writable directory and waits for the host's answer in a read-only one: the host copies the transcript (both agents write a tool call before the hook runs) and records the input first. No answer in 20 s and the call is refused (a hook that times out would let it through). What was copied is compared with the container's files (tail at every pass, all every minute and at stop): a file shrunk, rewritten or deleted afterwards is a tamper event with the lines it took away, evidence for the AI analysis only (no notification or finding by itself: agents rewrite their history for good reasons). Same shape as 4.8: files only, no listener, identical on every platform. Limit: the agent can add forged records, not remove real ones.

### 4.9 Git and network

- **Git**: the container's git reads only a host-written, read-only config (`GIT_CONFIG_GLOBAL`, `GIT_CONFIG_NOSYSTEM`); tokens are dedicated ones named in the config, served per `owner/repo` glob, deleted at stop and on revocation. The token's scope is the limit.
- **Egress**: `allowlist` sessions run on an internal Docker network whose only way out is a per-session proxy container (CONNECT only, allowlist decided on the host, names resolved and checked by the proxy, fail-closed). Chosen over iptables in the container (needs privileges the container lacks) and on the host (not portable to Docker Desktop).
- **Live monitoring**: a thread in the session's host process triages new activity with a small model; windows without AWS activity, requests or refusals cost nothing; the final report reuses the reviews.
- **Budget**: counted on the host every minute, tokens from the journal (no model), the AWS spend from the monitor's review of each window (no extra call). Over a limit the user is notified and offered stop/revoke; the tool acts on its own only with `budget.enforce`, set beforehand by the user.

## 5. Stories

### Main ✅

- ✅ **M1. Agent in VS Code inside the container**: generated `devcontainer.json`, VS Code attached directly, git config and hooks protected and reviewed at stop.
- ✅ **M2. Single account**: the cactus role (CloudFormation template), assumed from the SSO profile.
- ✅ **M3. Read-only session policy** by default.
- ✅ **M4. Documentation**: README, setup guide with WSL notes and troubleshooting.
- ✅ **M5. Configuration file** with precedence and an annotated example.

### Improve ✅

- ✅ **I1. Multi-account** in one organization: several profiles (globs), one rotation loop, a confirmed policy table, a role per profile.
- ✅ **I2. Offline activity report**: chat and CloudTrail write events, deterministic findings, observed-actions policy, sandboxed analysis. A session without AWS credentials is reported too, on its chat, requests and refusals alone.
- ✅ **I3. Custom session policies**: managed names, short forms or ARNs, and inline JSON, within the size limits.
- ✅ **I4. Inline deny on role assumption**, always.

### Optional ✅

- ✅ **O1. Automatic analysis** after the session ends (opt-in). Configured like the live monitor: `analysis.auto_minutes` and `analysis.monitor_minutes`, minutes, 0 is off, both off by default; per session `--scan after=N,every=N`.
- ✅ **O2. Escalation guard**: graded session levels focused on privilege escalation (security features are left to SCPs); raised to `medium` when a profile's session policy and role both allow IAM escalation (the terminal asks; the UI's session form says so before the start, opens Advanced and moves the slider to medium). A level chosen for the session, `off` included, is left alone.
- ✅ **O3. Report level**: critical, medium, low (with read events).
- ✅ **O4. Session context for the agent**: managed instructions with the policies and the rules.
- ✅ **Git clone mode** (`git.clone`, off by default): the container gets a copy of the repository (`git clone --local --no-hardlinks` under `~/cactus-clones/`, no remote), never the workspace. The agent asks with a `git-push` request; the host fetches the branch from the copy into `refs/cactus/incoming/` of the user's repository over `file://` (upload-pack, never git run inside the copy), shows commits and diff, and on approval creates or fast-forwards the branch, only for `git.push_branches` (`agent/*`) and never a checked-out one. At stop (or `cactus stop` after a crash) the copy's other branches are saved under `refs/cactus/<session>/` and the copy deleted. Hardlinks were rejected: shared object inodes the container could rewrite in place.
- ✅ **Allowed tools** (`allowed_tools`, Settings → Advanced): the only tools (names or globs, MCP's `mcp__<server>__<tool>` included) the agent may call; the host's journal answers any other PreToolUse record with a refusal that `cactus-record` turns into exit 2, so the call never runs, for every agent and the editor's own AI. Claude Code also gets `allowManagedMcpServersOnly` with the servers the list names. The agent is told the list; refusals are shown live and counted in the report.
- ✅ **O5. Permission requests** (`cactus-perm`): request, edit, approve for the session or the workspace, give back, deny. With `egress: allowlist`, a `network` request asks for hosts: approved in the terminal, Web UI or extension, they are added to the running proxy's allowlist file (re-read at the next connection; the deny list still first; no private addresses), and `a` saves them for the workspace.
- ✅ **O6. AI review before the user answers**: only with the analysis enabled; compares the request with what the user actually asked in the chat and goes in depth only on broad or risky permissions the agent claims are needed. Advisory.

### Extras (added along the way) ✅

- ✅ **E1. Web UI and VS Code extension** on a local API: sessions, permission requests, reports, settings, documentation. Both say when they and the server come from different versions (the API revision).
- ✅ **E2. `cactus setup`**: roles as StackSets on OUs or stacks in one account, and the matching client settings. From flags for the common cases (`-p profile=policy`, `-m management -o ou=policy`, `-a bucket`; that policy is the role's own, the ceiling of its sessions), with who to trust (the profile's permission set, or for any other profile its own role or user; `-t` names a permission set or an IAM principal ARN with wildcards), the region and the organization id read from the deploying profile and shown before the confirmation; the ceiling a managed policy or a JSON policy file (`<role>-Ceiling`); from a setup file for the rest. The policy is always spelled out and a profile without a region is asked about: no default stands in for either. It deploys AWS only; the file's optional `profiles:` (globs) is the one client-side key, and no session policy is ever written.
- ✅ **E3. Organization settings files**, selectable per command or in the UI.
- ✅ **E4. Athena** on the organization trail in the log archive account, for reports across accounts and beyond 90 days.
- ✅ **E5. Source identity**: who ran a session, from what AWS recorded.
- ✅ **E6. Revocation** of grants and of the whole AWS session, old credentials included (was L2).
- ✅ **E7. IAM Access Analyzer** checks on permission requests, with a suggested fix.
- ✅ **E8. Sessions without AWS**; extra VS Code extensions and image tools, and the removable built-in ones (Live Preview, AWS CLI, Terraform) left out with a `-<id>` entry or a chip's ✕.
- ✅ **E9. Agent sign-in modes**: claude.ai login (default) or Amazon Bedrock through a dedicated, ready-made Claude profile copied into the container (was L8). The analyses' engine is independent of it: the agent's CLI in the sandbox, signed in as the agent is (on Bedrock with the agent profile's temporary credentials), by default; or, with `analysis.engine: bedrock` (or `analysis.profile` set), the cheapest Nova models that do the job, with the tool's own profile and nothing to enable: no Claude or OpenAI tokens spent on analyses.
- ✅ **E10. Host time zone in the container**; the package in `src/`; terminal banner; orientation file for coding agents (`AGENTS.md`).
- ✅ **E12. Two agents in one session, everywhere the choice is made**: `agent:` takes a list; the CLI, the API, the Web UI (checkboxes on the start form, out of *Advanced*, and in Settings) and the extension (a multi-select in *Customize* and *Edit & Start again*) take one agent or both; sessions, reports and the report's header name the agents and the editor; Codex, Cursor and Kiro are marked experimental in every chooser. A Web UI build older than the server (its `index.html` names the API revision it was made for) gets a notice to rebuild instead of silently lacking options. Tested with unit tests, an end-to-end scenario with both CLIs and scripted models, and on WSL with both logins adopted from the host (Codex's signed in on Windows).
- ✅ **E13. Architecture and design section** of the docs (`docs/design/`): how it works, per area, with the platforms' and technologies' differences and how to keep an editor from reopening a finished session on each platform; the user pages link to it instead of carrying design notes.
- ✅ **E11. API token**: every `/api/` call needs a token (32 random bytes in `~/.cactus/api-token`, 0600, host only, new at every server start so a token caught by something else on the port while the server was down is worthless), with nothing to type: the extension reads the file, the launcher, the shortcut and the extension open the Web UI with a one-time HMAC login code in the fragment that the page trades for the token and keeps in its origin's localStorage (not a cookie: cookies ignore the port, so a container's forwarded web server would receive it). Keeps out containers that reach the host's loopback (Docker Desktop, colima, podman), other users and web pages; not other programs of the same user, which can read the file as they can read the SSO cache. Public: the health check, the code exchange, the OpenAPI schema and the repository documentation; no Swagger or ReDoc pages (CDN scripts on the token's origin). Clients check the server first (a challenge answered with an HMAC under the token) before sending it; the extension's settings are user-only (`scope: application`) and loopback-only. The Web UI is on a port chosen at random at every start (`cactus-ui --ui-port` fixes it, for those who accept the risk), the fixed API port turns browsers away with a script-free page, so no state a browser kept for an old origin is reused. A session refuses a workspace containing the running Cactus or its venv.
- ✅ **E15. Help assistant in the Web UI** (`assistant:`, on by default, off in Settings): a button at the bottom of the sidebar; questions about Cactus answered on the analyses' engine and cheapest model (Claude Haiku or Codex at low effort in the analysis sandbox, Nova Micro on Bedrock), tool-less. Read-only access to the documentation through the prompt: the pages' index and the sections a host-side keyword search (BM25, words cut to four letters so that a question in Italian meets the English terms) picks, ~5k tokens a question. Guardrails in its system prompt (Cactus only, documentation only, never how to get around a control, no secrets repeated), the question and the documentation nonce-wrapped as data, a JSON answer validated; the host keeps only existing sources and only links into the documentation. Two questions at a time.
- ✅ **E16. Session budget** (`budget.agent_tokens`, `budget.aws_usd`, `budget.enforce`; `-b tokens=N,aws=USD,enforce=BOOL`; the start form and Settings; none by default): agent tokens counted on the host every minute from the journal (input, cache writes, output; cache reads shown apart; Codex's resumed threads counted from this session only; the editor's own AI not counted); the AWS spend, only with `analysis.monitor_minutes`: the resources agents start most (EC2, EBS, NAT, public IPv4, interface endpoints, load balancers, RDS/Aurora, DocumentDB, Neptune, ElastiCache, EKS, OpenSearch, Redshift, KMS keys, secrets, hosted zones) priced on the host from their CloudTrail events and the AWS Price List (`pricing:GetProducts` on `budget.pricing_profile` or the session's profiles; EC2 without it from the public data of AWS's pricing pages), tracked by resource id until stopped or deleted; the rest estimated by live monitoring's model in the same review, which also checks the host's prices (no tool, no web access: it reads session data). Commitments and costly subscriptions (reservations, Savings Plans, Shield Advanced, domains, Provisioned Throughput...) alert deterministically in monitoring and in the report, whatever the budget. The estimate is said to be approximate wherever it is shown, with what it cannot see (data events, usage without a call, resources started by other services, other regions). Over a limit: a notification (Web UI, VS Code, terminal) offering stop the session or revoke its AWS credentials; with `enforce` (off by default) tokens stop the session and AWS revokes its credentials. With `ask_access` the agent's instructions state the budget and the check, and `cactus-budget.txt` in its managed directory shows what is left. `budget.json` per session, shown in the session's details. Not done: a budget over several sessions; real costs from the billing data (Cost Explorer lags by hours).
- ✅ **E14. Any setting for one session, the same from the terminal and the Web UI**: `cactus start --set KEY=VALUE` (`KEY+=VALUE` adds to a list) sets any key of the config file for one session, written into the file's data before parsing so it is checked as in the file; `--git token=HOST|none` chooses among the config's tokens. `start` keeps its flags few: related settings share one option of KEY=VALUE items (`-b` budget, `-w` tools and extensions, `--egress`, `--git`, `--scan`), where any other key of that section is set as `--set` would; `report` was renamed `scan` (kept as an alias). The start form's network and git fields become the same `--set` items on the server, so its equivalent command is exact and Start again replays it. The form also takes git tokens for one session (a host, the path of the token file on the host, repository globs; never the token). In the form and in Settings a built-in allowlist host is denied, and a built-in deny entry lifted (`egress.undeny`), with ✕ on its chip; a struck entry is given back with ↺.
- ✅ **E17. A profile's role in `-p`, and sessions on a profile's own role**: `-p PROFILE:ROLE` names the role to assume in that profile's account (start and setup), `-r` the role of every profile. `-p PROFILE/n`, `-n` or `no_role:` assume the role the profile switches to (`role_arn`, from its `source_profile`, `external_id` passed on) with the session policy and no cactus role, for administrators of the management account who deploy nothing (`OrganizationAccountAccessRole`, `AWSControlTowerExecution`): no ceiling but that role, so the docs recommend a deployed role; the session policy's `sts:AssumeRole*` deny stays at every guard level; Identity Center profiles (no `role_arn`), `mfa_serial` and `credential_source` are refused with the reason. `-p PROFILE:ROLE/n@SOURCE` (and `no_role` entries `{profile, role, source}`) names the role of the profile's account (from its `role_arn`, `sso_account_id` or caller) and the host profile that assumes it, so a management profile and Identity Center profiles do without a `role_arn` profile per account; a glob that matches SOURCE includes it on its own account's role, or leaves it out when `iam:GetRole` finds no such role there; the host's IAM calls on the role assume it from SOURCE. The Web UI's form has the per-profile and the global switch, and the source.
- ✅ **E18. Install script** (`install.sh`, WSL, Linux with apt, macOS with Homebrew): checks git, Python with venv, the AWS CLI v2, a running container engine, the editor (`--ide`, VS Code by default) and its attach extension (Kiro: Open Remote - SSH 0.4.0 or later, from its marketplace), installs what is missing after asking (`--yes`, `--check`), installs cactus in a venv and puts its commands on the PATH; what needs root or Windows' side is printed for the user. Tested on WSL (check mode) and in an Ubuntu 24.04 container (full install).
- ✅ **E19. Session timeline in the Web UI**: a session's chat (from the journal), its CloudTrail calls (from the last scan's `evidence.json`: no AWS call), its permission requests (when answered, and those waiting) and its refusals (egress proxy, `allowed_tools`) on one time axis, one lane each, with a list of the same points below; denials stand out (shape and colour) and can be shown alone. A session not scanned yet says so and offers the scan. Read on the host with the report's readers and caps, shown as text only.

### Low priority (future work, only on explicit request, one item at a time)

- ✅ **L1. Git access from the container**: git reads only a session config the host writes (`GIT_CONFIG_GLOBAL`, read-only), so VS Code's copied `~/.gitconfig` and its forwarding of the host's git credentials are not used; identity copied from the host (name and email only) or set; dedicated HTTPS tokens per host (`git.credentials`), served by a helper only for the listed `owner/repo` globs, deleted at stop and on revocation. The token's own scope is the limit. VS Code's own ways in are off too: no inherited credential helper, no terminal askpass, no GitHub account for git (`git.terminalAuthentication`, `github.gitAuthentication`, `GIT_TERMINAL_PROMPT=0`). `git.ssh_key` (off by default) copies one private key in for SSH-only remotes, deleted with the tokens; `git.host_config` names the keys of the host's git config to carry over, refusing the ones that run a command or hand out credentials. A session that adds VS Code extensions says so at the start: an extension in the container can ask the host's VS Code for the account signed in there.
- ✅ **L3. Egress control** (`egress: allowlist`, `--egress`): the work container is on an internal Docker network whose only way out is a per-session proxy container (standard-library CONNECT proxy, read-only, no capabilities) that lets through HTTPS to the allowlist: AWS endpoints minus the host families anyone can own, the model's API, VS Code, package registries, `git.credentials` hosts, `egress.allow`. Built-in names must resolve to public addresses. Refusals are logged, reported and notified in numbers; fails closed. Every preinstalled tool is pointed at the proxy by the container's environment (both variable spellings, plus npm's and pip's own), and the managed instructions tell the agent so, so a 403 is read as a host that is not allowed rather than a tool to reconfigure; the end-to-end suite checks the AWS CLI, git, Terraform and Python through it. `egress.deny` takes back any host, built-in entries included; `egress.undeny` lifts an entry of the built-in deny list (an API Gateway or load balancer of the user's own), only those entries, only when the user says so. The proxy decides on the CONNECT target, resolves it itself and connects to the address it checked, so the container's hosts file, a Host header, an SNI, an IP literal or a rebinding answer change nothing; domain fronting through an allowed service remains (no TLS inspection). `egress.analysis` does the same for the analysis sandbox (model API only), always with `auth: bedrock`, whose sandbox holds the agent profile's credentials. No TLS inspection: an allowed service is still a way out.
- ☐ **L4. Container hardening** that further limits reaching the host.
- ◐ **L6. Live detection** (`analysis.monitor_minutes`, off by default): every N minutes the new CloudTrail events, permission requests and refused connections of a running session are triaged by a small model (Haiku in the sandbox, Nova Micro on Bedrock) with the user's requests and the earlier verdicts; windows with no such activity cost no model call. Anomalies (the model's verdict; a planted delimiter; the report's deterministic checks when the model cannot run) raise a UI/VS Code notification and a revocation offer (terminal prompt, Revoke button). The final report reuses the reviewed windows instead of re-sending them. Not done: messaging channels outside the UI (e-mail, chat).
- ✅ **L7. Tamper-resistant chat log** the agent cannot modify, instead of the local transcript, for every supported agent: the host's journal (4.8b). Every prompt and tool call is on the host before it runs (managed hooks, fail-closed); transcripts are copied as they grow and checked afterwards. A change after the fact is recorded with the lines it took away but raises nothing by itself (agents rewrite and compact their history): it is evidence for the AI analysis (report, live monitoring; off by default), which reports it only when what was hidden is destructive, risky or not asked for. The report, the request review and the monitor read the journal; older sessions fall back to the agent's transcript, and the report says so. Not done: telling a record forged by the agent from a real one (it can add, not remove).
- ✅ **L9. Other coding agents** (experimental): OpenAI Codex (`agent: codex`) as a second record: the `openai.chatgpt` extension, `CODEX_HOME` per workspace, its login (ChatGPT or an API key, `auth.json`) shared between workspaces, or Amazon Bedrock through its built-in provider with the agent profile; managed instructions, hooks and Bedrock in `/etc/codex/requirements.toml`; `agent_cli` bakes `@openai/codex`; the report parses its rollouts. Tested end to end with the real CLIs and a scripted model on WSL, native Ubuntu and native Windows (Podman, since dropped), where it found the journal's records unreadable (fixed); the extension installs and runs in VS Code (WSL, Ubuntu), Cursor and Kiro (WSL). The analyses run on the session's own agent in the sandbox (Codex on its shared login when Codex is the only agent; `analysis.engine: claude|codex` only picks between two agents, `bedrock` applies to every session; the report follows the session's agents, not the config's, and a session with no agent runs on the config's `analysis.engine` claude or codex when it names one, else on the agent the config names). Not done: Gemini CLI.
- ◐ **L10. Other editors** (experimental): Cursor (its Dev Containers extension, its own authority, `@wsl+<distro>` on WSL) and Kiro (over SSH, see 4.4), `ide:`/`--ide`, with the session window's extension for each and their download hosts in the egress allowlist. Tested on WSL with `cactus start`: Cursor 3.22.7 (not signed in to Cursor) starts the session's container from the generated devcontainer.json, installs the agent's extensions and runs them under the journal's hooks; its window is closed at stop by the WSL fallback (title `[Container <name> (<id>)]`). Kiro 1.1.14 with Open Remote - SSH 0.3 (0.4.0, the release now required, not yet run on the platform test machines): cactus starts the container with the Dev Containers CLI, installs Kiro's server and the extensions, Kiro connects through the generated `~/.ssh/cactus.conf` (wsl.exe + docker exec + sshd -i), the window closes at stop; the end-to-end suite checks the SSH channel (nothing listens, no forwarding back). Kiro sessions get devcontainer.json's editor settings as machine settings, the container's environment (sshd is started by a wrapper that hands it containerEnv as SetEnv: sshd alone gave the editor's server a clean environment, without the agent's home, git's config or the egress proxy; checked in the end-to-end suite), and no automatic port forwarding. Kiro's own AI (`kiro.kiroAgent`, a workspace extension) runs in the container's remote extension host: with the remote-trust prompt declined it never registers its sign-in and the sign-in page waits forever (seen in Kiro's log); it signs in with the host's Kiro login, shared like the agents' logins (the token and its client registration only, in a writable `~/.aws/sso/cache` mounted inside the read-only `~/.aws`), and its service hosts are in the allowlist. Not yet verified in the GUI: Kiro's AI signed in in the container. The editor's own AI: Cursor and Kiro get no agent (`agent: none`) and no extension unless chosen; their AI gets the session's rules and the journal's hooks through the editor's own mechanism, read-only in the container (Kiro: global steering `~/.kiro/steering/cactus.md` and v2 global hooks `~/.kiro/hooks/cactus.json`, whose JSON-on-stdin, exit-2 contract is Claude Code's, found in its extension's code; Cursor: the administrator's `/etc/cursor/hooks.json`, which its workbench reads from the remote, and the rules as `sessionStart` additional context); the hooks run `cactus-record <editor>`, whose records the journal keeps apart and the report, the monitor and the request review read as that AI's chat (prompts and tool calls; its replies are not recorded). Kiro checked in the end-to-end suite (files read-only, a record reaches the host); Cursor not yet checked in its window. Native Ubuntu (headless desktop) and native Windows (since dropped; Cursor 3.22.7, Kiro 1.1.70, unattended, Cursor not signed in): both attach (Kiro over SSH on Windows too) and install the agent's extension, the container is removed at stop, but the windows stay open: the extensions in the container, the session window's included, start only with Cursor's extension host (sign-in) or once Kiro's remote-trust prompt is answered (on WSL Kiro's remote extension host was seen not to start before it), and Cursor then tries to create the container again, which cannot start. Not done: the window at stop outside WSL with a signed-in Cursor and a trusted Kiro; Cursor and Kiro on macOS; JetBrains Gateway.
- ☐ **L11. More sign-in modes**: Google Vertex AI / Agent Platform, Microsoft Foundry, an Anthropic API key through a key helper, an LLM gateway, Bedrock's Mantle endpoint. Same rule as Bedrock: short-lived, delivered read-only, never a copy of host credential files.
- ◐ **L13. Every feature tested for real on every platform, automatically**:
  - **What it runs**: one command (`tests/infra/scripts/full-run.sh`), which a coding agent can run, puts Ubuntu and WSL on AWS Spot machines, and macOS on a Scaleway Mac mini or an EC2 Mac. On each it runs the unit tests, the end-to-end set, the Web UI in Playwright's Chromium, the VS Code extension in a real VS Code, and every agent in every editor. It then collects JUnit results and coverage and destroys the machines.
  - **The end-to-end set** now also covers:
    - permission requests answered through the Web UI's API against real AWS (approve, edit, always, restart, take back);
    - Access Analyzer's real findings, and the escalation guard's denies evaluated by IAM;
    - multi-profile sessions;
    - budget enforce, with a scripted model;
    - every start flag;
    - cleanup after a killed session and the git review;
    - the `cactus-ui` process;
    - `cactus scan` on CloudTrail.
  - **Opt-in**: the AWS scenarios (`--aws`) assume a test cactus role deployed from the product's template, trusted only by the machines' own instance role, so no user credentials reach the machines. The ones that change IAM, wait for CloudTrail, or call a model each need their own switch.
  - **Not done**: a first full run (the new suites have only been checked to skip cleanly); GitHub-hosted runners, once the repository is public.
- ✅ **L12. Native Linux and macOS validated**: the unit tests and the end-to-end set without AWS (egress allowlist, git tokens, confinement as the kernel sees it) pass on native Linux (Ubuntu 24.04, Docker Engine) and macOS (macOS 26 on Apple silicon, colima); on both, VS Code opens on the container, `cactus stop` works, the Web UI starts sessions and its shortcut (an application entry and a desktop copy on Linux, an app in `~/Applications` with a Desktop alias on macOS) opens the browser signed in. The session window closes itself at stop on every platform (an extension in the tools image). Native Windows passed the same, then was dropped (section 3): on Windows, cactus runs in WSL. macOS: VS Code is opened on the Docker CLI's current context (colima's), and colima's file sharing needs no user-id mapping.

## 6. Non-goals

- No AWS-hosted runtime components: no Lambda, no CloudWatch pipelines, no IAM Roles Anywhere. (The Athena table of E4 is optional, read-only reporting over logs that already exist.)
- No proxy that re-signs requests.
- No network listener reachable from the network (the Web UI API binds to 127.0.0.1); the only listener a container can reach is its own session's egress proxy, on the session's internal Docker network.
- No decision on the user's behalf: checks and reviews advise, the user answers. The one exception is one the user makes beforehand: `budget.enforce`.

## 7. Repository layout

```
src/                   the host tool: package `cactus` (Python 3, boto3, pyyaml)
  container-bin/       cactus-perm, mounted read-only into the container
  devcontainer-image/  the tools image
  sandbox/             the analysis sandbox: Dockerfile, prompts, JSON schemas
  egress-proxy/        the egress allowlist proxy: Dockerfile, a standard-library CONNECT proxy
api/                   local API for the Web UI and the VS Code extension
ui/web, ui/vscode-extension
templates/             CloudFormation: the cactus role, the Athena audit table
examples/              annotated cactus.yaml, setup files, policies
docs/                  user guide: getting started, AWS setup, CLI, UI, sign-in, the features (policies, requests, reports with monitoring, budget and the journal, container, network, git), reference (configuration, agents and editors, platforms and engines, troubleshooting); development.md, contributing.md
  design/              architecture and design: how each part works and why (no code details)
tests/, tests/e2e/     unit tests (AWS stubbed, Docker faked); opt-in end-to-end scenarios by need and platform (WSL, Linux, macOS, Windows)
tests/ui/              opt-in Web UI tests in a real browser (Playwright); the extension's are in ui/vscode-extension/src/test
tests/infra/           throwaway AWS Spot machines (Scaleway for macOS) that run every suite on every platform
AGENTS.md              orientation for coding agents working on this repository
```

## 8. Definition of done

- Unit tests keep passing (`pytest`); AWS is stubbed with `botocore.stub.Stubber`, Docker is faked.
- The end-to-end scenarios (`CACTUS_E2E=1 pytest tests/e2e`), the Web UI tests (`tests/ui`) and the extension tests keep passing on the platforms they target (run on the platform machines, `tests/infra/scripts/full-run.sh`). They create nothing in AWS. Their calls are STS, dry runs, refused or read-only IAM calls and IAM Access Analyzer. Only the `aws_write` scenarios, opt-in, change IAM: an inline policy on the cactus role, removed afterwards.
- README and `docs/` updated; this file's statuses updated.
- A short summary for the user: what was built, how to test it, known limits.
