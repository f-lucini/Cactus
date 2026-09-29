# Troubleshooting

**Topics**

- [Container engine and platform](#container-engine-and-platform)
- [Starting a session](#starting-a-session)
- [Inside the container](#inside-the-container)
- [Permission requests](#permission-requests)
- [Network and git](#network-and-git)
- [Reports and monitoring](#reports-and-monitoring)
- [Web UI](#web-ui)

## Container engine and platform

Start with `docker version` in the shell you run Cactus in: it must show a client and a server ([Checking the engine](container-engines.md#checking-the-engine)).

**`permission denied while trying to connect to the Docker daemon socket` (Linux, WSL)**: `sudo usermod -aG docker $USER`, then sign out and in again (on WSL, `wsl --shutdown` from PowerShell).

**`failed to connect to the docker API at npipe:////./pipe/docker_engine` (Windows)**: The engine is not running: `podman machine start` (after every restart of Windows), or start Docker Desktop.

**`docker` is not recognized as the name of a cmdlet (Windows)**: Put the static `docker.exe` in a folder on your `PATH` ([Platforms](platforms.md#natively-from-powershell)) and open a new PowerShell.

**`podman machine start` fails with "machine is not listening on ssh port" (Windows)**: Seen after a restart. Run `wsl --shutdown`, then `podman machine start` again.

**The Podman installer fails with error 1625 (Windows Server)**: Run it elevated (*Run as administrator*).

**`podman machine init` fails (Windows)**: It needs WSL 2: `wsl --install` from an elevated PowerShell and restart; in a virtual machine, turn on nested virtualization first.

**"An error occurred setting up the container" in VS Code (Windows)**: If the Dev Containers log (*Show Log*) shows `Copy ...\.ssh\known_hosts` failing with `Aborted`, the file is empty (`podman machine ssh` may leave it so in `%USERPROFILE%\.ssh`): delete it, or put a host in it.

**`WARNING: UNPROTECTED PRIVATE KEY FILE!` on `git push` (Windows)**: Mounted files have mode `0777` there, and SSH refuses such a key. Use `git.credentials` instead of `git.ssh_key` ([Git security](git.md)).

**`failed to connect to the docker API at unix:///var/run/docker.sock` (macOS)**: colima is not running: `colima start --vm-type vz --mount-type virtiofs`. With colima running, the same message in VS Code's Dev Containers log means VS Code was opened on the default context: start the session with Cactus, which names colima's context.

## Starting a session

**"your AWS SSO session has expired"**, or **"AWS SSO login for ... ends in N min"**: Run the `aws sso login --profile <name>` the message names. A running session renews its credentials within 30 seconds of your sign-in.

**"cannot assume arn:aws:iam::…:role/X (AccessDenied)"**: Role `X` does not exist in that account or does not trust your permission set: check the role's OUs and `permission_set` ([Setting up AWS](aws-setup.md)), or map the account's role name in `roles`. `-r` names a role, not a permission level (`-p <profile>=poweruser`).

**"managed policy 'X' is neither an AWS managed policy nor a customer managed policy…"**: Not found, even as a short form: check the spelling or use the ARN. *"is ambiguous: A, B"*: give one of the listed names. An `AccessDenied` on the lookup means your profile cannot call `iam:GetPolicy` or `iam:ListPolicies`: use ARNs.

**"profile pattern … matches no host profile"**: The glob is matched against `aws configure list-profiles`. Check the spelling.

**"no policy rule matches profile … and policies.default is null"**: With `default: null`, every profile needs a rule.

**"… is or contains a home directory" / "… is inside one of .aws, .cactus, …"**: The workspace is mounted read-write, so it cannot be your home, a folder above it (`/`, `/home`, `/mnt/c/Users/<you>`), or under `~/.aws`, `~/.ssh`, `~/.cactus`, `~/.claude`, `~/.gnupg` or `~/.config`. Pick the project's own directory.

**"session … is already active on this workspace"**: Another Cactus process runs on that folder. `cactus stop <workspace>` ends it, or cleans up if the process is gone.

**The first start is slow**: It builds the tools image (a few minutes, about 1.8 GB); later sessions reuse it.

**"could not build the tools image"**: The build needs `awscli.amazonaws.com`, a GPG key server, `apt.releases.hashicorp.com` and, with `agent_cli`, `deb.nodesource.com` and npm. See the error with `docker build -t cactus-devcontainer src/devcontainer-image/`; behind a proxy, add your CA or an `HTTPS_PROXY` build argument to that Dockerfile.

**`docker: unknown command: docker buildx` in the Dev Containers log**: Harmless (the classic builder is used). Install `docker-buildx` to remove it.

**VS Code does not open**: Run the `code --folder-uri …` command the terminal prints, or open the folder and run **Dev Containers: Reopen in Container**.

**Cursor does not open, or opens a local window**: `cursor` must be on the `PATH`, with Cursor's Dev Containers extension (`cursor --install-extension anysphere.remote-containers`); on WSL also its WSL extension (`anysphere.remote-wsl`), which it offers the first time.

**`'cursor' command not found` or `'kiro' command not found` on WSL right after installing the editor**: WSL reads the Windows `PATH` when it starts. Open a new WSL terminal (or `wsl --shutdown`), or use the command Cactus printed.

**Kiro: "Could not establish connection to cactus-…"**: Check in order: Open Remote - SSH is installed (`kiro --install-extension jeanp413.open-remote-ssh`); `~/.ssh/config` (on WSL, the Windows one) starts with `Include cactus.conf`; the container runs (`docker ps --filter name=cactus-`). Kiro's log: *Output → Remote - SSH*. For a session that already stopped: [Keep the editor from reopening a finished session](platforms.md#keep-the-editor-from-reopening-a-finished-session).

**Kiro: "Kiro sessions need the Dev Containers CLI"**: Install Node.js and `npm install -g @devcontainers/cli`.

**Kiro attached, but the agent's panel is missing, the window stays open at stop, or Kiro's sign-in stays on "We will take you to your default web browser…"**: Kiro starts nothing in the container until you trust the remote host. After **Don't Connect** or a closed prompt (log: `User declined to trust remote authority`), start the session again and answer **Trust and Connect** ([Kiro](agents-and-editors.md#kiro)).

**At start, the editor reopens a stopped session and fails with `network cactus-… not found`** (Kiro: *Could not establish connection to cactus-…*): Set `"window.restoreWindows": "none"` in the editor's user settings and start sessions with Cactus ([Keep the editor from reopening a finished session](platforms.md#keep-the-editor-from-reopening-a-finished-session), also for removing the container it created).

**The Cursor window stays open after the session stops**: Close it (before stopping, next time). Cursor may then create the container again; the next session's stop removes it, or `docker rm` it ([VS Code and Cursor](agents-and-editors.md#vs-code-and-cursor)).

**`Ctrl+C` does not close the VS Code window**: The tools image's *Cactus session window* extension closes it (an older image is rebuilt at the next start). With unsaved files VS Code asks first; the container goes two seconds later anyway. On WSL, Cactus also closes a window whose title has the workspace name and "Dev Container", which a custom `window.title` can defeat.

## Inside the container

**No AWS credentials**: Is Cactus still running? `ls ~/.cactus/sessions/<id>/aws/` on your machine must show a `.json` file per profile and `config`. If the container predates the session, **Dev Containers: Rebuild Container**.

**`Unable to locate credentials`**: Name the profile (`--profile <name>` or `AWS_PROFILE`), or set `default_profile` in the configuration.

**`sudo` does not work**: By design. `pip install <package>` still works (into `~/.local`), or add the tool to the image ([Container tools](container.md)).

**Claude Code or Codex asks to sign in again, or "Failed to refresh OAuth token"**: The login is stale: sign in once more in any session (for Codex, or `codex login --device-auth` with `agent_cli: true`); it is shared with every workspace. Check that the terminal running Cactus is alive: it keeps the copies in step.

**The Claude Code or Codex extension does not start, or is missing**: Check the editor's attach extension on your machine (Dev Containers, Cursor's own, or Open Remote - SSH for Kiro), then **Dev Containers: Rebuild Container**. Cursor's marketplace can lag behind; Kiro starts extensions only once you trust the remote host.

**"cactus: the host did not record this within 20 seconds, so it was not run"**: The session is stopping, or the terminal or Web UI running it is stuck or suspended (`Ctrl+Z`, a laptop that slept). Resume it, or restart the session ([Chat journal](chat-journal.md#when-the-host-does-not-answer)).

**Codex: "sandbox error" or "bwrap: No permissions to create a new namespace"**: Codex's own sandbox cannot run in the container. *Agent* (workspace-write) falls back to read-only: choose *Agent (full access)* ([Codex](agents-and-editors.md#codex)).

## Permission requests

**A request never gets an answer**: Requests are answered on the terminal that runs Cactus (or in the Web UI for its sessions); a session started without a terminal denies them all. `cactus-perm wait` returns `pending` after 60 seconds, and the agent runs it again.

**`cactus-perm: /run/cactus/requests is not writable`**: The session was started with `ask_access: false`. Start it again with requests on.

**"the credentials issued before … could not be revoked"**: Your permission set lacks `iam:PutRolePolicy` on the Cactus role ([Permissions](aws-setup.md#permissions)). The change applies to new credentials; the old ones stay valid until they expire.

## Network and git

**`403` from the proxy, "not on this session's allowlist"**: The session runs with `egress: allowlist`. Add the host to `egress.allow` if the task needs it ([Network access](egress.md)).

**"egress allowlist: cannot create the internal network"**: Docker is not reachable, or a container of an earlier session is still attached to the workspace's network: `cactus stop <workspace>`, then start again.

**VS Code extensions fail to install with the allowlist**: Add the host in the error to `egress.allow`, or install the extension through `extensions` so it is part of the container setup.

**"git token file … is readable by others"**: `chmod 600 <file>`.

**`git push` fails with "Authentication failed"**: The repository is not in the host's `remotes` (git prints why), or the token lacks the permission. Check the start line `Git: … HTTPS tokens for …`.

**`git config` fails in the container**: By design: the session's git configuration and the workspace's `.git/config` are read-only ([Git security](git.md)).

## Reports and monitoring

**A report shows 0 write events**: CloudTrail usually delivers within about 5 minutes: run the report again later. Your profile needs `cloudtrail:LookupEvents`; failures are printed as warnings.

Which login an analysis needs follows the session's agents; for a session with no agent (the editor's own AI), `analysis.engine` (`claude` or `codex`) decides, or else the agent the configuration names, Claude Code when it names none ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

**"Analysis failed: no Claude login to run the analysis with"**: No session has signed in to Claude Code yet. Sign in once in a session, create `~/.cactus/analyzer-token`, or run the analyses on Amazon Nova with `analysis.engine: bedrock`.

**"Analysis failed: no Codex login to run the analysis with"**: No session has signed in to Codex yet. Sign in once inside a session, or choose another engine with `analysis.engine`.

**"Analysis failed … OAuth access token has been revoked"**: The shared login is stale: sign in again inside a session, or use `~/.cactus/analyzer-token`, then generate the report again.

**"Analysis failed: docker build failed"**: The analysis image needs `node:22-bookworm-slim` and the Claude Code package from npm: `docker build -t cactus-analyzer src/sandbox/`.

**"Monitoring: this window could not be checked"**: The next window tries again, and the final report covers the whole session.

## Web UI

**`cactus-ui: command not found`**, or **`No module named 'cactus'` in `~/.cactus/api.log`**: The package is not installed in that virtual environment (or was installed before the code moved to `src/`): run `pip install -e '.[ui]'` again from the repository root.

**The browser shows JSON with `"web_ui": "not built"`**, or **"This Web UI build is older than the Cactus server"** (options described here are missing): `cd ui/web && npm install && npm run build`, then reload (no server restart). Reinstall the VS Code extension too ([Updating](ui.md#updating)).

**The server does not answer**: `cactus-ui --status`, the log in `~/.cactus/api.log`, then `cactus-ui --stop; cactus-ui`.

**Port already in use**: `cactus-ui --port 9000`.

**The desktop shortcut does nothing (WSL, Windows)**: It runs the virtual environment it was created from: activate that one and run `cactus-ui --create-shortcut`. If the server still does not start, the reason is at the end of `~/.cactus/api.log` (on WSL, also in the shortcut's minimized console window).

**The browser does not open (WSL)**: Install `wslu` (`sudo apt install wslu`), or open the address `cactus-ui --url` prints.

**The Web UI says "Open Cactus from its shortcut"**: This browser was never signed in, its storage was cleared, or the server restarted (new token). Open it from the shortcut, `cactus-ui`, or **Cactus: Open Web UI** in VS Code; in another browser, paste the address `cactus-ui --url` prints (valid once, for five minutes).

**"Could not revoke" on a monitor alert**: Sessions started from a terminal are revoked there: the terminal asks when the alert arrives.
