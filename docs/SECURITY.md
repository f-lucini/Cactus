# Security model

What the tool enforces, what it only reports, and what it does not cover.
Everything here describes what the code does today; there are no planned or
optional controls in this document.

The question the tool answers: *Claude runs with an AWS role and a shell. What
can go wrong, and what stops it?* Assume the model is steered by content it
reads — a file in the repo, a web page, an EC2 tag returned by the CLI. Every
control has to hold against *Claude itself* acting maliciously.

## What the container can access

- AWS credentials for the **session profiles** only (one, or several accounts of the same organization), each restricted by its resolved session policy (`ReadOnlyAccess` unless mapped otherwise), valid for at most one hour. A profile without a resolvable policy stops the session before any credential is issued (fail-closed). They are mounted read-only as the container's `~/.aws`.
- The workspace directory.
- Your Claude Code **login** (a copy of `claude-auth/.credentials.json` in its own `~/.claude`, kept in step by the host) — and nothing else from other sessions.
- With `ask_access` (the default): a generated `CLAUDE.md` at `/etc/claude-code`, read-only, plus the `cactus-perm` command (read-only), a directory it can write requests to, and a read-only directory where the answers appear. It can *ask*; only you can grant.

## What it cannot access

- Host `~/.aws` (SSO tokens, profiles), the tool config, session metadata, the permission log, the workspace's persistent grants.
- Docker socket, SSH agent.
- Other sessions: separate Docker network, separate `~/.claude`, separate credentials.
- Its own confinement: `.devcontainer/`, `.git/config` and `.git/hooks` of the workspace root repo, `~/.aws` and `/etc/claude-code` are mounted read-only.

## Container hardening

Set in the generated `devcontainer.json` ([src/devcontainer.py](../src/devcontainer.py)), rewritten on every start:

