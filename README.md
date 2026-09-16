# claude-session

Run **Claude Code (VS Code extension)** inside a devcontainer with AWS credentials that are:

- **Temporary**: role-chained STS credentials, 1 hour maximum
- **Restricted**: by the `ReadOnlyAccess` session policy
- **Rotated automatically**: while the session is open
- **Traceable**: `RoleSessionName = claude-<user>-<session-id>` in CloudTrail

Everything runs locally. The only thing deployed in AWS is the IAM role that Claude assumes.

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
claude-session ~/my-project        # writes .devcontainer/devcontainer.json and opens VS Code
# ... work ...
# Ctrl+C, or from another terminal:
claude-session stop ~/my-project
```

The first time, sign in to Claude Code inside the container. The login is saved and shared by every later session on any workspace.

See [docs/SETUP.md](docs/SETUP.md) for the step-by-step guide, including WSL.

## Commands

| Command | What it does |
|---|---|
| `claude-session start <ws>` (or just `claude-session <ws>`) | Assume the role, write the credentials, generate `devcontainer.json`, open VS Code, rotate until stopped |
| `claude-session stop <ws>` | Stop the session running on that workspace from another terminal; also cleans up after a crashed one |
| `claude-session setup` | Create `~/.claude-session` without starting anything |

`start` options: `--profile/-p`, `--role/-r`, `--region`, `--config/-c`, `--task/-t` (recorded in the session metadata), `--no-ide` (do not open VS Code; use it with the `devcontainer` CLI or open the folder yourself).

## How it works

```
host                                                    container
────────────────────────────────────────────────        ──────────────────────────────────────────────
aws sso login  (your admin permission set, manual)
claude-session start ~/proj
  ├─ sts:GetCallerIdentity on the host profile
  ├─ sts:AssumeRole ClaudeCodeSession
  │     + session policy ReadOnlyAccess
  ├─ ~/.claude-session/sessions/<id>/aws/         ──▶ /run/claude-session/aws  (read-only)
  │       default.json   credential_process file          AWS_CONFIG_FILE=/run/claude-session/aws/config
  │       config         [default] credential_process=cat ...
  ├─ ~/.claude-session/workspaces/<hash>/claude-data ──▶ ~/.claude   (per workspace)
  ├─ ~/.claude-session/claude-auth/.credentials.json ──▶ ~/.claude/.credentials.json  (symlink, shared login)
  └─ renews 20 min before expiry; Ctrl+C / stop deletes the files and removes the container
```

Host layout under `~/.claude-session/`:

| Path | Purpose | Mounted |
|---|---|---|
| `claude-session.yaml` | Tool config | never |
| `sessions/<id>/meta.json` | Audit record: times, account, policy, every AccessKeyId issued, git findings | never |
| `sessions/<id>/aws/` | That session's credentials; deleted at stop | yes, read-only |
| `claude-auth/.credentials.json` | Claude Code login token, shared by every session | yes, read-write |
| `workspaces/<hash>/claude-data/` | That workspace's `~/.claude` (history, IDE lock files, MCP config, hooks), kept between sessions | yes, read-write |
| `workspaces/<hash>/active.json` | pid of the running session (used by `stop` and to refuse a second start) | never |

Credentials are **per session** and Claude state is **per workspace**: two sessions on the same project, one after the other, can run with different policies while the project keeps its Claude history; one session per workspace runs at a time. All of it is mode `0700`; credentials are written atomically (temp file + rename, mode `0600`).

## Security model

### What the container can access

- AWS credentials for **one** profile, restricted to `ReadOnlyAccess`, valid for at most one hour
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

1. **Session policy** `ReadOnlyAccess`, set by the tool on every `AssumeRole`. Fixed for now (`SESSION_POLICY_ARN` in `session.py`).
2. **Role policy**, the ceiling: `RolePolicyArn` in the CloudFormation template (default `PowerUserAccess`, so a future custom session policy can widen without redeploying the role).
3. **Role denies** that no session policy can lift: `sts:AssumeRole*`, creating users/keys/roles, attaching policies, `iam:PassRole`, tampering with CloudTrail/Config/GuardDuty. Drop `DenyPassRole` from the template if the agent must deploy Lambdas or ECS tasks.

Effective permissions are the intersection of 1 and 2 minus 3.

### Traceability

`RoleSessionName` is `claude-<user>-<session-id>`, where `<user>` comes from the caller ARN of the host profile, so every call shows up in CloudTrail attributed to both. `meta.json` lists every AccessKeyId a session used.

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
| Agent mints lasting credentials | `DenyCredentialPersistence` on the role |
| Agent reaches the host's SSO tokens | `~/.aws` never mounted |
| Actions cannot be attributed | `RoleSessionName` carries user and session id |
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
source_profile: default      # host profile to authenticate with
role_name: ClaudeCodeSession # role to assume in that account
region: null                 # null = the profile's region
# debug_renewal_seconds: 3590   # renew when fewer than N seconds remain (testing rotation)
```

Unknown keys are ignored with a warning. Invalid values fail before any AWS call. See [examples/claude-session.yaml](examples/claude-session.yaml).

## Compatibility

`credential_process` is part of the standard credential chain, so this works with AWS CLI v2, every current official SDK (boto3, JS v3, Go v2, Java v2, .NET, Rust), Terraform, CDK, and MCP servers built on those SDKs — **as long as they run inside the container**. An MCP server started on the host uses your admin credentials.

Inside the container the profile is named `default`; tools that need `AWS_PROFILE` can leave it unset. Tools that read `~/.aws/credentials` directly do not work, by design.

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
a renewed key reaches the container and works, and `claude-session stop` removes
credentials, container, network and records the end time. The only AWS calls are
`sts:GetCallerIdentity` and `sts:AssumeRole` with `ReadOnlyAccess`; nothing is
created or modified. It takes about a minute.

## Deviations from the original design

- **Role name** is `ClaudeCodeSession` (template default), not `ClaudeCodeAgent`.
- **Credentials are per session** (`sessions/<id>/aws/`) rather than in one fixed directory: with a fixed directory two concurrent sessions overwrote each other's files and the first `stop` deleted the second session's credentials, and a per-session directory is what a per-session policy needs. The Claude login is still shared.
- **Git protection uses read-only bind mounts** instead of `chattr +i`: it needs no root, works on every Docker host, and the container cannot undo it.
- **`SourceIdentity` / session tags** are not set (see Traceability).
- **VS Code** is opened with `code --folder-uri vscode-remote://dev-container+...`, which attaches straight to the container; the `--no-ide` flag skips it.

## Requirements

Python 3.10+, Docker, VS Code with the Dev Containers extension, AWS CLI v2 for `aws sso login`. On WSL: Docker Engine inside WSL with systemd enabled, projects on the WSL filesystem, `claude-session` run from the WSL shell.

## License

MIT
