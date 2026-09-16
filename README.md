# claude-session

Run **Claude Code (VS Code extension)** inside a devcontainer with AWS credentials that are:

- **Temporary**: role-chained STS credentials, 1 hour maximum
- **Restricted**: by an STS session policy (`ReadOnlyAccess` by default)
- **Rotated automatically**: while the session is open
- **Traceable**: via `RoleSessionName` in CloudTrail

Everything runs locally on your machine. No AWS infrastructure is deployed except the IAM role that Claude assumes.

## Quick Start

```bash
# 1. Install
pip install -e .

# 2. Deploy the IAM role (once per account)
aws sso login
aws cloudformation deploy \
  --template-file iam/claude-code-agent-role.yaml \
  --stack-name claude-code-agent \
  --capabilities CAPABILITY_NAMED_IAM

# 3. Start a session (auto-creates .devcontainer if missing)
claude-session start /path/to/your/project

# 4. In VS Code: "Reopen in Container" when prompted
#    First time: sign in to Claude Code (saved for future sessions)
```

See [docs/SETUP.md](docs/SETUP.md) for detailed setup instructions.

## Security Model

### What the container CAN access

- AWS session credentials with `ReadOnlyAccess` (or your custom session policy)
- Your project workspace files
- Your Claude Code **login token**, and nothing else from other sessions

### What the container CANNOT access

- Your `~/.aws` directory (SSO tokens, credentials)
- The tool configuration file
- Docker socket, SSH agent
- Other claude-session containers (each gets its own Docker network)
- Any other session's Claude state: history, IDE lock files, MCP config, hooks
- `.devcontainer/` (mounted read-only, so the session cannot widen its own confinement)
- `.git/hooks/` and `.git/config` of the workspace root repo (mounted read-only)

### Session isolation

Two sessions opened on two different projects must not be able to reach each
other. Three things keep them apart:

| Boundary | How |
|----------|-----|
| **Claude state** | `~/.claude` is a per-workspace bind mount (`~/.claude-session/workspaces/<hash>/claude-data`). IDE lock files, which contain a working auth token for the IDE websocket, stay inside it. |
| **Shared secret** | Only `.credentials.json` is shared, reached through a single symlink into `/run/claude-session/claude-auth`. That is what lets you log in once instead of every session. |
| **Network** | Each container runs on its own `claude-session-<hash>` Docker network, not the default bridge, so it has no route to another session's container. |

The first time you start a session after upgrading, anything other than
`.credentials.json` left in `~/.claude-session/claude-auth/` is moved to
`~/.claude-session/claude-auth-legacy/`. That directory used to be mounted as
`~/.claude`, so it accumulated IDE tokens, session keys and prompt history from
every workspace, all readable by every other session.

**The shared token is shared on purpose.** A session can read and overwrite
`.credentials.json`. That is the price of not logging in every time; if you do
not want it, delete the file and log in per workspace.

### Container Hardening

| Protection | Description |
|-----------|-------------|
| `--cap-drop=ALL` | Drops all Linux capabilities |
| Minimal caps whitelist | Only CHOWN, DAC_OVERRIDE, FOWNER, SETGID, SETUID, AUDIT_WRITE |
| `--security-opt=no-new-privileges` | Prevents privilege escalation via setuid binaries |
| `--network=claude-session-<hash>` | Own network namespace, unreachable from other containers |
| `init: true` | Proper PID 1 process for zombie reaping |
| Read-only AWS mount | Credentials cannot be modified from inside container |
| Read-only `.devcontainer` | The session cannot grant itself new mounts |
| `.git/hooks` and `.git/config` read-only | Prevents planting code the host later runs |
| NPM script blocking | `NPM_CONFIG_IGNORE_SCRIPTS=true` prevents npm install attacks |
| AWS metadata disabled | Blocks IMDS credential theft |

### Traceability

Every `AssumeRole` call sets `RoleSessionName` to `claude-<username>-<session-id>`, making all Claude actions identifiable in CloudTrail.

### Default Session Policy

The default session policy is `ReadOnlyAccess`. Claude can read but not modify
AWS resources. To change it, edit `Session.DEFAULT_POLICY_ARN`; it is not yet a
config key.

On top of whatever policy you pick, the IAM role itself denies anything that
would outlive the session: `sts:AssumeRole`, creating users or access keys,
attaching policies, `iam:PassRole`, and disabling CloudTrail/GuardDuty. Drop the
`DenyPassRole` statement from `iam/claude-code-agent-role.yaml` if the agent has
to deploy Lambdas or ECS tasks.

