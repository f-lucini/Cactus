# Troubleshooting

Symptoms and fixes, by where they show up. If yours is not here, it is either new or a feature: open an issue and we will find out which.

**Topics**

- [Container engine and platform](#container-engine-and-platform)
- [Starting a session](#starting-a-session)
- [Inside the container](#inside-the-container)
- [Permission requests](#permission-requests)
- [Network and git](#network-and-git)
- [Reports and monitoring](#reports-and-monitoring)
- [Web UI](#web-ui)

## Container engine and platform

First, `docker version` must show a client and a server ([Checking the engine](platforms.md#checking-the-engine)).

**`permission denied while trying to connect to the Docker daemon socket` (Linux, WSL)**: `sudo usermod -aG docker $USER`, then sign out and in again (on WSL, `wsl --shutdown` from PowerShell).

**`native Windows is not supported` (Windows)**: Cactus runs inside WSL, not from PowerShell: install it there ([Windows](platforms.md#windows)).

**"An error occurred setting up the container" in VS Code (Windows)**: If *Show Log* has `Copy ...\.ssh\known_hosts` failing with `Aborted`, that file in `%USERPROFILE%\.ssh` is empty: delete it, or put a host in it.

**`failed to connect to the docker API at unix:///var/run/docker.sock` (macOS)**: `colima start --vm-type vz --mount-type virtiofs`. In VS Code's log with colima running, VS Code used the wrong Docker context: start the session with Cactus.

## Starting a session

**"your AWS SSO session has expired"**, or **"AWS SSO login for ... ends in N min"**: Run the `aws sso login --profile <name>` the message names. A running session renews within 30 seconds.

**"cannot assume arn:aws:iam::…:role/X (AccessDenied)"**: Role `X` is missing in that account, or does not trust your permission set (or role). Check the role's OUs and `trust` ([Setting up AWS](aws-setup.md)), or map the account's role name in `roles`. `-r` names a role, not a permission level (`-p <profile>=poweruser`).

**"managed policy 'X' is neither an AWS managed policy nor a customer managed policy…"**: Check the spelling, or use the ARN. *"is ambiguous: A, B"*: give one of the names. `AccessDenied` on the lookup: your profile cannot call `iam:GetPolicy` or `iam:ListPolicies`, so use ARNs.

**"profile pattern … matches no host profile"**: Compare with `aws configure list-profiles`.

**"no policy rule matches profile … and policies.default is null"**: With `default: null`, every profile needs a rule.

**"… is or contains a home directory" / "… is inside one of .aws, .cactus, …"**: Pick the project's own directory. The workspace is writable, so it cannot be your home, a folder above it (`/`, `/home`, `/mnt/c/Users/<you>`), or under `~/.aws`, `~/.ssh`, `~/.cactus`, `~/.claude`, `~/.gnupg` or `~/.config`.

**"session … is already active on this workspace"**: `cactus stop <workspace>` ends the other session, or cleans up if its process is gone.

**"session … is running on …, which contains this workspace"** (or *is inside this workspace*): Nested workspaces never run at the same time ([Several sessions at once](cli.md#several-sessions-at-once)). Stop the other session, or work in a separate clone of the repository.

**The first start is slow**: It builds the tools image (a few minutes, about 1.8 GB), once.

**"could not build the tools image"**: The build needs `awscli.amazonaws.com`, a GPG key server and `apt.releases.hashicorp.com`. With `agent_cli`, also `deb.nodesource.com` and npm. See the error with `docker build -t cactus-devcontainer src/devcontainer-image/`. Behind a proxy, add your CA or an `HTTPS_PROXY` build argument to that Dockerfile.

**`docker: unknown command: docker buildx` in the Dev Containers log**: Harmless. Install `docker-buildx` to remove it.

**VS Code does not open** (in the Web UI, the notification *VS Code did not open on the session*): The terminal, or the notification, gives the reason and a `code --folder-uri …` command: run it, or open the folder and run **Dev Containers: Reopen in Container**. If `code` itself fails with `…/.vscode-server/…/node: not found`, the shell still has the `code` of a VS Code window that is gone (or whose server an update left incomplete) first on its `PATH`: run it from a new terminal, or use VS Code's own command (on WSL, `"/mnt/c/Users/<you>/AppData/Local/Programs/Microsoft VS Code/bin/code"`). Cactus itself skips such a `code` and uses VS Code's own.

**Cursor does not open, or opens a local window**: `cursor` must be on the `PATH`, with Cursor's Dev Containers extension (`cursor --install-extension anysphere.remote-containers`). On WSL, also its WSL extension (`anysphere.remote-wsl`).

**`'cursor' command not found` or `'kiro' command not found` on WSL, right after installing the editor**: Open a new WSL terminal (or `wsl --shutdown`), or use the command Cactus printed.

**Kiro: "Could not establish connection to cactus-…"**: Check, in order:

1. Open Remote - SSH 0.4.0 or later is installed (`kiro --install-extension jeanp413.open-remote-ssh --force`).
2. `~/.ssh/config` starts with `Include cactus.conf` (on WSL, the Windows file).
3. The container runs (`docker ps --filter name=cactus-`).

Kiro's log: *Output → Remote - SSH*.

**Kiro: "Kiro sessions need the Dev Containers CLI"**: Install Node.js, then `npm install -g @devcontainers/cli`.

**Kiro attached, but the agent's panel is missing, the window stays open at stop, or Kiro's sign-in stays on "We will take you to your default web browser…"** (log: `User declined to trust remote authority`): Start again and answer **Trust and Connect** ([Kiro](agents-and-editors.md#kiro)).

**At start, the editor reopens a stopped session and fails with `network cactus-… not found`** (Kiro: *Could not establish connection to cactus-…*): Set `"window.restoreWindows": "none"` ([Keep the editor from reopening a finished session](platforms.md#keep-the-editor-from-reopening-a-finished-session)).

**The Cursor window stays open after the session stops**: Close it ([VS Code and Cursor](agents-and-editors.md#vs-code-and-cursor)).

**`Ctrl+C` does not close the VS Code window**: With unsaved files, VS Code asks first, but the container goes two seconds later. On WSL, a custom `window.title` can stop it: Cactus looks for the workspace name and "Dev Container".

## Inside the container

**No AWS credentials**: Is Cactus still running? On your machine, `ls ~/.cactus/sessions/<id>/aws/` must show a `.json` file per profile and `config`. If the container is older than the session, **Dev Containers: Rebuild Container**.

**`Unable to locate credentials`**: Name the profile (`--profile <name>` or `AWS_PROFILE`), or set `default_profile` in the configuration.

**`sudo` does not work**: By design. Use `pip install <package>` (into `~/.local`), or add the tool to the image ([Container tools](container.md)).

**Claude Code or Codex asks to sign in again, or "Failed to refresh OAuth token"**: Sign in again in any session (for Codex with `agent_cli: true`, also `codex login --device-auth`): every workspace shares the login. Keep the terminal running Cactus alive: it syncs the copies.

**The Claude Code or Codex extension does not start, or is missing**: Check the editor's attach extension (Dev Containers, or Open Remote - SSH for Kiro), then **Dev Containers: Rebuild Container**. Cursor's marketplace can lag behind. Kiro needs **Trust and Connect**.

**"cactus: the host did not record this within 20 seconds, so it was not run"**: The process on your machine that runs the session is not answering: the session is stopping, its terminal or the Web UI server is paused (`Ctrl+Z`, a laptop that slept), or it is no longer running. Closing the browser does not end a session started from the Web UI: its server runs in the background, and the page opened again (shortcut, `cactus-ui`) finds the session. If `cactus-ui --status` finds no server, it was stopped from outside: its log, `~/.cactus/api.log`, may say why. On WSL, WSL can stop background processes once no WSL terminal or window is open ([microsoft/WSL#13291](https://github.com/microsoft/WSL/issues/13291)); keep a WSL terminal open while sessions run. `cactus-ui` ends such a session when it starts again (a notification says so), and so does `cactus stop <workspace>`; then start it again ([Chat journal](reports.md#when-the-host-does-not-answer)).

**Codex: "sandbox error" or "bwrap: No permissions to create a new namespace"**: Choose *Agent (full access)*. *Agent* (workspace-write) falls back to read-only ([Codex](agents-and-editors.md#codex)).

## Permission requests

**A request never gets an answer**: Answer it on the terminal that runs Cactus, or in the Web UI for its sessions. Without a terminal, every request is denied. `cactus-perm wait` returns `pending` after 60 seconds, and the agent runs it again.

**`cactus-perm: /run/cactus/requests is not writable`**: The session has `ask_access: false`: start it again with requests on.

**"the credentials issued before … could not be revoked"**: Your permission set (or IAM role or user) lacks `iam:PutRolePolicy` on the Cactus role ([Prerequisites and permissions](aws-setup.md#prerequisites-and-permissions)). The change applies to new credentials. The old ones stay valid until they expire.

## Network and git

**`403` from the proxy, "not on this session's allowlist"**: If the task needs the host, add it to `egress.allow` ([Network access](egress.md)).

**"egress allowlist: cannot create the internal network"**: Docker is not reachable, or an earlier session's container still uses the network: `cactus stop <workspace>`, then start again.

**"could not create a Docker network: the container uses Docker's default bridge"**: Other containers on that network, other sessions' included, can reach this one. Stop the session; `docker network ls` shows whether Docker ran out of address pools (remove unused networks with `docker network prune`), then start again.

**"session … can push to the same repositories"**: Another running session has a token for the same repositories. A warning: what one of them pushes, the other can fetch and run with its own AWS access ([Several sessions at once](cli.md#several-sessions-at-once)).

**VS Code extensions fail to install with the allowlist**: Add the host from the error to `egress.allow`, or list the extension in `extensions`.

**"git token file … is readable by others"**: `chmod 600 <file>`.

**`git push` fails with "Authentication failed"**: The repository is not in the host's `remotes` (git prints why), or the token lacks the permission. Check the start line `Git: … HTTPS tokens for …`.

**`git config` fails in the container**: By design: the session's git configuration and `.git/config` are read-only ([Git security](git.md)).

## Reports and monitoring

Which login an analysis needs: [Which model runs the analyses](reports.md#which-model-runs-the-analyses).

**A report shows 0 write events**: CloudTrail delivers events in about 5 minutes (up to 15): scan the session again later (`cactus scan <session id>`). Your profile needs `cloudtrail:LookupEvents` (failures show as warnings).

**"Analysis failed: no Claude login to run the analysis with"**: Sign in to Claude Code once in a session, create `~/.cactus/analyzer-token`, or use Amazon Nova (`analysis.engine: bedrock`).

**"Analysis failed: no Codex login to run the analysis with"**: Sign in to Codex once in a session, or choose another `analysis.engine`.

**"Analysis failed … OAuth access token has been revoked"**: Sign in again in a session, or use `~/.cactus/analyzer-token`, then scan the session again.

**"Analysis failed: docker build failed"**: The analysis image needs `node:22-bookworm-slim` and the Claude Code package from npm. See the error with `docker build -t cactus-analyzer src/sandbox/`.

**"Monitoring: this window could not be checked"**: Nothing to do. The next window tries again, and the final report covers the whole session.

## Web UI

**`cactus-ui: command not found`**, or **`No module named 'cactus'` in `~/.cactus/api.log`**: Run `venv/bin/pip install -e '.[ui]'` again from the repository root, and check that `cactus-ui` is linked onto your `PATH` ([Install Cactus](getting-started.md#step-1-install-cactus)).

**The browser shows JSON with `"web_ui": "not built"`**, or **"This Web UI build is older than the Cactus server"** (options described here are missing): `cd ui/web && npm install && npm run build`, then reload the page. Reinstall the VS Code extension too ([Updating](ui.md#updating)).

**The server does not answer**: `cactus-ui --status`, then the log in `~/.cactus/api.log`, then `cactus-ui --stop; cactus-ui`.

**A container is still running after `cactus-ui --stop`**: A session that did not finish stopping within 45 seconds is named in `~/.cactus/api.log` ("Sessions still stopping"). Start the server again, which ends it, or run `cactus stop <workspace>`.

**Port already in use**: `cactus-ui --port 9000` (and `--ui-port` if you fixed the Web UI's).

**The desktop shortcut does nothing (WSL)**: Run `cactus-ui --create-shortcut` again (from the virtual environment Cactus is installed in). If the server still does not start, see the end of `~/.cactus/api.log` (on WSL, also the shortcut's minimized console window).

**The browser does not open (WSL)**: Install `wslu` (`sudo apt install wslu`), or open the address `cactus-ui --url` prints.

**The Web UI says "Open Cactus from its shortcut"**: Open it from the shortcut, `cactus-ui`, or **Cactus: Open Web UI** in VS Code. In another browser, paste the address `cactus-ui --url` prints (valid once, for five minutes).

**"Could not revoke" on a monitor alert**: Revoke it on the terminal that started the session: it asks when the alert arrives.
