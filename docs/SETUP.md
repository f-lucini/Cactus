# Setup Guide

This guide walks you through setting up claude-session from scratch.

## Prerequisites

### 1. AWS CLI v2

Install the AWS CLI v2 following the [official guide](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).

Verify installation:
```bash
aws --version
# aws-cli/2.x.x ...
```

### 2. Docker

**Linux:**
```bash
sudo apt-get update
sudo apt-get install docker.io
sudo usermod -aG docker $USER
# Log out and back in for group changes to take effect
```

**macOS:**
Install [Docker Desktop](https://www.docker.com/products/docker-desktop/).

**WSL (Windows Subsystem for Linux):**
See the [WSL Section](#wsl-setup) below.

### 3. VS Code with Dev Containers Extension

1. Install [VS Code](https://code.visualstudio.com/)
2. Install the [Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers)

### 4. Python 3.10+

```bash
python3 --version
# Python 3.10.x or higher
```

## Installation

### 1. Clone and Install

```bash
git clone https://github.com/yourusername/claude-session.git
cd claude-session
pip install -e .
```

### 2. Deploy the IAM Role

The Claude Code agent needs an IAM role to assume in each AWS account.

**Using AWS CLI:**
```bash
# Login with your SSO profile
aws sso login --profile your-profile

# Deploy the role with default settings (PowerUserAccess)
aws cloudformation deploy \
  --template-file iam/claude-code-agent-role.yaml \
  --stack-name claude-code-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --profile your-profile
```

**Customizing the role:**

```bash
# With ReadOnlyAccess (more restrictive)
aws cloudformation deploy \
  --template-file iam/claude-code-agent-role.yaml \
  --stack-name claude-code-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    SessionPolicyArn=arn:aws:iam::aws:policy/ReadOnlyAccess \
  --profile your-profile

# With custom permission set name
aws cloudformation deploy \
  --template-file iam/claude-code-agent-role.yaml \
  --stack-name claude-code-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    PermissionSetName=PowerUserAccess \
  --profile your-profile
```

**Role options:**
- `RoleName`: Name of the role (default: `ClaudeCodeSession`)
- `PermissionSetName`: SSO permission set that can assume the role (default: `AdministratorAccess`)
- `SessionPolicyArn`: Maximum permissions for the role:
  - `arn:aws:iam::aws:policy/ReadOnlyAccess` - Read only
  - `arn:aws:iam::aws:policy/PowerUserAccess` - Default, no IAM changes
  - `arn:aws:iam::aws:policy/AdministratorAccess` - Full access

### 3. Configure AWS SSO Profile

Ensure you have an SSO profile configured. If not:

```bash
aws configure sso
```

This will guide you through:
- SSO start URL
- SSO region
- Account selection
- Permission set selection
- Profile name

### 4. Run Setup

```bash
# Set up directories
claude-session setup

# Or set up directories AND a workspace
claude-session setup /path/to/your/project
```

This creates:
- `~/.claude-session/active/aws/` - Credential files (mounted into container)
- `~/.claude-session/claude-auth/` - Your Claude login token, shared across sessions
- `~/.claude-session/workspaces/<hash>/claude-data/` - Per-workspace `~/.claude`
- `~/.claude-session/sessions/` - Session metadata
- `.devcontainer/devcontainer.json` in your project (if workspace specified)

All of these are created mode `0700`: they hold credentials.

## First Session

### 1. Login to AWS SSO

```bash
aws sso login
# or with specific profile:
aws sso login --profile your-profile
```

### 2. Start the Session

```bash
claude-session start /path/to/your/project
```

The tool will automatically:
1. Create `~/.claude-session/` directories if missing
2. Create `.devcontainer/devcontainer.json` in your project if missing
3. Assume the role with session policy restriction
4. Start credential rotation

### 3. Open VS Code in the Container

1. Open VS Code
2. Open your project folder
3. When prompted, click **"Reopen in Container"**
   - Or use Command Palette (`Ctrl+Shift+P`) → "Dev Containers: Reopen in Container"

**First time only:**
- The Claude Code extension installs automatically
- You need to sign in to Claude Code once (click the Claude icon in the sidebar)
- The login token is saved to `~/.claude-session/claude-auth/.credentials.json`
  and shared across sessions, so you do not sign in again

Everything else Claude Code writes - conversation history, IDE lock files, MCP
configuration, hooks - stays in the per-workspace directory and is invisible to
your other sessions. You may be asked to pick a theme once per workspace.

### 4. Verify AWS Access

In the container terminal:

```bash
# Should show your session credentials
aws sts get-caller-identity

# Output shows: assumed-role/ClaudeCodeSession/claude-<session-id>
```

### 5. Stop the Session

Press `Ctrl+C` in the terminal running `claude-session start`.

## WSL Setup

If you're running on Windows with WSL:

### Enable systemd (Required for Docker)

1. Edit `/etc/wsl.conf`:
   ```bash
   sudo nano /etc/wsl.conf
   ```

2. Add:
   ```ini
   [boot]
   systemd=true
   ```

3. Restart WSL from PowerShell:
   ```powershell
   wsl --shutdown
   ```

4. Start a new WSL terminal.

### Install Docker Engine in WSL

```bash
# Install Docker
sudo apt-get update
sudo apt-get install docker.io

# Add user to docker group
sudo usermod -aG docker $USER

# Start Docker
sudo systemctl start docker
sudo systemctl enable docker

# Log out and back in, then verify
docker run hello-world
```

### Project Location

**Keep your projects on the WSL filesystem** (`/home/username/...`), not on Windows (`/mnt/c/...`). This:
- Improves performance significantly
- Avoids file permission issues
- Ensures bind mounts work correctly

### Starting VS Code

From the WSL terminal:
```bash
cd /home/username/your-project
code .
```

### AWS SSO Login

Run `aws sso login` from WSL:
```bash
# In WSL
aws sso login
```

## Configuration

Create `~/.claude-session/claude-session.yaml` (optional):

```yaml
source_profile: default
role_name: ClaudeCodeSession
region: us-east-1
```

See [examples/claude-session.yaml](../examples/claude-session.yaml) for all options.

## Troubleshooting

### "Your AWS SSO session has expired"

Run `aws sso login` on the host, then credentials will renew automatically.

### "unable to get local issuer certificate" when building container

Your corporate network may intercept HTTPS. Options:
1. Add your corporate CA certificate to WSL:
   ```bash
   sudo cp your-corp-ca.crt /usr/local/share/ca-certificates/
   sudo update-ca-certificates
   ```
2. Try building the container without network features (AWS CLI won't auto-install, but you can install it manually)

### Docker not working in WSL

Make sure systemd is enabled (see WSL Setup above).

### Container doesn't have AWS credentials

1. Check the session is running (`claude-session start` terminal is active)
2. Verify files exist: `ls ~/.claude-session/active/aws/`
3. In the container, check: `cat $AWS_CONFIG_FILE`

## Security Notes

### .devcontainer Protection

`.devcontainer/` is bind-mounted read-only inside the container, and the file is
regenerated from `claude_session/devcontainer.py` on every `claude-session start`.
A session therefore cannot add mounts that would expose host files like `~/.aws`.

### Host socket forwarding

The Dev Containers extension forwards your host's gpg-agent and X11 socket into
every dev container. If you are using this tool to confine a session, disable GPG
agent forwarding in your **local** VS Code settings (Settings → search "gpg",
under Dev › Containers). X11 has no equivalent switch.

### Traceability

All AWS API calls are traceable in CloudTrail via `RoleSessionName` which contains the session ID (`claude-<id>`).

### Future Work: Enhanced Traceability

For better traceability with `SourceIdentity` and session tags, you would need to create a dedicated SSO permission set with these permissions:

```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": [
                "sts:SetSourceIdentity",
                "sts:TagSession"
            ],
            "Resource": "*"
        }
    ]
}
```

This is documented as future work since most SSO permission sets (even AdministratorAccess) don't include these by default.
