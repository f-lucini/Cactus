# Getting started

This guide takes you from nothing to a working session in one AWS account: you install Cactus, deploy the IAM role the agent assumes, start a session, and stop it. It takes about 20 minutes, most of it the first image build.

**Topics**

- [Prerequisites](#prerequisites)
- [Step 1: Install Cactus](#step-1-install-cactus)
- [Step 2: Sign in to AWS](#step-2-sign-in-to-aws)
- [Step 3: Deploy the Cactus role](#step-3-deploy-the-cactus-role)
- [Step 4: Start a session](#step-4-start-a-session)
- [Step 5: Sign in to Claude Code](#step-5-sign-in-to-claude-code)
- [Step 6: Stop the session](#step-6-stop-the-session)
- [Platform notes](#platform-notes)
- [Next steps](#next-steps)

## Prerequisites

| Tool | Check |
|---|---|
| AWS CLI v2 | `aws --version` shows `aws-cli/2.x` |
| Docker Engine (Linux, WSL) or Docker Desktop (macOS) | `docker run --rm hello-world` |
| VS Code with the [Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers) | `code --version`, from the shell you will use |
| Python 3.10 or later | `python3 --version` |

You also need an IAM Identity Center (SSO) profile in `~/.aws/config` for the account the agent will work in, with a permission set that can deploy a CloudFormation stack there (an administrator, for this guide). `aws configure sso` creates one.

## Step 1: Install Cactus

```bash
git clone <this repository> cactus
cd cactus
pip install --user -e .        # on Debian/Ubuntu, add --break-system-packages if pip refuses
cactus --help
```

To also get the Web UI, install with `pip install --user -e '.[ui]'` and see [Web UI and VS Code](ui.md).

## Step 2: Sign in to AWS

```bash
aws sso login                     # or: aws sso login --profile <name>
aws sts get-caller-identity       # note the account and the permission set
```

The `Arn` looks like `arn:aws:sts::<account>:assumed-role/AWSReservedSSO_<PermissionSet>_<suffix>/<you>`. You need `<PermissionSet>` in the next step: only that permission set will be allowed to assume the Cactus role.

## Step 3: Deploy the Cactus role

The role is the only thing Cactus needs in AWS. Its managed policy is the **ceiling** of every session: a session policy can narrow it, never widen it.

1. Copy [examples/setup/developer.yaml](../examples/setup/developer.yaml) and set `profile` (your SSO profile), `region`, and `permission_set` (the name you noted in step 2).
2. Preview, then deploy:

   ```bash
   cactus setup developer.yaml --profile <your profile> --dry-run
   cactus setup developer.yaml --profile <your profile>
   ```

This deploys a role named `CactusAgentRole` with `PowerUserAccess` as its ceiling. Sessions still start read-only; you choose more per session.

> **Note** For several accounts or a whole organization — one role per OU, deployed as StackSets — see [Setting up AWS](aws-setup.md).

## Step 4: Start a session

```bash
cactus ~/my-project
```

Cactus then:

1. Asks before creating `~/my-project` if it does not exist.
2. Shows the session's profiles, accounts, role and policies, and asks you to confirm:

   ```
   Profile  Account       Role             Session policies (managed)  Inline
   ------------------------------------------------------------------------------------------
   default  111122223333  CactusAgentRole  ReadOnlyAccess              (deny sts:AssumeRole* only)
   ```

3. Assumes the role with that session policy and writes the credentials for the container.
4. The first time only, builds the tools image (AWS CLI, Terraform, git; a few minutes).
5. Opens VS Code attached to the container.

Leave the terminal open: it renews the credentials, and it is where you answer the agent's permission requests.

To give the session more than read-only access, name a policy for the profile:

```bash
cactus ~/my-project -p default=poweruser        # PowerUserAccess, within the role's ceiling
```

## Step 5: Sign in to Claude Code

The first time, click the Claude icon in the VS Code sidebar and sign in with your claude.ai plan (Pro, Max, Team, Enterprise) or a Claude Console account. The login is kept on your machine and reused by every later session, in any workspace. To use Amazon Bedrock instead, see [Claude sign-in](sign-in.md).

Check the session from the container's terminal:

```bash
aws sts get-caller-identity          # assumed-role/CactusAgentRole/claude-<session id>
aws s3 ls                            # works: reads are allowed
aws s3 mb s3://cactus-test-$RANDOM   # AccessDenied: the session is read-only
```

Now ask Claude to do something in AWS. If it needs a permission the session does not have, a request appears on the terminal that started the session; see [Permission requests](permission-requests.md).

## Step 6: Stop the session

Press `Ctrl+C` in the terminal that runs Cactus, or from any other terminal:

```bash
cactus stop ~/my-project
```

The credential files are deleted, the container and its network are removed, and the session record is kept. About 15 minutes later, when CloudTrail has caught up, you can see what the session did:

```bash
cactus report                  # lists recent sessions
cactus report <session id>     # the activity report
```

See [Reports and monitoring](reports.md).

## Platform notes

**Windows with WSL 2** (the tested platform)

- Enable systemd in `/etc/wsl.conf` (`[boot]`, `systemd=true`), then run `wsl --shutdown` from PowerShell.
- Install Docker Engine inside WSL (`sudo apt-get install docker.io`, and add yourself to the `docker` group), or use Docker Desktop.
- Keep projects on the WSL file system (`/home/...`), not under `/mnt/c`.
- Run `aws sso login` and `cactus` from the WSL shell. `code` is the Windows VS Code; Cactus opens it on the `\\wsl.localhost\...` path and closes that window when the session stops.

**Linux**: Docker Engine and VS Code on the same machine. When a session stops, VS Code shows a "disconnected" dialog instead of closing the window.

**macOS**: Docker Desktop, with your home directory shared (the default). As on Linux, the VS Code window is not closed at stop.

## Next steps

- [Using the terminal](cli.md): every option, several accounts, the configuration file.
- [Session policies](session-policies.md): choose what each session may do.
- [Network access](egress.md) and [Git](git.md): what the container can reach.
- [Troubleshooting](troubleshooting.md), if something did not work.