| Protection | Why |
|---|---|
| `--cap-drop=ALL` plus CHOWN, DAC_OVERRIDE, FOWNER, SETGID, SETUID, AUDIT_WRITE | Minimal capability set the base image needs |
| `--security-opt=no-new-privileges` | No setuid escalation; `sudo` does not work inside the container |
| `--network=cactus-<hash>` | Own network, no route to other sessions' containers |
| `init: true` | Proper PID 1 |
| `~/.aws` is the session directory, read-only | No `~/.aws/credentials` can exist; `AWS_EC2_METADATA_DISABLED=true` removes the IMDS fallback too |
| `aws`, `terraform` and (opt-in) `claude` baked into a prebuilt image (root, `/usr/local`, from verified sources) | The image `cactus-devcontainer` is built once from [src/devcontainer-image/Dockerfile](../src/devcontainer-image/Dockerfile) and referenced by name with no features, so nothing is downloaded, compiled or run when the container starts (no `postStartCommand`). The AWS CLI zip is GPG-signature-verified against the AWS CLI team's key; Terraform comes from HashiCorp's GPG-verified APT repo. With `claude_cli`, the CLI is in a separate image tag and `DISABLE_AUTOUPDATER=1` keeps it from replacing itself at run time |
| `NPM_CONFIG_IGNORE_SCRIPTS=true` | `npm install` cannot run lifecycle scripts |
| An empty read-only file over `/tmp/.X11-unix/X0` and `~/.gnupg/S.gpg-agent` | Blocks the host sockets VS Code forwards on its own — see [Sockets VS Code forwards from the host](#sockets-vs-code-forwards-from-the-host) |
| `DISABLE_IAM_POLICY_AUTOPILOT_TELEMETRY=true` | The IAM policy generator in the image sends no usage telemetry from a session |
| `TZ=<host time zone>` | Not a protection: the container shows the host's local time (shell, git, logs) instead of UTC. Read from `$TZ`, `/etc/timezone` or the `/etc/localtime` link on the host ([src/host.py](../src/host.py)); omitted when it cannot be told |

## Sockets VS Code forwards from the host

VS Code's Dev Containers extension forwards two of the host's Unix sockets into
every container it starts. It does this on its own — nothing in
`devcontainer.json` asks for it — and reports what it did in the container's
environment:

```
REMOTE_CONTAINERS_SOCKETS=["/tmp/.X11-unix/X0","/home/vscode/.gnupg/S.gpg-agent"]
```

Both are real container → host bridges, and on a WSL/WSLg host both are live:

- **`S.gpg-agent`** reaches the host's `gpg-agent` on its *restricted* socket.
  Restricted mode blocks agent administration, but signing and decryption are
  the point of forwarding it: a process in the container can ask the host agent
  to use the host's private keys. What it cannot do is read the keys or, without
  the host's public keyring, easily enumerate them.
- **`X0`** reaches the host's X server. Under WSLg that server is alive and
  **accepts unauthenticated clients** — a connection setup handshake from inside
  the container is accepted outright. A client on that display can read the
  clipboard, capture the screen, and inject synthetic keyboard and mouse events
  (XTEST) into host windows. Keystroke injection into a host terminal is host
  code execution, which also puts the host's own AWS CLI within reach — so this
  one does bear on what cactus is for, not just on a wider threat model.

VS Code has no setting to turn this off
([#8031](https://github.com/microsoft/vscode-remote-release/issues/8031) is open,
[#11098](https://github.com/microsoft/vscode-remote-release/issues/11098) was
closed as not planned), so cactus takes the paths away instead: an empty
read-only file is bind-mounted exactly where the forwarding relay wants to create
each socket, and the `bind()` fails. The parent directories stay writable, so
nothing else in the container changes.

What you give up: GPG commit signing with the host's keys from inside the
container, and running a GUI program from the container on the host's display.
Neither is something a cactus session does, so the block is not a setting: it is
always on (the former `forward_host_sockets` key is ignored with a warning).

## AWS permissions: three layers

1. **Session policies**, set by the tool on every `AssumeRole` and decided on the host: up to 10 managed policies plus one inline document per profile (see [Session policies](../README.md#session-policies) in the README). Default `ReadOnlyAccess`.
2. **Role policy**, the ceiling: `RolePolicyArn` in the CloudFormation template (default `PowerUserAccess`, so custom session policies can widen without redeploying the role). The role in each account stays the ceiling whatever the mapping in the config says: a session policy can only narrow it. `--role` / `role_name` / `roles` choose *which* role is assumed; they never change what a role allows.
3. **The role's deny** that no session policy can lift: `sts:AssumeRole*`, always, from [iam/cactus-agent-role.yaml](../iam/cactus-agent-role.yaml); every other escalation deny is per session — see [Escalation guard](#escalation-guard).

Effective permissions are the intersection of 1 and 2 minus 3 (and minus the inline deny below).

> **Session policy size (AWS STS, 2026).** The inline `Policy` plaintext (inline JSON + the managed policy ARNs) still cannot exceed **2048 characters**; the tool checks the inline document against that and warns at 80%. STS now also assembles the whole session token — managed + inline + tags, compressed — under a single **4096-byte** limit, reported as `SessionTokenUtilization` (`PackedPolicySize` is deprecated and mirrors it); `PackedPolicyTooLarge` is about that combined budget. This is why the inline escalation-guard sets are compact and budgeted (at most half of the limit for `high`).

### Escalation guard

The escalation guard is a graded set of denies over the known privilege-escalation surface, added to the session's inline policy. **An explicit Deny always beats an Allow**, so nothing it denies can be granted back through `cactus-perm` during the session. The levels are graded by whether an action is *ever* legitimately needed, so the lower ones do not block dual-use operations:

| Level | Adds (over the level below) | Never blocks |
|---|---|---|
| `off` (default) | `sts:AssumeRole*` only — the same deny the role always carries | everything else |
| `low` | identities or credentials that outlive the session (IAM users, access keys, login profiles, service credentials, uploaded keys/certificates, new or rewired SAML/OIDC providers); `cloudtrail:StopLogging` and `cloudtrail:DeleteTrail` | `iam:PassRole`, IAM policy edits (deploys need them) |
| `medium` | `iam:PassRole`; creating roles; rewriting identity/permission policy (attach/put/detach/delete policy, policy versions, trust policy, permission boundaries, group membership); Identity Center account assignments and permission-set policies | code you run as your *own* session role |
| `high` | running code as an *existing* role without `iam:PassRole` (Lambda code/config, Glue, SSM/ECS exec, EC2 Instance Connect, CodeBuild, CloudFormation stacks and stack sets, EC2 user data and launch templates, SageMaker presigned URLs) | — |

The sets focus on privilege escalation. Switching off the account's security features (the rest of CloudTrail, Config, GuardDuty, Security Hub, EventBridge rules) is the job of the organization's SCPs, which normally deny it to everyone; only the two cheapest and most fundamental CloudTrail actions are kept here.

**Automatic `medium`.** At start the tool checks, per profile, whether the session could escalate its own privileges: whether the session policy (the managed documents, read with `iam:GetPolicy`/`GetPolicyVersion`, plus the inline one) **and** the role (IAM's policy simulator, `iam:SimulatePrincipalPolicy` on the role) both allow any of `iam:PassRole`, `iam:CreateRole`, `iam:AttachRolePolicy`, `iam:PutRolePolicy`, `iam:CreatePolicyVersion`, `iam:UpdateAssumeRolePolicy` — typically an `AdministratorAccess` session on an `AdministratorAccess` role. If so, and the session's level is below `medium`, the terminal asks whether to raise those profiles to `medium` (Enter = yes); the Web UI and `--yes` raise them without asking, and the session shows a yellow triangle (⚠️ *guard: medium*, with the actions found) in the Web UI and in VS Code. `PowerUserAccess` and `ReadOnlyAccess` never trigger it. A check the host profile is not allowed to make is reported and changes nothing.

Where the denies live:

- **On the role**, always and only `sts:AssumeRole*` (plus `sts:GetFederationToken`), from [iam/cactus-agent-role.yaml](../iam/cactus-agent-role.yaml), as a managed policy that the `iam:PutRolePolicy` used for revocation cannot replace. Nothing else is fixed on the role, so a session that legitimately needs `iam:PassRole` can have it.
- **In the session inline policy** (per session): the config's `escalation_guard: off|low|medium|high` is the default, `cactus start --escalation-guard` (the slider under *Advanced* in the UI) overrides it for one session, and the automatic `medium` above raises it. Each level is **one compact statement** from [src/escalation.py](../src/escalation.py). AssumeRole caps the inline policy at 2048 characters and that policy must also carry the user's statements and every `cactus-perm` grant, so each level has a fixed budget the tests enforce: **low ≤ 256, medium ≤ 576, high ≤ 1024** characters (compact JSON). Actions are collapsed with IAM wildcards where every match is meant to be denied (`iam:*AccessKey` = Create/Update/DeleteAccessKey, `iam:Put*` = every Put*Policy/PermissionsBoundary, `cloudformation:*Stack`); a wildcard that also catches a read (`iam:*LoginProfile`, `iam:*Provider*`) is accepted when that read is of no use to a build session. `sts:GetFederationToken` is not denied inline because it cannot be called with role credentials at all.

By default (`off`) the inline policy carries only the always-on `sts:AssumeRole*` deny (`Sid: CactusDenyAssumeRole`, 92 characters): `PowerUserAccess` (the default ceiling) does not exclude STS, so without it the agent could hop to any role that trusts the account and leave the session policy behind. Every tool deny uses a reserved `CactusDeny*` Sid, which a user inline policy or grant may not reuse; the statement is merged after your own.

### Permission requests

With `ask_access` (on by default), the agent can widen its own inline session policy — but only through you. The design points:

- **Shared directories, no listener.** Requests are files in `sessions/<id>/requests/` (mounted read-write), answers are files in `sessions/<id>/responses/` (mounted read-only). The host writes only into a directory the container cannot write to, so the agent can never plant a symlink the host would write through. Nothing listens on a port.
- **Everything from the container is hostile input.** The host processes regular files only (`lstat`, `O_NOFOLLOW`, symlinks rejected), named `req-<digits>.json`, at most 64 KB, at most 20 per poll; `.tmp` files are skipped; a request id is answered once and any replay is deleted unread. The JSON is validated field by field (nesting depth, string lengths, up to 10 statements); what is unusual (`Deny`, `NotAction`/`NotResource`, a key such as `Principal`, which is dropped, an action or ARN off-pattern) is shown to you as a warning rather than refused, so the decision stays yours; requested `Sid`s are replaced by `Grant<id>`. A `Condition` is never dropped: dropping one would widen the grant. Reason and expected calls are stripped of control characters before they reach your terminal, so the agent cannot use escape sequences to hide or disguise what you are approving; the statements are printed as JSON with ASCII escaping.
- **You see everything, you decide.** The complete statements, the reason, the expected calls, the resulting inline policy size and the deterministic warnings are printed; the decision is `y` (session), `a` (also persisted for this workspace and profile), `e` (edit the statements first, then decide) or anything else (deny). No terminal means deny. There is no timeout and no auto-approval.
- **Editing is yours, and goes through the same gate.** `e` writes the statements to a private temporary file (mode 0600, deleted afterwards) and runs your editor on it (`$VISUAL`, `$EDITOR`, else `nano`/`vi`; never anything from the request or the container). What comes back is parsed and validated exactly like a request — the same caps, `Allow` only, the same `Action`/`Resource` patterns, Sids regenerated — so an edit cannot produce a statement a request could not, and it is still bounded by the role's ceiling and the tool's deny. The diff against the request is printed before you are asked again, and the edited request is re-checked for warnings. The agent never sees the editor: it gets the granted statements and the diff in its answer, marked `"edited": true`, after the fact.
- **What a grant can and cannot do.** A grant is an Allow statement in the *inline session policy*: it cannot exceed the role's own policy, cannot lift the role's denies, and the tool's `sts:AssumeRole*` deny is always appended after it. A request whose result would not fit AssumeRole's 2048-character inline limit goes back to the agent to be sent again, smaller or with `remove`. If AWS rejects the new document (`MalformedPolicyDocument`), the previous policy stays and nothing is persisted.
- **Persistent grants are host-only.** `workspaces/<hash>/policies/<profile>.json` is written by the tool at `a`, never mounted, validated like any inline file at the next start (a broken file stops the session), and shown in the start table as `N granted statement(s)`.
- **Audit.** `sessions/<id>/permission-requests.jsonl` records every request (raw content for rejected ones), its warnings, the answer and the resulting policy size; when you edited it, the entry keeps the agent's statements as sent and adds `edited_statements` (what was granted), their warnings and the diff; `meta.json` lists the granted Sids per profile; the activity report includes the requests and asks the analysis to compare each with the task and the CloudTrail events that followed.

What it does **not** do: it does not review requests with a model, it does not reject high-risk requests on its own (warnings only), and it does not force SDK-based tools to re-read credentials (they refresh on their own schedule; the CLI is immediate).

### Traceability

`RoleSessionName` is `claude-<session-id>` (the `claude-` prefix is kept so roles already deployed keep working). It deliberately carries **no user name**: a RoleSessionName is chosen by whoever calls AssumeRole, so a name in it proves nothing. Who a session belonged to is established from `sts:SourceIdentity` - which STS stamps and the session cannot change - or, where the trust policy does not grant `sts:SetSourceIdentity`, from the AssumeRole event CloudTrail recorded; see [docs/AUDIT.md](AUDIT.md#who-the-session-belonged-to). The trust policy must grant that action in a statement of its own: [AUDIT.md](AUDIT.md#the-trust-policy-trap-that-silently-disables-it) explains why one conditioned on `sts:RoleSessionName` denies it without saying so. By default it is also bound to the caller (`aws:userid` like `*:${sts:SourceIdentity}`), so a session cannot declare a colleague's name ([AUDIT.md](AUDIT.md#requiring-one-and-whether-it-can-be-forced-to-be-truthful)). `meta.json` records the role ARN assumed per profile and every AccessKeyId a session used, per profile; `cactus report` uses the keys to pull the session's CloudTrail events.

## Host-side handling

- `~/.cactus/` and everything under it is mode `0700`; credential files are written atomically (temp file + rename, mode `0600`) and deleted at stop.
- Credentials are **per session** (`sessions/<id>/aws/`), Claude state is **per workspace**; one session per workspace runs at a time.
- The Claude login is shared by **copying on the host**, never by mounting the shared file: the tool copies the newer of `claude-auth/.credentials.json` and the workspace's `claude-data/.credentials.json` over the older (regular files only, symlinks on either side are replaced and never followed, mode `0600`, timestamps preserved) before the container starts, once a second while the session runs, at stop, and in `stop`'s cleanup after a crash. A token refresh inside a container therefore reaches every other workspace within a second; two sessions refreshing in the same second is the same race two Claude Code processes on one machine already handle.
- With `auth: bedrock` nothing of the host's AWS configuration reaches the container either: the host assumes the cactus role in the Bedrock account with an invoke-only session policy (plus the `sts:AssumeRole*` deny) and writes the result to `sessions/<id>/agent-auth/bedrock.json`, mounted read-only at `/run/cactus/agent-auth` and deleted at stop. Claude Code reads it through `awsCredentialExport` in a read-only managed `managed-settings.json` (which user and project settings cannot override), so the credentials are not an AWS profile of the session and their variables do not reach the agent's shell. The session policy allows invoking Claude models only, plus the Marketplace subscription such a model needs on its first use in the account - `aws-marketplace:Subscribe` conditioned on `aws:CalledViaLast = bedrock.amazonaws.com`, so it cannot be called directly. The agent can read the file - it could call Claude on Bedrock itself, which is what Claude Code does anyway - and nothing else. These keys are recorded under `agent_auth` in `meta.json`, apart from the session's own.
- The tool never follows a symlink out of the workspace when it writes `.devcontainer/` (a `.devcontainer` symlink aborts the start) and never moves or deletes files in the workspace.
- Workspace directory names reach a host PowerShell command on WSL (to close the VS Code window); they are quoted as literals and stripped of control characters.

## How `.git` is handled

Git is the one place where the container can write a file that *your host* later
executes: a hook, or a config key like `core.sshCommand`, `core.pager`, an alias
or a `filter.*` command.

**Prevention where it is cheap**: the workspace root repo's `.git/hooks` and
`.git/config` are mounted read-only. This costs you `pre-commit install` and
`git config` inside the container, nothing else.

**Reporting everywhere else**: at start and at stop the tool snapshots every repo
in the workspace — nested repos and submodules included — and prints what the
session added or changed:

```
============================================================
GIT REVIEW: this session added or changed files that git runs on
YOUR HOST, outside the container:
============================================================
  hook      /home/me/project/tool/.git/hooks/post-checkout
  config    /home/me/project/tool/.git/config -> core.sshcommand
  new repo  /home/me/project/tool/.git
```

The list is also saved in `meta.json`. Nothing is moved or deleted: a legitimate
`git init` + `git remote add` looks the same as a malicious one, and only you can tell.

## Activity report sandbox

With `auth: bedrock` there is no Claude login to run the sandbox with, and the analyses run on Amazon Nova instead (Lite for the report, Micro for the review): one Converse call from the host on `auth.profile`, **without any tool configuration**, so the model can only answer. The evidence is nonce-wrapped the same way, the system prompt is the same file with its JSON schema appended, and the answer goes through the same validation before anything is shown.

The same sandbox also runs the **AI review of permission requests** (only with `analysis.auto`): its own system prompt and schema ([src/sandbox/review-prompt.md](../src/sandbox/review-prompt.md)), the request plus the user's own messages from the session's transcript as nonce-delimited evidence, a 3-minute limit, and a per-request work directory (`sessions/<id>/review-<request id>/`) deleted after the run. The request and the agent's messages are agent-written, so the same prompt-injection rules apply: the model is told to report planted instructions and never to follow them, its output is schema-validated and control characters are stripped before it is printed.

`cactus report` runs Claude CLI once, tool-less, in a disposable container: `docker run --rm --read-only`, tmpfs for `/tmp` and the home, `--cap-drop ALL`, `--security-opt no-new-privileges`, pids/memory/cpu limits, non-root user. The prompt file is mounted read-only; no host home, workspace, Docker socket or AWS files. Network is not restricted beyond that: the CLI needs the Anthropic API, and with tools disabled and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` it makes no other connection.

Authentication, one of two: with `analyzer-token`, the token goes in through the environment, never on a command line or in the evidence. Without it (the default), a **copy** of the shared Claude login is placed in `sessions/<id>/analysis-login/` (mode `0700`/`0600`), mounted read-write as the CLI's config directory — read-write because a refreshed token must be written somewhere, or the shared login would die — and the container runs as the host user, who owns the copy. After the run, a refreshed token is copied back to `claude-auth/.credentials.json` and the directory is deleted, whether the analysis succeeded or not. The sandbox therefore holds a full-account OAuth token for the duration of one run, exactly as it does with a `claude setup-token`; with tools disabled the model itself cannot read or write files, and the directory holds nothing but the token and what the CLI writes next to it.

**Prompt-injection defense**: the chat and the CloudTrail request parameters are written by the agent under review. The evidence JSON is wrapped in `<evidence-<random nonce>>` delimiters (any copy inside the data is stripped first and counted as a finding), the system prompt declares it untrusted data whose instructions must be reported rather than followed, the important findings (write and denied events, high-impact actions) are computed in code, and the model's JSON is validated against a schema and escaped before rendering.

## Threat model

### 1. AWS access

| Risk | Control |
|---|---|
| Credentials outlive the session | 1h STS credentials, rotated, files deleted on stop |
| Agent widens its own permissions | Session policy ∩ role policy, plus explicit denies on the role |
| Agent hops to another role | `sts:AssumeRole*` denied in every inline session policy and on the role |
| Agent assumes another role | `sts:AssumeRole*` denied on the role and in every session policy |
| Agent mints lasting credentials | Escalation guard `low` and above (session policy); `ReadOnlyAccess`, the default, does not grant it anyway |
| Agent escalates via `iam:PassRole` or IAM policy edits | Escalation guard `medium`/`high`, raised to `medium` automatically when the session policy and the role both allow those actions |
| Agent runs code as an existing role | Escalation guard `high` |
| Agent blinds detection | The organization's SCPs; the guard keeps only `cloudtrail:StopLogging`/`DeleteTrail` (level `low`+) |
| Agent reaches the host's SSO tokens | `~/.aws` never mounted |
| A profile ends up with no restriction | Fail-closed resolution: no policy, no credentials; the table (profile, account, role, policies) is confirmed before `AssumeRole` |
| Agent talks you into widening its policy | Only through `cactus-perm`, only Allow statements shown to you in full with warnings, only within the role's ceiling; the request text is agent-written and is treated as such (see above) |
| Actions cannot be attributed | `RoleSessionName` carries the session id; the user comes from `sts:SourceIdentity` (bound by the trust policy to the caller's own user name) or the AssumeRole event, neither of which the session can choose; `cactus report` lists every write event per AccessKeyId |
| **Credentials exfiltrated before expiry** | **Not prevented.** 1h TTL and CloudTrail are the answer |

### 2. Code modification

| Risk | Control |
|---|---|
| Session widens its own confinement | `.devcontainer/` read-only; regenerated on every start |
| Code planted in `.git` runs on your host | `.git/hooks` and `.git/config` read-only; everything else reported at stop (above) |
| `npm install` postinstall scripts | `NPM_CONFIG_IGNORE_SCRIPTS=true` |
| Malicious workspace attacks the host tool | The tool never follows a symlink out of the workspace and never moves files on the host |
| **Deferred execution** | **Not prevented.** Code written in the workspace runs when *you* run it — including `.claude/settings.json` hooks and `.vscode/tasks.json` if you open the project on the host. Review diffs |

### 3. Prompt injection and cross-session reach

| Risk | Control |
|---|---|
| Injected instructions persist into your other projects | `~/.claude` is per workspace: `CLAUDE.md`, hooks, `commands/`, `agents/` and MCP config cannot be planted for another session |
| Session hijacks another session's IDE | IDE lock file (port + auth token) stays in the per-workspace mount; containers are on different networks |
| Injected content reads another project's source | Only this workspace is mounted |
| Injected content steers the *report* | See [Activity report sandbox](#activity-report-sandbox) |
| Injected content asks for permissions on the agent's behalf | The request reaches you as data, never as an action; the managed `CLAUDE.md` (`ask_access`) tells the agent to ask only when the task strictly requires it, and the activity report compares requests with the task |
| **Injected content acts within this session** | **Not prevented.** That is what the role restrictions are for |

## Known gaps

Limits of the current implementation. The right-hand column is what *you* can do; the tool does none of it.

| Gap | What you can do |
|---|---|
| Container escape: a container is containment, not a security boundary | Use a VM for untrusted code |
| VS Code RPC: attaching the editor gives the container indirect host access through the editor ([by design](https://github.com/microsoft/vscode-remote-release/issues/6608#issuecomment-1112960548)) | Terminal-only workflow with `--no-ide` and the `devcontainer` CLI |
| Outbound internet from the session container is open | Nothing in the tool restricts egress |
| With `claude_cli`, the image build pulls the Claude Code CLI from npm unpinned (AWS CLI and Terraform are signature-checked) | Leave it off (default), or pin the version in a custom image; the VS Code extension is unpinned as well |
| A persistent grant (`a`) outlives the session that asked for it | Review `workspaces/<hash>/policies/` now and then; the start table shows the count |
| The shared login can be read or replaced by any session: whatever a container writes to its `.credentials.json` becomes the shared copy within a second, and a login made in one workspace is offered to every other | Nothing in the tool keeps logins apart per workspace. Sign in with an account you are willing to share across every project you run in a session |
| Session tags are not set on `AssumeRole` (they need `sts:TagSession`, and — like `sts:SetSourceIdentity` — a trust-policy statement that is *not* conditioned on `sts:RoleSessionName`, or the grant silently does not apply; see [AUDIT.md](AUDIT.md#the-trust-policy-trap-that-silently-disables-it)) | `SourceIdentity` is requested and the template grants it correctly; without it the report reads the identity from the AssumeRole event |
