# Getting started

From nothing to a working session in one AWS account: install Cactus, deploy the role, start a session, stop it. About 5 minutes, plus the first image build (usually under 10). It uses Claude Code in VS Code; Codex, Cursor and Kiro are one option away ([Agents and editors](agents-and-editors.md)).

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
| A Docker-compatible container engine, reached with the `docker` CLI: Docker Engine, colima, Podman or Docker Desktop ([Container engines](container-engines.md)) | `docker run --rm hello-world` |
| VS Code with the [Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers) (or Cursor, or Kiro: [Agents and editors](agents-and-editors.md)) | `code --version` (`cursor --version`, `kiro --version`), from the shell you will use |
| Python 3.10 or later | `python3 --version` (on Windows, `python --version`) |

What your platform needs: [Platforms](platforms.md). Set `"window.restoreWindows": "none"` in your editor's user settings, or it will try to reopen sessions that have ended ([why](platforms.md#keep-the-editor-from-reopening-a-finished-session)).

You also need an IAM Identity Center (SSO) profile for the account (`aws configure sso`), with a permission set that can deploy a CloudFormation stack there.

## Step 1: Install Cactus

```bash
git clone <this repository> cactus
cd cactus
pip install --user -e .        # on Debian/Ubuntu, add --break-system-packages if pip refuses
cactus --help
```

On Windows, from PowerShell, install into a virtual environment instead:

```powershell
git clone <this repository> cactus
cd cactus
python -m venv venv
venv\Scripts\activate
pip install -e ".[ui]"
cactus --help
```

For the Web UI, install `'.[ui]'` instead of `.` ([Web UI and VS Code](ui.md)). To work on Cactus itself in a session: [Contributing with Cactus](contributing.md).

## Step 2: Sign in to AWS

```bash
aws sso login                     # or: aws sso login --profile <name>
aws sts get-caller-identity       # note the account and the permission set
```

The `Arn` looks like `arn:aws:sts::<account>:assumed-role/AWSReservedSSO_<PermissionSet>_<suffix>/<you>`: the next step trusts that permission set, and only it, to assume the Cactus role.

## Step 3: Deploy the Cactus role

The role is the only thing Cactus needs in AWS. Its policy is the **ceiling** of every session in that account: the most one can ever do, whatever policy it starts with (step 4 picks that one).

```bash
# One account: a CloudFormation stack in the account your profile signs in to.
cactus setup -p <your profile>=poweruser

# A whole organization, from the management account: one CloudFormation StackSet
# per policy, on the organizational units you name (r-<root id> is all of them).
cactus setup -m <management profile> -o <ou-id>=poweruser -o <ou-id>=readonly

# ... and, optional, the Athena table the activity reports query, over the bucket
# the organization trail delivers to, in the log archive account.
cactus setup -m <management profile> -o <ou-id>=poweruser \
  -a <log archive profile>=<trail bucket>
```

Cactus reads the permission set, region and organization from your profile, shows what it will deploy and asks first. Answer `y`: the stack creates `CactusAgentRole`. Sessions still start read-only.

To trust another permission set, name the role, or use a setup file: [Setting up AWS](aws-setup.md#deploying-with-flags). The templates are plain CloudFormation, so whoever administers your accounts can also deploy them **directly from the AWS console** (a stack, or a StackSet on your OUs) without installing Cactus: [Deploying from the AWS console](aws-setup.md#deploying-from-the-aws-console-or-by-hand).

## Step 4: Start a session

```bash
cactus start ~/my-project                       # a session on that workspace: the `default` profile, read-only
cactus ~/my-project                             # the same thing: `start` is implied
cactus ~/my-project -p default=poweruser        # PowerUserAccess this session, within the role's ceiling
cactus ~/my-project -p 'dev-*=poweruser'        # every profile whose name matches, in the one session
cactus ~/my-project -p dev=poweruser -p prod    # two accounts at once; prod keeps the configured policy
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
5. Opens the editor attached to the container: VS Code, unless `--ide cursor` or `--ide kiro` (or `ide:` in the configuration) says otherwise.

Leave the terminal open: it renews the credentials (one hour each, from your SSO login) and is where you answer the agent's requests. Half an hour before your SSO login ends, the terminal, the Web UI and VS Code say so; after `aws sso login` renewal carries on and the agent never notices.

`-p` takes a profile name or a glob, and repeats; it narrows within the role's ceiling, never widens. See [Session policies](session-policies.md).

## Step 5: Sign in to the agent

The first time, click the Claude icon in the sidebar and sign in with your claude.ai plan or a Claude Console account. The login is kept on your machine and reused by every session; if Claude Code is already signed in on your machine, the session starts signed in. Codex, API keys and Amazon Bedrock: [Agent sign-in](sign-in.md).

Check the session from the container's terminal:

```bash
aws sts get-caller-identity          # assumed-role/CactusAgentRole/claude-<session id>
aws s3 ls                            # works: reads are allowed
aws s3 mb s3://cactus-test-$RANDOM   # AccessDenied: the session is read-only
```

Now ask the agent to do something in AWS. If it needs more, a request appears on the terminal: [Permission requests](permission-requests.md).

## Step 6: Stop the session

Press `Ctrl+C` in the terminal that runs Cactus, or from any other terminal:

```bash
cactus stop ~/my-project
```

Credentials are deleted, the container is removed, the session record is kept. Once CloudTrail has caught up (a few minutes):

```bash
cactus report                  # lists recent sessions
cactus report <session id>     # the activity report
```

See [Reports and monitoring](reports.md).

## Next steps

- [Using the terminal](cli.md): every option, several accounts, the configuration file.
- [Session policies](session-policies.md): choose what each session may do.
- [Permission requests](permission-requests.md): how the agent asks for more, and how you answer.
- [Network access](egress.md) and [Git security](git.md): what the container can reach, and what stays on your machine.
- [Agents and editors](agents-and-editors.md): Codex, both agents at once, Cursor and Kiro.
- [Platforms](platforms.md): the setup for Windows, macOS and Linux.
- [Architecture and design](design/overview.md): how it all works, and why.
- [Troubleshooting](troubleshooting.md), if something did not work.
