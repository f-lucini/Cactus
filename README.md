# claude-session

Run **Claude Code (VS Code extension)** inside a devcontainer with AWS credentials that are:

- **Temporary**: role-chained STS credentials, 1 hour maximum
- **Restricted**: by an STS session policy (PowerUserAccess by default)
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

- AWS session credentials with PowerUserAccess (or your custom session policy)
- Your project workspace files
- Claude Code configuration (persisted for login across sessions)

### What the container CANNOT access

- Your `~/.aws` directory (SSO tokens, credentials)
- The tool configuration file
- Docker socket, SSH agent, host network
- The `.devcontainer/devcontainer.json` file (protected from modification)

### Traceability

Every `AssumeRole` call sets `RoleSessionName` to `claude-<session-id>`, making all Claude actions identifiable in CloudTrail.

### Why PowerUserAccess?

The default session policy is `PowerUserAccess` because:
- It allows Claude to create/modify most AWS resources
- It **denies all IAM operations**, preventing privilege escalation
- The role also denies `sts:AssumeRole`, preventing lateral movement

You can use `ReadOnlyAccess` for a more restrictive policy.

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
role_name: ClaudeCodeAgent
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
