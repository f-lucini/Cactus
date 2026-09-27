# Getting started

This guide takes you from nothing to a working session in one AWS account: you install Cactus, deploy the IAM role the agent assumes, start a session, and stop it. About 5 minutes of work, plus the first image build (usually under 10). It uses the supported combination, Claude Code in VS Code; Codex (or both agents), Cursor and Kiro are experimental alternatives, chosen with one option ([Agents and editors](agents-and-editors.md)).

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

Which engine to install and what else your platform needs: [Platforms](platforms.md). Set your editor not to reopen its last windows at start (`"window.restoreWindows": "none"`), or it will try to reopen sessions that have ended: [how, on each platform](platforms.md#keep-the-editor-from-reopening-a-finished-session).

You also need an IAM Identity Center (SSO) profile in `~/.aws/config` for the account the agent will work in, with a permission set that can deploy a CloudFormation stack there (an administrator, for this guide). `aws configure sso` creates one.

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

To also get the Web UI, install with `pip install --user -e '.[ui]'` and see [Web UI and VS Code](ui.md). A session never runs on the directory Cactus itself runs from: keep your projects elsewhere (to work on Cactus, see [Contributing with Cactus](contributing.md)).

## Step 2: Sign in to AWS

```bash
aws sso login                     # or: aws sso login --profile <name>
aws sts get-caller-identity       # note the account and the permission set
```

The `Arn` looks like `arn:aws:sts::<account>:assumed-role/AWSReservedSSO_<PermissionSet>_<suffix>/<you>`. The next step reads that `<PermissionSet>` by itself: only the permission set you are signed in with will be allowed to assume the Cactus role. To have the role trust another one instead, see [Setting up AWS](aws-setup.md#deploying-with-flags).

## Step 3: Deploy the Cactus role

The role is the only thing Cactus needs in AWS. The policy you give it here is the role's own, so it is the **ceiling** of every session in that account: the most one will ever be able to do, whatever policy it is started with (step 4 picks that one). It deploys with a single command, no file to write:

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

Cactus works out the permission set you are signed in with, the region and the organization from your profile, shows what it will deploy, and asks before it touches anything. Answer `y`: the stack creates a role named `CactusAgentRole`, which is what a session assumes. Sessions still start read-only; you choose more per session.

Only the permission set you signed in with in step 2 may assume the role. To trust another one, to name the role, or for the setup file that covers the cases the flags do not, see [Setting up AWS](aws-setup.md#deploying-with-flags).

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

Leave the terminal open: it renews the credentials, and it is where you answer the agent's permission requests.

The agent's credentials last one hour and are renewed every 45 minutes from your SSO login, for as long as that lasts (usually 8 or 12 hours, as your organization set it). Half an hour before your login ends, the terminal, the Web UI and VS Code tell you so, with the command to run, `aws sso login --profile <name>`; as soon as you have signed in again the session's credentials are renewed, and the agent never notices.

Profiles are the ones in your `~/.aws/config`; `-p` takes a name or a glob, and repeats. Whatever you ask for stays within the role's ceiling from step 3: it narrows, never widens. See [Session policies](session-policies.md).

## Step 5: Sign in to the agent

The first time, click the Claude icon in the VS Code sidebar and sign in with your claude.ai plan (Pro, Max, Team, Enterprise) or a Claude Console account. The login is kept on your machine and reused by every later session, in any workspace; if Claude Code is already signed in on your machine (`~/.claude`, and on WSL the Windows one too), the session is signed in from the start.

With Codex (`--agent codex`, or both with `--agent claude-code,codex`), open the Codex panel and choose **Sign in with ChatGPT**, or use an OpenAI API key; a Codex extension already signed in on your machine counts the same way. To use Amazon Bedrock instead, see [Agent sign-in](sign-in.md).

Check the session from the container's terminal:

```bash
aws sts get-caller-identity          # assumed-role/CactusAgentRole/claude-<session id>
aws s3 ls                            # works: reads are allowed
aws s3 mb s3://cactus-test-$RANDOM   # AccessDenied: the session is read-only
```

Now ask the agent to do something in AWS. If it needs a permission the session does not have, a request appears on the terminal that started the session; see [Permission requests](permission-requests.md).

## Step 6: Stop the session

Press `Ctrl+C` in the terminal that runs Cactus, or from any other terminal:

```bash
cactus stop ~/my-project
```

The credential files are deleted, the container and its network are removed, and the session record is kept. Once CloudTrail has caught up, usually within a few minutes, you can see what the session did:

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
