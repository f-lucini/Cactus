# claude-session

Run **Claude Code (VS Code extension)** inside a devcontainer with AWS credentials that are:

- **Temporary**: role-chained STS credentials, 1 hour maximum
- **Restricted**: by a session policy per profile (`ReadOnlyAccess` by default, mapped per account in the config)
- **Rotated automatically**: while the session is open
- **Traceable**: `RoleSessionName = claude-<user>-<session-id>` in CloudTrail, plus an offline activity report

Everything runs locally. The only thing deployed in AWS is the IAM role that Claude assumes, one per account.

## Quick start

```bash
pip install --user -e .

# Once per account: the role Claude assumes
aws sso login
aws cloudformation deploy \
  --template-file iam/claude-code-agent-role.yaml \
  --stack-name claude-code-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides PermissionSetName=<your admin permission set>

# Every session
claude-session ~/my-project        # shows the policy table, writes .devcontainer/devcontainer.json, opens VS Code
# ... work ...
# Ctrl+C, or from another terminal:
claude-session stop ~/my-project

# Later (CloudTrail needs ~15 minutes): what did the session actually do?
claude-session report <session-id>
```

The first time, sign in to Claude Code inside the container. The login is saved and shared by every later session on any workspace.

See [docs/SETUP.md](docs/SETUP.md) for the step-by-step guide, including WSL.

## Commands

