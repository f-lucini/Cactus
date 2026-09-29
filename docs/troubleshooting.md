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

Start with `docker version` in the shell you run Cactus in: it must show a client and a server ([Container engines](container-engines.md#checking-the-engine)).

**`permission denied while trying to connect to the Docker daemon socket` (Linux, WSL)**: Your user is not in the `docker` group: `sudo usermod -aG docker $USER`, then sign out and in again (on WSL, `wsl --shutdown` from PowerShell).

**`failed to connect to the docker API at npipe:////./pipe/docker_engine` (Windows)**: The engine is not running. Run `podman machine start` (after every restart of Windows), or start Docker Desktop.

**`docker` is not recognized as the name of a cmdlet (Windows)**: The Docker CLI is not on your `PATH`: put the static `docker.exe` in a folder on your `PATH` ([Platforms](platforms.md#natively-from-powershell)) and open a new PowerShell.

**`podman machine start` fails with "machine is not listening on ssh port" (Windows)**: Seen after a restart of Windows. Run `wsl --shutdown`, then `podman machine start` again.

**The Podman installer fails with error 1625 (Windows Server)**: The installer is refused by system policy when it is not elevated. Run it from an elevated PowerShell or with *Run as administrator*.

**`podman machine init` fails (Windows)**: The machine runs in WSL 2. Run `wsl --install` from an elevated PowerShell and restart; in a virtual machine, turn on nested virtualization first.

**"An error occurred setting up the container" in VS Code (Windows)**: Look at the Dev Containers log (*Show Log*) for `Copy ...\.ssh\known_hosts` failing with `Aborted`: Dev Containers cannot copy an *empty* `known_hosts`, which `podman machine ssh` may leave in `%USERPROFILE%\.ssh`. Delete the empty file (or put a host in it) and start the session again.

**`WARNING: UNPROTECTED PRIVATE KEY FILE!` on `git push` (Windows)**: Files mounted into the container appear with mode `0777` on Windows, and SSH refuses such a key. Use an HTTPS token (`git.credentials`) instead of `git.ssh_key` ([Git security](git.md)).

**`failed to connect to the docker API at unix:///var/run/docker.sock` (macOS)**: colima is not running; while it is stopped, the Docker CLI falls back to its default context, which points there. Run `colima start --vm-type vz --mount-type virtiofs`: it makes `colima` the current context again (`docker context ls`). The same message in VS Code's Dev Containers log, with colima running, means VS Code was opened on the default context: start the session with Cactus, which names colima's context when it opens VS Code.

## Starting a session

**"your AWS SSO session has expired"**, or **"AWS SSO login for ... ends in N min"**: Run the `aws sso login --profile <name>` the message names, on your machine. A running session renews its credentials as soon as you have signed in (at the latest within 30 seconds).

**"cannot assume arn:aws:iam::…:role/X (AccessDenied)"**: The role `X` does not exist in that account, or does not trust your permission set. Check that the account is in one of the role's OUs and that your permission set is the role's `permission_set` ([Setting up AWS](aws-setup.md)), or map the account's role name in `roles`. If you passed `-r PowerUserAccess` expecting a permission level: `-r` names a role; use `-p <profile>=poweruser`.

**"managed policy 'X' is neither an AWS managed policy nor a customer managed policy…"**: The name was not found, even as a short form. Check the spelling, or use the ARN. *"is ambiguous: A, B"*: give one of the listed names. An `AccessDenied` on the lookup means your profile cannot call `iam:GetPolicy` or `iam:ListPolicies`; use ARNs.

**"profile pattern … matches no host profile"**: The glob is matched against `aws configure list-profiles`. Check the spelling.

**"no policy rule matches profile … and policies.default is null"**: With `default: null`, every profile needs a rule.

**"… is or contains a home directory" / "… is inside one of .aws, .cactus, …"**: The workspace is mounted read-write into the container, so it cannot be your home directory, a folder above it (`/`, `/home`, `/mnt/c/Users/<you>`), or a folder under `~/.aws`, `~/.ssh`, `~/.cactus`, `~/.claude`, `~/.gnupg` or `~/.config`. Pick the project's own directory.

**"session … is already active on this workspace"**: Another Cactus process runs on that folder. `cactus stop <workspace>` ends it, or cleans up if the process is gone.

**The first start is slow**: The first session builds the tools image (a few minutes, about 1.8 GB); later sessions reuse it.

**"could not build the tools image"**: The build needs `awscli.amazonaws.com`, a GPG key server, `apt.releases.hashicorp.com` and, with `agent_cli`, `deb.nodesource.com` and npm. Build it by hand to see the error: `docker build -t cactus-devcontainer src/devcontainer-image/`. Behind a proxy, add your CA or an `HTTPS_PROXY` build argument to that Dockerfile.

**`docker: unknown command: docker buildx` in the Dev Containers log**: Harmless: the Dev Containers CLI falls back to the classic builder. Install `docker-buildx` to remove it.

**VS Code does not open**: The terminal prints the `code --folder-uri …` command to run; or open the folder and run **Dev Containers: Reopen in Container**.

**Cursor does not open, or opens a local window**: The `cursor` command must be on the `PATH`, and Cursor needs its Dev Containers extension (`cursor --install-extension anysphere.remote-containers`). On WSL Cursor also needs its WSL extension (`anysphere.remote-wsl`), which it offers the first time.

**Kiro: "Could not establish connection to cactus-…"**: Check, in this order: Open Remote - SSH is installed in Kiro (`kiro --install-extension jeanp413.open-remote-ssh`); `~/.ssh/config` (on WSL, the Windows one) starts with `Include cactus.conf`; the container runs (`docker ps --filter name=cactus-`). Kiro's log is in *Output → Remote - SSH*. The terminal that started the session prints the manual command.

**The Cursor window stays open after the session stops**: Close it. The *Cactus session window* extension closes it from inside the container, which needs Cursor's extension host to run (Cursor asks you to sign in to Cursor first); on WSL Cactus also closes a window whose title has the workspace name and "Container". Outside WSL the window can stay open (Cursor not signed in, so its extension host never started) and Cursor then tries to create the container again: it stays in the *Created* state, since the session is gone, and the next session's stop removes it (or `docker rm` it). Close the Cursor window before stopping ([Support status](agents-and-editors.md#support-status)).

**`'cursor' command not found` or `'kiro' command not found` on WSL right after installing the editor**: WSL reads the Windows `PATH` when it starts. Open a new WSL terminal (or `wsl --shutdown` from PowerShell), or open the editor with the command Cactus printed.

**Kiro attached, but the agent's panel is missing and the window stays open at stop**: Answer Kiro's prompt to trust the remote host. Until then Kiro starts no extension in the container: neither the agent's nor the one that closes the window at stop.

**Kiro's sign-in stays on "We will take you to your default web browser to sign in…" and no browser opens**: Kiro's AI runs in the container, and Kiro did not start it: the prompt about the remote host was answered **Don't Connect** or closed (Kiro's log says `User declined to trust remote authority`). Stop the session, start it again and answer **Trust and Connect**. A Kiro login on your machine is then picked up on its own ([Kiro's own AI](sign-in.md#kiros-own-ai)).

**Kiro: "Kiro sessions need the Dev Containers CLI"**: Install Node.js and `npm install -g @devcontainers/cli`.

**At start, VS Code, Cursor or Kiro reopens a session that has stopped, and fails with `network cactus-… not found`** (Kiro: *Could not establish connection to cactus-…*): The editor restores the windows open when it last quit, and that session's container and network are gone. Set `"window.restoreWindows": "none"` in the editor's user settings; where the file is on each platform, and how to remove the container the editor tried to create: [Keep the editor from reopening a finished session](platforms.md#keep-the-editor-from-reopening-a-finished-session). Start the session again with Cactus, not from the editor's recent list.

**`Ctrl+C` does not close the VS Code window**: The window is closed from inside the container by the *Cactus session window* extension of the tools image; a tools image built before it existed is rebuilt at the next start. With unsaved files VS Code asks first, and the container is removed two seconds later anyway. On WSL, Cactus also closes a window whose title has the workspace name and "Dev Container" (a custom `window.title` without them defeats that match).

## Inside the container

**No AWS credentials**: Is Cactus still running? On your machine, `ls ~/.cactus/sessions/<id>/aws/` must show a `.json` file per profile and `config`. If the container predates the session, run **Dev Containers: Rebuild Container**.

**`Unable to locate credentials`**: Name the profile (`--profile <name>` or `AWS_PROFILE`), or set `default_profile` in the configuration.

**`sudo` does not work**: By design. `pip install <package>` still works (it lands in `~/.local`), or add the tool to the image ([Container tools](container.md)).

**Claude Code asks to sign in again, or "Failed to refresh OAuth token"**: The login is stale. Sign in once more in any session; the new login is shared with every workspace. Check that the terminal running Cactus is alive: it keeps the copies in step.

**The Claude Code or Codex extension does not start, or is missing**: Check the Dev Containers extension on your machine (for Cursor, Cursor's own; for Kiro, Open Remote - SSH), then **Dev Containers: Rebuild Container**. In Cursor, an extension version on Cursor's marketplace can lag behind Microsoft's; in Kiro, extensions start only once you answered Kiro's prompt to trust the remote host. With two agents both extensions are installed: look in the editor's sidebar for both icons.

**"cactus: the host did not record this within 20 seconds, so it was not run"**: The agent's hook could not get the call recorded on your machine ([Chat journal](chat-journal.md#when-the-host-does-not-answer)). The session is stopping, or the terminal or Web UI that runs it is stuck or suspended (a terminal paused with `Ctrl+Z`, a laptop that slept). Resume it, or stop and start the session again.

**Codex: "sandbox error" or "bwrap: No permissions to create a new namespace"**: Codex's own sandbox cannot run in the container, and Cactus sets Codex to full access (the container is the sandbox). Choosing *Agent* (workspace-write) in the Codex panel is refused and falls back to read-only; choose *Agent (full access)*.

**Codex asks to sign in again**: Sign in once more in any Codex session (or `codex login --device-auth` with `agent_cli: true`); the login in `~/.cactus/codex-auth/` is shared with every workspace.

## Permission requests

**A request never gets an answer**: Requests are answered on the terminal that runs Cactus (or in the Web UI for sessions started there). A session started without a terminal denies every request. `cactus-perm wait` returns `pending` after 60 seconds; the agent runs it again.

**`cactus-perm: /run/cactus/requests is not writable`**: The session was started with `ask_access: false`. Stop it and start again with requests on.

**"the credentials issued before … could not be revoked"**: Your permission set lacks `iam:PutRolePolicy` on the Cactus role ([Permissions](aws-setup.md#permissions)). The change applies to new credentials; the old ones stay valid until they expire.

## Network and git

**`403` from the proxy, "not on this session's allowlist"**: The session runs with `egress: allowlist`. Add the host to `egress.allow` if the task needs it ([Network access](egress.md)).

**"egress allowlist: cannot create the internal network"**: Docker is not reachable, or a container of an earlier session is still attached to the workspace's network: `cactus stop <workspace>`, then start again.

**VS Code extensions fail to install with the allowlist**: Add the host in the error to `egress.allow`, or install the extension through `extensions` so it is part of the container setup.

**"git token file … is readable by others"**: `chmod 600 <file>`.

**`git push` fails with "Authentication failed"**: The repository is not in the host's `remotes` (git prints why), or the token lacks the permission. Check the start line `Git: … HTTPS tokens for …`.

**`git config` fails in the container**: By design: the session's git configuration and the workspace repository's `.git/config` are read-only ([Git security](git.md)).

## Reports and monitoring

**A report shows 0 write events**: CloudTrail usually delivers within about 5 minutes and can take longer; run the report again later. Check that your profile can call `cloudtrail:LookupEvents`; failures are printed as warnings.

**"Analysis failed: no Claude login to run the analysis with"**: the session had Claude Code, or no agent at all (the editor's own AI) with a configuration whose `agent` is Claude Code or not set, and no session has signed in to Claude Code yet. Sign in to Claude Code once in a session, create `~/.cactus/analyzer-token`, or run the analyses on Amazon Nova with `analysis.engine: bedrock` ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

**"Analysis failed: no Codex login to run the analysis with"**: the engine is `codex` (Codex was the only agent, or the file says so), and no session has signed in to Codex yet. Sign in to Codex once inside a session, or choose another engine with `analysis.engine`.

**"Analysis failed … OAuth access token has been revoked"**: The shared login is stale: sign in again inside a session, or use a token in `~/.cactus/analyzer-token`. Then generate the report again.

**"Analysis failed: docker build failed"**: The analysis image needs `node:22-bookworm-slim` and the Claude Code package from npm: `docker build -t cactus-analyzer src/sandbox/`.

**"Monitoring: this window could not be checked"**: The next window tries again, and the final report covers the session in full.

## Web UI

**`cactus-ui: command not found`**: Run `pip install -e '.[ui]'` again from the repository root.

**The browser shows JSON with `"web_ui": "not built"`**: Build the Web UI: `cd ui/web && npm install && npm run build`, then reload.

**"This Web UI build is older than the Cactus server", or options described here are missing from the Web UI (the coding agents, the editor)**: The page was built before your last update of Cactus. Rebuild it: `cd ui/web && npm install && npm run build`, then reload the page; the server needs no restart. The VS Code extension is packaged separately: reinstall it too ([Web UI and VS Code](ui.md#updating)).

**The server does not answer**: `cactus-ui --status`, the log in `~/.cactus/api.log`, then `cactus-ui --stop; cactus-ui`.

**Port already in use**: `cactus-ui --port 9000`.

**The desktop shortcut does nothing (WSL)**: Recreate it from the active virtual environment: `cactus-ui --create-shortcut`. When the server cannot start, the shortcut's console window stays open (minimized, in the taskbar) with the end of `~/.cactus/api.log`.

**The desktop shortcut does nothing (Windows)**: It runs the Python of the virtual environment it was created from. Activate that environment and run `cactus-ui --create-shortcut`; if the server still does not start, the reason is at the end of `~/.cactus/api.log`.

**`No module named 'cactus'` in `~/.cactus/api.log`**: The package is not installed in that virtual environment, or was installed before the code moved to `src/`: run `pip install -e '.[ui]'` again from the repository root.

**The browser does not open (WSL)**: Install `wslu` (`sudo apt install wslu`), or open the address `cactus-ui --url` prints yourself.

**The Web UI says "Open Cactus from its shortcut"**: This browser was never signed in, its storage was cleared, or the server was restarted since (every start makes a new token). Open it from the desktop shortcut, `cactus-ui`, or **Cactus: Open Web UI** in VS Code; in another browser, paste the address `cactus-ui --url` prints (it works once, for five minutes).

**"Could not revoke" on a monitor alert**: Sessions started from a terminal are revoked there: the terminal asks when the alert arrives.
