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
# Login with your admin SSO profile
aws sso login --profile your-admin-profile

# Deploy the role
aws cloudformation deploy \
  --template-file iam/claude-code-agent-role.yaml \
  --stack-name claude-code-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --profile your-admin-profile
```

**Customizing the role:**

The default role:
- Is named `ClaudeCodeAgent`
- Trusts the `AdministratorAccess` permission set from IAM Identity Center
- Has `ReadOnlyAccess` as its baseline

To customize:
```bash
aws cloudformation deploy \
  --template-file iam/claude-code-agent-role.yaml \
  --stack-name claude-code-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    RoleName=MyCustomRoleName \
    PermissionSetName=PowerUserAccess \
  --profile your-admin-profile
```

### 3. Configure AWS SSO Profile

Ensure you have an SSO profile configured. If not:

```bash
aws configure sso
```

This will guide you through:
- SSO start URL
- SSO region
- Account selection
- Permission set selection (use your admin permission set)
- Profile name

The profile is saved to `~/.aws/config`.

### 4. Create the claude-session Configuration (Optional)

The tool works with defaults, but you can customize:

```bash
mkdir -p ~/.claude-session
cat > ~/.claude-session/claude-session.yaml << 'EOF'
source_profile: default
role_name: ClaudeCodeAgent
region: us-east-1
EOF
```

## Adding the Devcontainer to Your Project

Copy the devcontainer template to your project:

```bash
cp -r /path/to/claude-session/devcontainer/.devcontainer /path/to/your/project/
```

Or create `.devcontainer/devcontainer.json` manually:

```json
{
  "name": "Claude Code Session",
  "image": "mcr.microsoft.com/devcontainers/base:ubuntu",
  "features": {
    "ghcr.io/devcontainers/features/aws-cli:1": {},
    "ghcr.io/devcontainers/features/python:1": {
      "version": "3.11"
    }
  },
  "customizations": {
    "vscode": {
      "extensions": [
        "anthropics.claude-code"
      ]
    }
  },
  "mounts": [
    {
      "source": "${localEnv:HOME}/.claude-session/active/aws",
      "target": "/run/claude-session/aws",
      "type": "bind",
      "consistency": "cached"
    },
    {
      "source": "${localEnv:HOME}/.claude-session/claude-config",
      "target": "/home/vscode/.claude",
      "type": "bind",
      "consistency": "cached"
    }
  ],
  "containerEnv": {
    "AWS_CONFIG_FILE": "/run/claude-session/aws/config",
    "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
    "AWS_SDK_LOAD_CONFIG": "1",
    "AWS_EC2_METADATA_DISABLED": "true",
    "CLAUDE_CONFIG_DIR": "/home/vscode/.claude"
  }
}
```

**Add project-specific features** as needed (Node.js, Go, etc.).

## First Session

### 1. Login to AWS SSO

```bash
aws sso login
# or with specific profile:
aws sso login --profile your-admin-profile
```

### 2. Ensure the Claude Config Directory Exists

```bash
mkdir -p ~/.claude-session/claude-config
```

### 3. Start the Session

```bash
claude-session start /path/to/your/project
```

The tool will:
1. Get your identity from the source profile
2. Assume the `ClaudeCodeAgent` role with a ReadOnlyAccess session policy
3. Write credentials to `~/.claude-session/active/aws/`
4. Print instructions for opening VS Code

### 4. Open VS Code in the Container

1. Open VS Code
2. Open your project folder
3. When prompted, click **Reopen in Container**
   - Or use Command Palette (`Ctrl+Shift+P`): "Dev Containers: Reopen in Container"

### 5. Sign into Claude Code

The first time, you'll need to sign into Claude Code in the container:

1. Open the Claude Code panel in VS Code
2. Follow the login flow

Your login will persist across sessions because the Claude config directory is bind-mounted.

### 6. Verify AWS Access

In the container terminal:

```bash
# Should show your session credentials
aws sts get-caller-identity

# Output should show:
# "Arn": "arn:aws:sts::123456789012:assumed-role/ClaudeCodeAgent/claude-abc123..."
```

Try a read operation (should succeed):
```bash
aws s3 ls
```

Try a write operation (should fail):
```bash
aws s3 mb s3://test-bucket-random-name
# Access Denied
```

### 7. Stop the Session

Press `Ctrl+C` in the terminal running `claude-session start`.

## WSL Setup

If you're running on Windows with WSL (Windows Subsystem for Linux):

### Docker Engine in WSL

We recommend running Docker Engine inside WSL rather than Docker Desktop:

```bash
# In WSL Ubuntu
sudo apt-get update
sudo apt-get install docker.io
sudo usermod -aG docker $USER
sudo service docker start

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

This opens VS Code on Windows connected to WSL.

### Starting claude-session

Run `claude-session start` from the WSL terminal:
```bash
claude-session start /home/username/your-project
```

### AWS SSO Login

Run `aws sso login` from WSL (not from Windows PowerShell):
```bash
# In WSL
aws sso login
```

The SSO browser flow will open in your Windows browser and work correctly.

## Troubleshooting

### "Your AWS SSO session has expired"

Run `aws sso login` on the host (not in the container), then the session will automatically renew credentials.

### "No credentials in the container"

1. Check that the session is running (`claude-session start` is active)
2. Verify the mount exists: `ls /run/claude-session/aws/`
3. Verify AWS config: `cat /run/claude-session/aws/config`

### "Claude Code extension not starting"

1. Check the Extensions view in VS Code
2. Look for the Claude Code extension
3. Try reloading the window (`Ctrl+Shift+P` → "Reload Window")

### "AccessDenied on a read operation"

The session policy may not cover that specific read action. Check:
```bash
aws sts get-caller-identity
```
to confirm you're using the session credentials.

### Container doesn't have AWS_CONFIG_FILE set

Make sure you're in the devcontainer, not the host. The environment variables are only set inside the container.

### Credential rotation not working

Test with a short renewal interval:

```yaml
# ~/.claude-session/claude-session.yaml
debug_renewal_seconds: 60
```

Watch the session output for renewal messages.

## Testing Credential Rotation

To verify rotation works:

1. Set a short renewal interval in config:
   ```yaml
   debug_renewal_seconds: 60
   ```

2. Start a session

3. Watch the terminal for "Renewing credentials..." messages

4. Check `~/.claude-session/sessions/<session-id>/meta.json` for multiple `access_key_ids`

5. Verify AWS calls still work in the container after renewal

## Next Steps

- Read the [README](../README.md) for the full security model
- Check [examples/claude-session.yaml](../examples/claude-session.yaml) for all configuration options
- Review the IAM role CloudFormation template to understand the trust relationship