| Command | What it does |
|---|---|
| `claude-session start <ws>` (or just `claude-session <ws>`) | Resolve the profiles and their policies, ask for confirmation, assume the role in each account, write the credentials, generate `devcontainer.json`, open VS Code, rotate until stopped |
| `claude-session stop <ws>` | Stop the session running on that workspace from another terminal; also cleans up after a crashed one |
| `claude-session report [<session-id>]` | Offline activity analysis of a finished session (see [Activity report](#activity-report)); without an id, lists recent sessions |
| `claude-session setup` | Create `~/.claude-session` without starting anything |

`start` options: `--profile/-p` (name or glob, repeatable), `--policy` (name or ARN, repeatable) and `--policy-file` (inline JSON) to force one policy on every profile, `--role/-r`, `--region`, `--config/-c`, `--task/-t` (recorded in the session metadata and used by the report), `--yes/-y` (skip the confirmation), `--no-ide` (do not open VS Code; use it with the `devcontainer` CLI or open the folder yourself).

`report` options: `--no-analysis` (collect the evidence and the deterministic findings only, no Docker, no Claude), `--build` (rebuild the analyzer image), `--config/-c`.

## How it works

```
host                                                    container
────────────────────────────────────────────────        ──────────────────────────────────────────────
aws sso login  (your admin permission set, manual)
claude-session start ~/proj
  ├─ profiles: [dev-payments, prod-*]  ──▶ host profiles, globs expanded from ~/.aws/config
  ├─ per profile: sts:GetCallerIdentity, policy from policies.rules / default (fail-closed)
  ├─ prints  profile → account → managed policies → inline file,  asks Y/N
  ├─ per profile: sts:AssumeRole ClaudeCodeSession in that account
  │     + managed session policies (ReadOnlyAccess by default)
  │     + inline session policy: your JSON + deny sts:AssumeRole*, GetFederationToken
  ├─ ~/.claude-session/sessions/<id>/aws/         ──▶ /run/claude-session/aws  (read-only)
  │       dev-payments.json, prod-a.json                  AWS_CONFIG_FILE=/run/claude-session/aws/config
  │       config    [default] = first profile, [profile prod-a] ...   credential_process=cat ...
  ├─ ~/.claude-session/workspaces/<hash>/claude-data ──▶ ~/.claude   (per workspace)
  ├─ ~/.claude-session/claude-auth/.credentials.json ──▶ ~/.claude/.credentials.json  (symlink, shared login)
  └─ one loop renews every profile 20 min before expiry; Ctrl+C / stop deletes the files and removes the container

claude-session report <id>                     (host only, later)
  ├─ chat from workspaces/<hash>/claude-data (transcript, session window)
  ├─ cloudtrail:LookupEvents per AccessKeyId, readOnly=false, each region + us-east-1  (host profiles)
  ├─ deterministic findings + observed-actions policy ──▶ sessions/<id>/evidence.json, observed-policy.json
  └─ Claude CLI in a locked-down container, no tools ──▶ sessions/<id>/report.md
```

Host layout under `~/.claude-session/`:

| Path | Purpose | Mounted |
|---|---|---|
| `claude-session.yaml` | Tool config | never |
| `sessions/<id>/meta.json` | Audit record: times, profiles, accounts, regions, resolved policies, every AccessKeyId issued (per profile), git findings | never |
| `sessions/<id>/aws/` | That session's credentials, one file per profile; deleted at stop | yes, read-only |
| `sessions/<id>/evidence.json`, `observed-policy.json`, `report.md` | Written by `claude-session report` | never (the prompt file is mounted read-only into the *analysis* container while it runs, then deleted) |
| `analyzer-token` | `claude setup-token` output or API key for the analysis sandbox, mode 0600 | never (passed to the analysis container as an environment variable) |
| `claude-auth/.credentials.json` | Claude Code login token, shared by every session | yes, read-write |
| `workspaces/<hash>/claude-data/` | That workspace's `~/.claude` (history, IDE lock files, MCP config, hooks), kept between sessions | yes, read-write |
| `workspaces/<hash>/active.json` | pid of the running session (used by `stop` and to refuse a second start) | never |

Credentials are **per session** and Claude state is **per workspace**: two sessions on the same project, one after the other, can run with different policies while the project keeps its Claude history; one session per workspace runs at a time. All of it is mode `0700`; credentials are written atomically (temp file + rename, mode `0600`).

## Security model

### What the container can access

- AWS credentials for the **session profiles** only (one, or several accounts of the same organization), each restricted by its resolved session policy (`ReadOnlyAccess` unless mapped otherwise), valid for at most one hour. A profile without a resolvable policy stops the session before any credential is issued (fail-closed)
- The workspace directory
- Your Claude Code **login token** — and nothing else from other sessions

### What it cannot access

- Host `~/.aws` (SSO tokens, profiles), the tool config, session metadata
- Docker socket, SSH agent
- Other sessions: separate Docker network, separate `~/.claude`, separate credentials
- Its own confinement: `.devcontainer/`, `.git/config` and `.git/hooks` of the workspace root repo are mounted read-only

### Container hardening

| Protection | Why |
|---|---|
| `--cap-drop=ALL` plus CHOWN, DAC_OVERRIDE, FOWNER, SETGID, SETUID, AUDIT_WRITE | Minimal capability set the base image needs |
| `--security-opt=no-new-privileges` | No setuid escalation; `sudo` does not work inside the container |
| `--network=claude-session-<hash>` | Own network, no route to other sessions' containers |
| `init: true` | Proper PID 1 |
| `AWS_SHARED_CREDENTIALS_FILE=/dev/null`, `AWS_EC2_METADATA_DISABLED=true` | No static credentials, no IMDS fallback |
| `NPM_CONFIG_IGNORE_SCRIPTS=true` | `npm install` cannot run lifecycle scripts |

### Permissions: three layers

1. **Session policies**, set by the tool on every `AssumeRole` and decided on the host: up to 10 managed policies plus one inline document per profile (see [Session policies](#session-policies)). Default `ReadOnlyAccess`.
2. **Role policy**, the ceiling: `RolePolicyArn` in the CloudFormation template (default `PowerUserAccess`, so custom session policies can widen without redeploying the role). The role in each account stays the ceiling whatever the mapping in the config says: a session policy can only narrow it.
3. **Role denies** that no session policy can lift: `sts:AssumeRole*`, creating users/keys/roles, attaching policies, `iam:PassRole`, tampering with CloudTrail/Config/GuardDuty. Drop `DenyPassRole` from the template if the agent must deploy Lambdas or ECS tasks.

Effective permissions are the intersection of 1 and 2 minus 3 (and minus the inline deny below).

### Inline deny on role assumption

Every profile's inline session policy always ends with a statement (`Sid: ClaudeSessionDenyAssumeRole`) that denies `sts:AssumeRole`, `sts:AssumeRoleWithSAML`, `sts:AssumeRoleWithWebIdentity` and `sts:GetFederationToken`. The role template already denies them, but a role deployed by other means may not, and `PowerUserAccess` (the default ceiling) does **not** exclude STS: without this deny the agent could hop to any role that trusts the account and leave the session policy behind. The statement is merged after your own inline statements; the Sid is reserved.

### Traceability

`RoleSessionName` is `claude-<user>-<session-id>`, where `<user>` comes from the caller ARN of the host profile, so every call shows up in CloudTrail attributed to both. `meta.json` lists every AccessKeyId a session used, per profile, and `claude-session report` uses them to pull the session's CloudTrail events.

`SourceIdentity` and session tags are not set. They require `sts:SetSourceIdentity` and `sts:TagSession` in both the SSO permission set and the role trust policy, which the first test environment did not grant, and the session name already carries the same information.

## Threat model

The question this tool answers: *Claude runs with an AWS role and a shell. What
can go wrong, and what stops it?* Assume the model is steered by content it
reads — a file in the repo, a web page, an EC2 tag returned by the CLI. Every
control has to hold against *Claude itself* acting maliciously.

### 1. AWS access

| Risk | Control |
|---|---|
| Credentials outlive the session | 1h STS credentials, rotated, files deleted on stop |
| Agent widens its own permissions | Session policy ∩ role policy, plus explicit denies on the role |
| Agent hops to another role | `sts:AssumeRole*` denied in every inline session policy and on the role |
| Agent mints lasting credentials | `DenyCredentialPersistence` on the role |
| Agent reaches the host's SSO tokens | `~/.aws` never mounted |
| A profile ends up with no restriction | Fail-closed resolution: no policy, no credentials; the table is confirmed before `AssumeRole` |
| Actions cannot be attributed | `RoleSessionName` carries user and session id; `claude-session report` lists every write event per AccessKeyId |
| **Credentials exfiltrated before expiry** | **Not prevented.** 1h TTL and CloudTrail are the answer |

### 2. Code modification

| Risk | Control |
|---|---|
| Session widens its own confinement | `.devcontainer/` read-only; regenerated on every start |
| Code planted in `.git` runs on your host | `.git/hooks` and `.git/config` read-only; everything else reported at stop (below) |
| `npm install` postinstall scripts | `NPM_CONFIG_IGNORE_SCRIPTS=true` |
| Malicious workspace attacks the host tool | The tool never follows a symlink out of the workspace and never moves files on the host |
| **Deferred execution** | **Not prevented.** Code written in the workspace runs when *you* run it — including `.claude/settings.json` hooks and `.vscode/tasks.json` if you open the project on the host. Review diffs |

### 3. Prompt injection and cross-session reach

| Risk | Control |
|---|---|
| Injected instructions persist into your other projects | `~/.claude` is per workspace: `CLAUDE.md`, hooks, `commands/`, `agents/` and MCP config cannot be planted for another session |
| Session hijacks another session's IDE | IDE lock file (port + auth token) stays in the per-workspace mount; containers are on different networks |
| Injected content reads another project's source | Only this workspace is mounted |
| Injected content steers the *report* (the chat and CloudTrail parameters are agent-written) | Evidence is wrapped in nonce delimiters and declared untrusted in the system prompt; findings that matter are computed in code; model output is schema-validated and escaped; the analyzer runs tool-less in a locked-down container |
| **Injected content acts within this session** | **Not prevented.** That is what the role restrictions are for |

### Known gaps

| Gap | Mitigation |
|---|---|
| Container escape: a container is containment, not a security boundary | Use a VM for untrusted code |
| VS Code RPC: "Reopen in Container" gives the container indirect host access through the editor ([by design](https://github.com/microsoft/vscode-remote-release/issues/6608#issuecomment-1112960548)) | Terminal-only workflow with `--no-ide` and the `devcontainer` CLI |
| Dev Containers forwards the host gpg-agent and X11 socket into every container | Disable GPG agent forwarding in your **local** VS Code settings (Dev › Containers); X11 has [no toggle](https://github.com/microsoft/vscode-remote-release/issues/11098) |
| Outbound internet is open | See below |
| AWS CLI is downloaded over TLS at container start, unsigned | Bake it into a custom image if this matters |
| The shared login token can be read or replaced by any session | Delete `claude-auth/.credentials.json` and sign in per workspace |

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

## Optional hardening

**Outbound filtering.** Add `--cap-add=NET_ADMIN` and `--cap-add=NET_RAW` to
`runArgs`, then inside the container allow only what you need:

```bash
sudo iptables -A OUTPUT -o lo -j ACCEPT
sudo iptables -A OUTPUT -p udp --dport 53 -j ACCEPT
for host in api.anthropic.com github.com registry.npmjs.org pypi.org sts.amazonaws.com; do
  for ip in $(getent ahostsv4 "$host" | awk '{print $1}' | sort -u); do
    sudo iptables -A OUTPUT -d "$ip" -j ACCEPT
  done
done
sudo iptables -A OUTPUT -j DROP
```

Note that `no-new-privileges` blocks `sudo`; run the rules from a `postStartCommand` as root or bake them into an image. Rules are lost when the container is removed.

**Git identity.** Mount `~/.gitconfig` read-only:
`source=${localEnv:HOME}/.gitconfig,target=/home/vscode/.gitconfig,type=bind,readonly`.

`devcontainer.json` is regenerated on every start, so put such changes into
`claude_session/devcontainer.py` rather than the file.

## Configuration

`~/.claude-session/claude-session.yaml` (or `--config`). Precedence: CLI flag > file > default.

```yaml
profiles: [default]          # host profiles: names or globs (source_profile: x is the single-profile alias)
role_name: ClaudeCodeSession # role to assume in every account
region: null                 # null = each profile's region
policies:                    # session policy per profile; first matching rule wins
  default:
    managed: [arn:aws:iam::aws:policy/ReadOnlyAccess]
  rules:
    - match: "prod-*"
      managed: [job-function/ViewOnlyAccess]
    - match: ["dev-*", "sandbox"]
      managed: [ReadOnlyAccess, AWSLambda_FullAccess]
      inline: ~/.claude-session/policies/dev-extra.json
analysis:                    # claude-session report
  image: claude-session-analyzer
  token_file: ~/.claude-session/analyzer-token
# debug_renewal_seconds: 3590   # renew when fewer than N seconds remain (testing rotation)
```

Unknown keys are ignored with a warning. Invalid values, missing inline files and unmatched globs fail before any AWS call. See [examples/claude-session.yaml](examples/claude-session.yaml) and [examples/policies/dev-extra.json](examples/policies/dev-extra.json).

### Multi-account

Every entry in `profiles` (or every `--profile`) is a host profile from `~/.aws/config`; globs such as `dev-*` are expanded there. Each profile becomes a container profile **with the same name**, backed by its own `AssumeRole` on `role_name` in that profile's account, so the role must be deployed in every account you list. The first profile is also `[default]` inside the container. One rotation loop renews all of them.

Before anything is assumed, the tool prints the table it has resolved and waits for `y`:

```
Profile       Account       Managed policies                  Inline
--------------------------------------------------------------------------------------
dev-payments  111111111111  ReadOnlyAccess, AWSLambda_FullAccess  /home/me/.claude-session/policies/dev-extra.json
prod-a        222222222222  job-function/ViewOnlyAccess       (deny sts:AssumeRole* only)
```

`--yes` skips the prompt (scripts, the end-to-end test).

### Session policies

- `managed`: policy **names or ARNs**, 10 at most. A name is looked up with `iam:GetPolicy` on the host profile, first as an AWS managed policy (`arn:aws:iam::aws:policy/<name>`, paths such as `job-function/ViewOnlyAccess` included), then as a customer managed policy in that profile's account. An ARN needs no lookup; the built-in default is stored as an ARN, so a plain session makes no IAM call.
- `inline`: a JSON file with a standard policy document. It is parsed and sanity-checked locally; the tool's deny (above) is appended; the result must fit AssumeRole's 2048-character inline limit and a warning is printed above 80%. After `AssumeRole`, the `PackedPolicySize` AWS reports (managed + inline, compressed) is checked too and a warning is printed above 80%.
- Resolution: `--policy`/`--policy-file` for every profile, else the first rule whose `match` glob fits the profile name, else `policies.default`. Setting `default: null` makes an unmatched profile an error. A rule or default with no `Allow` anywhere (managed or inline) is also an error: nothing would be permitted.

Managed and inline session policies are evaluated together like the policies of one principal: an action is allowed if any of them allows it and none denies it, and only within the role's own policy.

## Activity report

`claude-session report <session-id>` answers "what did that session actually do?" after the fact, on the host, with the host profiles:

1. **Chat**: the user's requests and the agent's messages and tool calls, from the workspace's Claude transcript (`workspaces/<hash>/claude-data/projects/*/*.jsonl`, plus `history.jsonl` as a fallback), restricted to the session window. The format is internal to Claude Code, so it is parsed tolerantly: unknown lines are skipped, long texts are truncated.
2. **CloudTrail**: `LookupEvents` filtered by each AccessKeyId in `meta.json`, in each profile's region **plus `us-east-1`** (IAM/STS log there), keeping **write events** (`readOnly=false`, denied attempts included). Management events only, 90-day history, 2 requests/second; delivery takes up to 15 minutes, so run the report later — the lookup window extends 30 minutes past the end of the session.
3. **Deterministic findings**, computed in code and always in the report whatever the model says: write and AccessDenied counts, high-impact actions (destructive, IAM/STS/KMS, network exposure, audit tampering, code execution), permission requests (empty until that feature exists), evidence delimiter copies found in the data, and an **observed-actions policy** (`observed-policy.json`: every action that succeeded, as an Allow document, for turning a session into a narrower policy).
4. **Analysis**: Claude CLI runs once, tool-less, in a disposable container (below) and returns JSON that is validated against `claude_session/sandbox/report-schema.json` and rendered with escaping into `report.md`: the user's requests, what CloudTrail shows, discrepancies with severities, high-impact or non-best-practice actions, suspected prompt injection, and a summary. If the output is not valid, the report says "analysis failed" and keeps the deterministic part. `--no-analysis` skips this step entirely.

**Setup**: put a token in `~/.claude-session/analyzer-token` (mode 0600): the output of `claude setup-token` (a `sk-ant-oat...` token, used as `CLAUDE_CODE_OAUTH_TOKEN`) or an API key (`ANTHROPIC_API_KEY`). The image is built on first use from [claude_session/sandbox/Dockerfile](claude_session/sandbox/Dockerfile), which pins the Claude Code version; `--build` rebuilds it. An invalid token makes the CLI retry for several minutes before it gives up.

**Sandbox**: `docker run --rm --read-only`, tmpfs for `/tmp` and the home, `--cap-drop ALL`, `--security-opt no-new-privileges`, pids/memory/cpu limits, non-root user, no network restriction beyond that (the CLI needs the Anthropic API; with tools disabled and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` it makes no other connection). The only mount is the prompt file, read-only; no host home, workspace, Docker socket or AWS files. The token goes in through the environment, never on a command line or in the evidence. Claude CLI flags, verified against 2.1.71: `-p --output-format json --json-schema <schema> --tools "" --setting-sources "" --strict-mcp-config --mcp-config '{"mcpServers":{}}' --system-prompt <file>`.

**Prompt-injection defense**: the chat and the CloudTrail request parameters are written by the agent under review. The evidence JSON is wrapped in `<evidence-<random nonce>>` delimiters (any copy inside the data is stripped first and counted as a finding), the system prompt declares it untrusted data whose instructions must be reported rather than followed, the important findings are computed in code, and the model's JSON is validated and escaped before rendering.

## Compatibility

`credential_process` is part of the standard credential chain, so this works with AWS CLI v2, every current official SDK (boto3, JS v3, Go v2, Java v2, .NET, Rust), Terraform, CDK, and MCP servers built on those SDKs — **as long as they run inside the container**. An MCP server started on the host uses your admin credentials.

Inside the container the first session profile is `default` and the others keep their host names (`AWS_PROFILE=prod-a`, `--profile prod-a`); an `AWS_PROFILE` in an MCP configuration must name one of them. Tools that read `~/.aws/credentials` directly do not work, by design.

## Testing

```bash
pytest                                   # unit tests, no Docker or AWS needed
CLAUDE_SESSION_E2E=1 pytest tests/e2e -m e2e -v -s   # end-to-end
```

The end-to-end test starts a real session on a temporary workspace with the host
profile `default`, brings the generated `devcontainer.json` up with the Dev
Containers CLI (`devcontainer` on PATH, or `npx @devcontainers/cli`), and checks
through `docker exec` that: the identity is `assumed-role/ClaudeCodeSession/claude-<user>-<id>`,
only the session profile is visible, the credential and `.devcontainer` mounts are
read-only, `sudo` fails, the container has the expected capabilities/network/labels,
a renewed key reaches the container and works, `sts assume-role` from inside is
denied, and `claude-session stop` removes credentials, container, network and
records the end time. The only AWS calls are `sts:GetCallerIdentity` and
`sts:AssumeRole` with `ReadOnlyAccess` (plus that one denied attempt); nothing is
created or modified. It takes about a minute. `claude-session report` is not
part of it (CloudTrail delay, analyzer token); its logic is unit-tested with
stubbed CloudTrail and a fake `docker`.

## Deviations from the original design

- **Role name** is `ClaudeCodeSession` (template default), not `ClaudeCodeAgent`.
- **Credentials are per session** (`sessions/<id>/aws/`) rather than in one fixed directory: with a fixed directory two concurrent sessions overwrote each other's files and the first `stop` deleted the second session's credentials, and a per-session directory is what a per-session policy needs. The Claude login is still shared.
- **Git protection uses read-only bind mounts** instead of `chattr +i`: it needs no root, works on every Docker host, and the container cannot undo it.
- **`SourceIdentity` / session tags** are not set (see Traceability).
- **VS Code** is opened with `code --folder-uri vscode-remote://dev-container+...`, which attaches straight to the container; the `--no-ide` flag skips it.
- **Sandbox files** live in `claude_session/sandbox/` (package data) rather than a top-level `analyzer/`, so an installed tool finds them without the repository checkout.
- **Policy names** are resolved with `iam:GetPolicy` (AWS managed first, then the profile's account); an ARN skips the lookup and the default `ReadOnlyAccess` is stored as an ARN so the plain case makes no IAM call.
- **Observed-actions policy** covers write events only, since only those are collected; read events are a future report level.

## Requirements

Python 3.10+, Docker, VS Code with the Dev Containers extension, AWS CLI v2 for `aws sso login`. On WSL: Docker Engine inside WSL with systemd enabled, projects on the WSL filesystem, `claude-session` run from the WSL shell.

## License

MIT