## Threat Model

The question this tool answers: *Claude runs with an AWS role and a shell. What
can go wrong, and what stops it?*

### Attacker model

Assume the model is steered by content it reads: a file in the repo, a web page,
an issue description, even an EC2 tag or S3 object name returned by the AWS CLI.
Prompt injection is not an edge case here; it is the normal way this goes wrong.
So every control below has to hold against *Claude itself* acting maliciously,
not just against a human.

### 1. AWS CLI access

| Risk | Control |
|------|---------|
| Credentials outlive the session | 1h STS credentials, rotated, files deleted on stop |
| Agent widens its own permissions | Session policy ∩ role policy, plus explicit IAM denies on the role |
| Agent mints lasting credentials | `DenyCredentialPersistence` on the role |
| Agent reaches the host's SSO tokens | `~/.aws` never mounted; `AWS_SHARED_CREDENTIALS_FILE=/dev/null` |
| IMDS credential theft | `AWS_EC2_METADATA_DISABLED=true` |
| Actions cannot be attributed | `RoleSessionName` carries user and session id into CloudTrail |
| **Credentials exfiltrated before expiry** | **Not prevented.** Anything reachable in the container can be sent out. 1h TTL and CloudTrail are the answer. |

### 2. Code modification

| Risk | Control |
|------|---------|
| Session widens its own confinement | `.devcontainer/` read-only inside the container; regenerated on every start |
| Code planted in `.git` runs on your host | `.git/hooks` and `.git/config` read-only; everything else reported at stop (see below) |
| `npm install` postinstall scripts | `NPM_CONFIG_IGNORE_SCRIPTS=true` |
| Malicious workspace attacks the host tool | `claude-session` never follows a symlink out of the workspace and never moves files on the host |
| **Deferred execution** | **Not prevented.** Code written in the workspace runs when *you* run it. Review diffs. |

### 3. Prompt injection and cross-session reach

| Risk | Control |
|------|---------|
| Injected instructions persist into your *other* projects | `~/.claude` is per-workspace: `CLAUDE.md`, `settings.json` hooks, `commands/`, `agents/` and MCP config cannot be written for another session to load |
| Session hijacks another session's IDE | IDE lock file (port + auth token) stays in the per-workspace mount, and the two containers are on different networks |
| Injected content reads another project's source | Only this workspace is mounted |
| **Injected content acts within this session** | **Not prevented.** Inside its own container and its own AWS role, Claude does what it is told. That is what the role restrictions are for. |

### Known gaps

| Risk | Description | Mitigation |
|------|-------------|------------|
| **Container escape** | Container is containment, not a strong security boundary | Use VMs for untrusted code |
| **VS Code RPC escape** | "Reopen in Container" gives the container indirect host access via the editor's RPC channel | Use the terminal workflow |
| **Forwarded host sockets** | Dev Containers forwards the host's gpg-agent and X11 socket into *every* devcontainer, this one included. A gpg-agent is a signing oracle. | Disable GPG agent forwarding in your **local** VS Code settings (Settings → search "gpg" under Dev › Containers). X11 has [no toggle upstream](https://github.com/microsoft/vscode-remote-release/issues/11098) |
| **Network exfiltration** | The container's own network still has outbound internet | Add iptables rules (below) |
| **AWS CLI install** | Downloaded over TLS at container start without signature verification | Bake it into a custom image if this matters to you |

### VS Code RPC Escape

When using "Reopen in Container" in VS Code/Cursor, the container has indirect host access via the editor's RPC channel. This is [by design](https://github.com/microsoft/vscode-remote-release/issues/6608#issuecomment-1112960548).

For maximum security, use the terminal-only workflow with `devcontainer CLI` instead of VS Code.

## How `.git` is handled

Git is the one place where the container can write a file that *your host* later
executes: a hook, or a config key like `core.sshCommand`, `core.pager`, an alias
or a `filter.*` command. It fires the next time you run git in that workspace,
outside the container.

Two mechanisms, deliberately split by cost:

**Prevention, where it is cheap.** The workspace root repo's `.git/hooks` and
`.git/config` are mounted read-only. This costs you `pre-commit install` and
`git config` inside the container, and nothing else.

**Reporting, everywhere else.** At session start and at session stop,
`claude-session` snapshots every repo in the workspace — nested repos and
submodules included — and prints what the session added or changed:

