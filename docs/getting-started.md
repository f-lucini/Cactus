# Getting started

From nothing to a working session in one AWS account, in about 5 minutes plus the first image build (usually under 10). The example uses Claude Code in VS Code. For Codex, Cursor or Kiro, see [Agents and editors](agents-and-editors.md).

**Topics**

- [Prerequisites](#prerequisites)
- [Step 1: Install Cactus](#step-1-install-cactus)
- [Step 2: Sign in to AWS](#step-2-sign-in-to-aws)
- [Step 3: Deploy the Cactus role](#step-3-deploy-the-cactus-role)
- [Step 4: Start a session](#step-4-start-a-session)
- [Step 5: Sign in to the agent](#step-5-sign-in-to-the-agent)
- [Step 6: Stop the session](#step-6-stop-the-session)
- [Next steps](#next-steps)

## Prerequisites

| Tool | Check |
|---|---|
| AWS CLI v2 | `aws --version` shows `aws-cli/2.x` |
| A container engine reached with the `docker` CLI: Docker Engine, colima, Podman or Docker Desktop ([Container engines](container-engines.md)) | `docker run --rm hello-world` |
| VS Code with the [Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers), or Cursor, or Kiro | `code --version` (or `cursor --version`, `kiro --version`), from the shell you will use |
| Python 3.10 or later | `python3 --version` (on Windows, `python --version`) |

You also need:

- An IAM Identity Center (SSO) profile for the account (`aws configure sso`). Its **permission set**, what Identity Center lets you do there, must be able to deploy a CloudFormation stack.
- `"window.restoreWindows": "none"` in your editor's user settings, so it does not reopen ended sessions ([why](platforms.md#keep-the-editor-from-reopening-a-finished-session)).

What your platform needs: [Platforms](platforms.md).

## Step 1: Install Cactus

```bash
git clone <this repository> cactus
cd cactus
pip install --user -e .        # on Debian/Ubuntu, add --break-system-packages if pip refuses
cactus --help
```

On Windows, use PowerShell and a virtual environment:

```powershell
git clone <this repository> cactus
cd cactus
python -m venv venv
venv\Scripts\activate
pip install -e ".[ui]"
cactus --help
```

For the Web UI, install `'.[ui]'` instead of `.` ([Web UI and VS Code](ui.md)).

## Step 2: Sign in to AWS

```bash
aws sso login                     # or: aws sso login --profile <name>
aws sts get-caller-identity       # note the account and the permission set
```

The `Arn` looks like `arn:aws:sts::<account>:assumed-role/AWSReservedSSO_<PermissionSet>_<suffix>/<you>`. The Cactus role will trust only this permission set.

## Step 3: Deploy the Cactus role

The role is all Cactus needs in AWS. The agent assumes it from your sign-in. Its policy is the **ceiling** of every session in that account: the most a session can ever do.

```bash
cactus setup -p <your profile>=poweruser
```

This deploys a CloudFormation stack in your profile's account. Cactus shows what it will deploy and asks first. Answer `y`, and the stack creates `CactusAgentRole`. Sessions still start read-only.

For a whole organization and other options, see [Setting up AWS](aws-setup.md#deploying-with-flags). An administrator can also deploy the role [from the AWS console](aws-setup.md#deploying-from-the-aws-console-or-by-hand), without Cactus.

## Step 4: Start a session

```bash
cactus start ~/my-project                       # a session on that workspace: the `default` profile, read-only
cactus ~/my-project                             # the same thing: `start` is implied
cactus ~/my-project -p default=poweruser        # PowerUserAccess this session, within the role's ceiling
cactus ~/my-project -p 'dev-*=poweruser'        # every profile whose name matches, in the one session
cactus ~/my-project -p dev=poweruser -p prod    # two accounts at once; prod keeps the configured policy
```

`-p` takes a profile name or a glob, and repeats. It narrows access within the ceiling, never widens it ([Session policies](session-policies.md)).

Cactus then:

1. Asks before creating `~/my-project`, if it does not exist.
2. Shows the session's profiles, accounts, role and policies, and asks you to confirm:

   ```
   Profile  Account       Role             Session policies (managed)  Inline
   ------------------------------------------------------------------------------------------
   default  111122223333  CactusAgentRole  ReadOnlyAccess              (deny sts:AssumeRole* only)
   ```

3. Assumes the role with that session policy and writes the credentials for the container.
4. Builds the tools image, the first time only (AWS CLI, Terraform, git: a few minutes).
5. Opens the editor on the container: VS Code, unless `--ide cursor`, `--ide kiro` or `ide:` in the configuration says otherwise.

Leave the terminal open: it renews the credentials, which last at most an hour, and shows the agent's requests. Half an hour before your SSO login ends, Cactus warns you. Run `aws sso login` again and renewal carries on.

## Step 5: Sign in to the agent

The first time, click the Claude icon in the sidebar. Sign in with your claude.ai plan or a Claude Console account. Cactus keeps the login on your machine and reuses it in every session. If Claude Code is already signed in on your machine, the session starts signed in. For Codex, API keys and Amazon Bedrock, see [Agent sign-in](sign-in.md).

Check the session from the container's terminal:

```bash
aws sts get-caller-identity          # assumed-role/CactusAgentRole/claude-<session id>
aws s3 ls                            # works: reads are allowed
aws s3 mb s3://cactus-test-$RANDOM   # AccessDenied: the session is read-only
```

Now ask the agent to do something in AWS. If it needs more access, a request appears in the terminal: see [Permission requests](permission-requests.md).

## Step 6: Stop the session

Press `Ctrl+C` in the terminal that runs Cactus, or run this from any other terminal:

```bash
cactus stop ~/my-project
```

Cactus deletes the credentials and removes the container. It keeps the session record. Wait a few minutes for CloudTrail to catch up, then:

```bash
cactus report                  # lists recent sessions
cactus report <session id>     # the activity report
```

See [Reports and monitoring](reports.md).

## Next steps

- [Using the terminal](cli.md): every option.
- [Session policies](session-policies.md) and [permission requests](permission-requests.md).
- [Network access](egress.md) and [Git security](git.md).
- [Agents and editors](agents-and-editors.md) and [Platforms](platforms.md).
- [Architecture and design](design/overview.md) and [Troubleshooting](troubleshooting.md).
