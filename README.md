# claude-session

Run **Claude Code (VS Code extension)** inside a devcontainer with AWS credentials that are:

- **Temporary**: role-chained STS credentials, 1 hour maximum
- **Restricted**: by an STS session policy (ReadOnlyAccess by default)
- **Rotated automatically**: while the session is open

Everything runs locally on your machine. No AWS infrastructure is deployed except the IAM role that Claude assumes.

## Why

When using AI coding assistants with AWS access, you want:

1. **Least privilege**: The assistant should have only the permissions it needs
2. **Auditability**: All actions traceable in CloudTrail to a specific session
3. **Time-limited access**: Credentials expire when the session ends
4. **No credential leakage**: The assistant never sees your admin credentials

claude-session achieves this by:
- Running Claude Code in an isolated devcontainer
- Providing only session credentials with a restrictive session policy
- Rotating credentials automatically
- Tagging all API calls with a session identifier for CloudTrail

## Security Model

### What the container CAN access

- AWS session credentials with ReadOnlyAccess (or your custom session policy)
- Your project workspace files
- Claude Code configuration (persisted for login across sessions)

### What the container CANNOT access

- Your `~/.aws` directory (SSO tokens, admin credentials)
- The tool configuration file
- Other AWS profiles
- Docker socket
- SSH agent
- Host network

### Credential Delivery

Credentials are delivered via `credential_process`, a standard AWS credential chain method. The tool writes JSON credential files to `~/.claude-session/active/aws/`, which is bind-mounted read-only into the container. No HTTP server, no token exchange.

### Traceability

Every `AssumeRole` call sets:
- `RoleSessionName`: `claude-<session-id>`
- `SourceIdentity`: Your IAM Identity Center username
- Session tag: `claude-session=<session-id>`

This makes all Claude actions identifiable in CloudTrail.

### Limitations

- **Trust boundary**: The session policy restricts AWS actions, but Claude Code has full access to your project files within the container
- **Network**: The container has network access (for Anthropic API, package registries, etc.)
- **Session policy maximum**: The session policy is intersection with the IAM role; it cannot grant more than the role allows

## Quick Start

```bash
# 1. Install
pip install -e .

# 2. Deploy the IAM role (once per account)
aws cloudformation deploy \
  --template-file iam/claude-code-agent-role.yaml \
  --stack-name claude-code-agent \
  --capabilities CAPABILITY_NAMED_IAM

# 3. Login to AWS SSO
aws sso login

# 4. Copy the devcontainer template to your project
cp -r devcontainer/.devcontainer /path/to/your/project/

# 5. Start a session
claude-session start /path/to/your/project
```

See [docs/SETUP.md](docs/SETUP.md) for detailed setup instructions.

## Usage

### Start a Session

```bash
# Basic usage (uses default profile)
claude-session start /path/to/workspace

# With specific profile
claude-session start /path/to/workspace --profile my-sso-profile

# With custom role name
claude-session start /path/to/workspace --role MyClaudeRole

# With task description (for audit purposes)
claude-session start /path/to/workspace --task "Implement feature X"
```

### Configuration File

Create `~/.claude-session/claude-session.yaml`:

```yaml
source_profile: default
role_name: ClaudeCodeAgent
region: us-east-1
```

See [examples/claude-session.yaml](examples/claude-session.yaml) for all options.

### Stop a Session

Press `Ctrl+C` in the terminal running the session. This:
1. Deletes all credential files
2. Stops the devcontainer
3. Records the session end time

## Compatibility

### What Works

The `credential_process` method is supported by:
- AWS CLI v2
- All current official AWS SDKs (Python boto3, JavaScript v3, Go v2, Java v2, .NET, Rust)
- Terraform
- AWS CDK
- MCP servers using boto3 or the official SDKs (when run inside the container with `uvx`/`npx`)

### What Doesn't Work

- Tools that read `~/.aws/credentials` directly (this is intentional)
- MCP servers running on the host (they would use admin credentials)

### MCP Server Configuration

For AWS MCP servers to work, they must:
1. Run inside the container (`uvx`/`npx` in devcontainer.json features)
2. Use a session profile name in their `AWS_PROFILE` configuration

## Directory Structure

```
~/.claude-session/
├── claude-session.yaml       # Configuration (host only)
├── active/
│   └── aws/                  # Bind-mounted into container (read-only)
│       ├── config            # AWS config with credential_process
│       └── <profile>.json    # Credential files
├── sessions/
│   └── <session-id>/
│       └── meta.json         # Session metadata
└── claude-config/            # Claude Code config (persistent)
```

## Requirements

- Python 3.10+
- Docker
- VS Code with Dev Containers extension
- AWS CLI v2 (for `aws sso login`)
- An IAM Identity Center (SSO) account with admin access

## License

MIT