```
============================================================
GIT REVIEW: this session added or changed files that git runs on
YOUR HOST, outside the container:
============================================================
  hook      /home/me/project/tool/.git/hooks/post-checkout
  config    /home/me/project/tool/.git/config -> core.sshcommand
  new repo  /home/me/project/tool/.git
```

The full list is also written to the session's `meta.json`.

The audit never moves or deletes anything. An earlier version quarantined these
files automatically, which broke every legitimate `git init` + `git remote add`
the agent did, and — because it resolved `.git` symlinks on the host — could be
steered into moving files from outside the workspace. Reporting gives you the
same information before it matters, without either problem.

## Optional Security Improvements

These are additional hardening measures you can apply based on your threat model.

### 1. Outbound Network Filtering (iptables)

Each session already has its own Docker network, so it cannot reach other
containers. This goes further and restricts the **internet**.

**Problem**: Claude can exfiltrate credentials or data to external servers before you notice.

**Fix**: Add to `runArgs` in devcontainer.json:
```json
"runArgs": [
  // ...existing...
  "--cap-add=NET_ADMIN",
  "--cap-add=NET_RAW"
]
```

Then inside the container:
```bash
# Allow only Anthropic API, GitHub, and package registries
sudo iptables -A OUTPUT -o lo -j ACCEPT
sudo iptables -A OUTPUT -p udp --dport 53 -j ACCEPT
for host in api.anthropic.com github.com registry.npmjs.org pypi.org; do
  for ip in $(getent ahostsv4 "$host" | awk '{print $1}' | sort -u); do
    sudo iptables -A OUTPUT -d "$ip" -j ACCEPT
  done
done
sudo iptables -A OUTPUT -j DROP
```

**Trade-off**: Adds capabilities, rules lost on restart, DNS still allows some exfil.

### 2. Mount `~/.gitconfig` Read-Only

**Problem**: Git identity not available inside container.

**Fix**: Add to `mounts` array:
```json
"source=${localEnv:HOME}/.gitconfig,target=/home/vscode/.gitconfig,type=bind,readonly"
```

**Note**: This exposes your git email/name to the container, which is usually acceptable.

### 3. Do Not Share the Claude Login At All

**Problem**: `.credentials.json` is shared between sessions, so any session can
read or replace your Claude login token.

**Fix**: Delete `~/.claude-session/claude-auth/.credentials.json`. Each workspace
then keeps its own token in its per-workspace `~/.claude`.

**Trade-off**: You sign in to Claude Code once per workspace.

### 4. Turn Off Host Socket Forwarding

**Problem**: The Dev Containers extension forwards your host's gpg-agent (and
X11) into the container. A reachable gpg-agent will sign on request.

**Fix**: In your **local** VS Code settings (not the container's), disable GPG
agent forwarding under Dev › Containers. There is no equivalent switch for X11;
if that matters, drive the container with the `devcontainer` CLI instead of the
extension.

## Usage

### Start a Session

```bash
# Basic usage (auto-creates .devcontainer if missing)
claude-session start /path/to/workspace

# With specific profile
claude-session start /path/to/workspace --profile my-sso-profile

# With task description (for audit purposes)
claude-session start /path/to/workspace --task "Implement feature X"
```

### Setup Only

```bash
# Set up directories only
claude-session setup

# Set up directories and workspace
claude-session setup /path/to/workspace
```

### Configuration File

Create `~/.claude-session/claude-session.yaml`:

```yaml
source_profile: default
role_name: ClaudeCodeSession
region: us-east-1
```

## Compatibility

### What Works

The `credential_process` method is supported by:
- AWS CLI v2
- All current official AWS SDKs (Python boto3, JavaScript v3, Go v2, Java v2, .NET, Rust)
- Terraform, AWS CDK
- MCP servers using the official SDKs (when run inside the container)

### What Doesn't Work

- Tools that read `~/.aws/credentials` directly (intentional)
- MCP servers running on the host (they would use your credentials)

## Requirements

- Python 3.10+
- Docker (with systemd on WSL)
- VS Code with Dev Containers extension
- AWS CLI v2 (for `aws sso login`)
- AWS SSO account

## WSL Users

Enable systemd in `/etc/wsl.conf`:
```ini
[boot]
systemd=true
```

Then restart WSL: `wsl --shutdown`

See [docs/SETUP.md](docs/SETUP.md#wsl-setup) for full WSL instructions.

## License

MIT
