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

**The install script** checks every prerequisite below, installs what is missing (it asks first) and then installs Cactus (Step 1). From a clone of this repository, on Linux, macOS or, on Windows, in a WSL shell:

```bash
git clone <this repository> cactus && cd cactus
./install.sh                     # VS Code
# ./install.sh --ide cursor      # or Cursor, or Kiro (--ide kiro)
# ./install.sh --check           # only say what is missing
# ./install.sh --yes             # install without asking
```

It uses apt on Debian and Ubuntu (WSL included) and Homebrew on macOS. The AWS CLI comes from AWS's own installer on Linux; on WSL the editor is installed on Windows with `winget`. What needs a permission the script does not have (no `sudo`) or a step on Windows' side is printed at the end, for you to run. It also puts `cactus` and `cactus-ui` on your `PATH`, adding `~/.local/bin` to your shell's startup file when it is missing. Run it again at any time: what is there is left alone. On another Linux distribution, `--check` lists what to install yourself.

Or check them by hand:

| Tool | Check |
|---|---|
| AWS CLI v2 | `aws --version` shows `aws-cli/2.x` |
| A container engine reached with the `docker` CLI: Docker Engine, colima, Podman or Docker Desktop ([Container engines](platforms.md#container-engines)) | `docker run --rm hello-world` |
| VS Code with the [Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers), or Cursor, or Kiro | `code --version` (or `cursor --version`, `kiro --version`), from the shell you will use |
| Python 3.10 or later, with its `venv` module (on Debian and Ubuntu, WSL included: `sudo apt install python3-venv`) | `python3 -m venv --help` |

You also need:

- A configured AWS CLI profile for the account, allowed to deploy a CloudFormation stack that creates an IAM role (or an administrator who [deploys the role for you](aws-setup.md#deploying-from-the-aws-console-or-by-hand)).
- `"window.restoreWindows": "none"` in your editor's user settings, so it does not reopen ended sessions ([why](platforms.md#keep-the-editor-from-reopening-a-finished-session)).

On Windows, all of these but the editor go inside WSL, and so does Cactus: it does not run from PowerShell. What your platform needs: [Platforms](platforms.md).

## Step 1: Install Cactus

`./install.sh` does this step. By hand: Cactus installs in a Python virtual environment, on every platform: most systems refuse `pip install` outside one. Linking its two commands onto your `PATH` makes them work in every terminal, without activating the environment.

On Linux, macOS and, on Windows, in a WSL shell:

```bash
git clone <this repository> cactus
cd cactus
python3 -m venv venv
venv/bin/pip install -e '.[ui]'
mkdir -p ~/.local/bin && ln -sf "$PWD/venv/bin/cactus" "$PWD/venv/bin/cactus-ui" ~/.local/bin/
cactus --help                  # not found? open a new terminal; on macOS, add ~/.local/bin to PATH in ~/.zshrc
```

`[ui]` also installs the [Web UI](ui.md)'s server. To update Cactus later, `git pull` and run the `pip install` line again.

## Step 2: Sign in to AWS

```bash
aws sso login --profile <name>                    # if your profile needs a sign-in
aws sts get-caller-identity --profile <name>      # note the account and the Arn
```

By default, the Cactus role trusts the permission set or the ARN this shows.

## Step 3: Deploy the Cactus role

The role is all Cactus needs in AWS. Its policy is the **ceiling**: the most permissions any Cactus session can use in that account.

```bash
cactus setup -p <your profile>=poweruser
# cactus setup -p <your profile>=readonly                                # a read-only ceiling instead
# cactus setup -p <your profile>=poweruser -t DeveloperPermissionSet     # trusted by another permission set
```

Run one of these. Cactus shows the CloudFormation stack it will deploy and asks first: answer `y`.

To deploy a StackSet for the whole organization, and for other options, see [Setting up AWS](aws-setup.md#deploying-with-flags). An administrator can also deploy the role [from the AWS console](aws-setup.md#deploying-from-the-aws-console-or-by-hand), without Cactus.

**Without deploying a role.** If your profiles switch from the management account to a role in each account (`OrganizationAccountAccessRole`, `AWSControlTowerExecution`), a session can assume that role instead, with `-n` or `-p <profile>/n`, or the matching checkboxes in the Web UI, and you can skip this step. Without such profiles, `-p '<glob>:OrganizationAccountAccessRole/n@<management profile>'` assumes it in the account of each matching profile, from the management profile. It is not recommended: no ceiling limits what the session can be granted. See [Without the cactus role](cli.md#without-the-cactus-role).

## Step 4: Start a session

Run one of these:

```bash
cactus start ~/my-project                       # a session on that workspace: the `default` profile, read-only
# cactus ~/my-project                           # the same thing: `start` is implied
# cactus ~/my-project -p default=poweruser      # PowerUserAccess this session, within the role's ceiling
# cactus ~/my-project -p 'dev-*=poweruser'      # every profile whose name matches, in the one session
# cactus ~/my-project -p dev=poweruser -p prod  # two accounts at once; prod keeps the configured policy
```

`-p` takes a profile name, and repeats. It narrows access within the ceiling, never widens it ([Session policies](session-policies.md)).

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

Leave the terminal open: it renews the credentials, which last at most an hour, and shows the agent's requests. With IAM Identity Center, Cactus warns you half an hour before your login ends: run `aws sso login` again and renewal carries on.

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

Cactus deletes the credentials and removes the container. It keeps the session record. Wait about 5 minutes (up to 15) for CloudTrail to catch up, then:

```bash
cactus scan                    # lists recent sessions
# cactus scan <session id>     # the activity report of one of them
```

The report compares what you asked the agent with what CloudTrail shows it did, and flags anything risky or unasked for ([Reports and monitoring](reports.md)).

## Next steps

- [Using the terminal](cli.md): every option, or the [Web UI and VS Code](ui.md).
- [Session policies](session-policies.md) and [permission requests](permission-requests.md).
- [Reports and monitoring](reports.md), with live monitoring and the session budget.
- [Network access](egress.md) and [Git security](git.md).
- [Agents and editors](agents-and-editors.md) and [Platforms](platforms.md).
- [Architecture and design](design/overview.md) and [Troubleshooting](troubleshooting.md).
