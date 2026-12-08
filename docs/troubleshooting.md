# Troubleshooting

Symptoms and fixes, by where they show up. Not here? Open an issue.

## Container engine and platform

First, `docker version` must show a client and a server ([Checking the engine](platforms.md#checking-the-engine)).

- **`permission denied while trying to connect to the Docker daemon socket`** (Linux, WSL): `sudo usermod -aG docker $USER`, then sign out and in (on WSL, `wsl --shutdown`).
- **`native Windows is not supported`**: install and run Cactus inside WSL ([Windows](platforms.md#windows)).
- **VS Code: "An error occurred setting up the container"** (Windows), log shows `Copy ...\.ssh\known_hosts` `Aborted`: `%USERPROFILE%\.ssh\known_hosts` is empty; delete it or add a host.
- **`failed to connect to the docker API at unix:///var/run/docker.sock`** (macOS): `colima start --vm-type vz --mount-type virtiofs`. In VS Code's log with colima running: wrong Docker context; start the session with Cactus.

## Starting a session

- **"your AWS SSO session has expired"** or **"AWS SSO login for ... ends in N min"**: run the `aws sso login --profile <name>` it names, or **Sign in** in the Web UI's banner: it opens the approval page and shows the code to confirm there. A running session renews within 30 seconds, and the reminder leaves the banner on its own. Cactus resolves a profile as the `aws` CLI does, the role credentials it cached in `~/.aws/cli/cache` included: while `aws` still works, so does Cactus.
- **"sts:GetScopedCredentials was refused"**: your permission set, or an SCP, does not allow it ([Setting up AWS](aws-setup.md)).
- **"it resolves to long-term or non-expiring credentials"**: `auth.agent_profile` or `analysis.profile` holds access keys, or a profile gives a session token with no expiration; use an SSO, role (`role_arn`) or `credential_process` profile whose credentials expire. A *session* profile with an IAM user's keys works ([Your permissions](aws-setup.md#your-permissions)).
- **"the host profile's credentials expire in N s"**: run the `aws sso login` for that profile; scoped credentials never outlive yours.
- **"the session policy is N characters; GetScopedCredentials takes 2048"**: the named policies, the inline file and the grants together are too long. Use `readonly` instead of AWS's large read-only policies, or a shorter policy of your own ([Session policies](session-policies.md)).
- **"managed policy 'X' is neither an AWS managed policy nor a customer managed policy…"**: check the spelling, or use the ARN. *"is ambiguous: A, B"*: give one name. `AccessDenied` on the lookup: your profile lacks `iam:GetPolicy` or `iam:ListPolicies`; use ARNs.
- **"profile pattern … matches no host profile"**: compare with `aws configure list-profiles`.
- **"no policy rule matches profile … and policies.default is null"**: with `default: null`, every profile needs a rule.
- **"… is or contains a home directory" / "… is inside one of .aws, .cactus, …"**: the workspace cannot be your home, a folder above it (`/`, `/home`, `/mnt/c/Users/<you>`), or under `~/.aws`, `~/.ssh`, `~/.cactus`, `~/.claude`, `~/.gnupg` or `~/.config`.
- **"session … is already active on this workspace"**: `cactus stop <workspace>` ends it, or cleans up if its process is gone.
- **"session … is running on …, which contains this workspace"** (or *is inside this workspace*): nested workspaces never run together ([Several sessions at once](cli.md#several-sessions-at-once)). Stop the other, or use a separate clone.
- **The first start is slow**: it builds the tools image once (a few minutes, about 1.8 GB).
- **"Could not build the tools image"**: its first build needs `awscli.amazonaws.com`, a GPG key server, `apt.releases.hashicorp.com` (with `agent_cli`, `deb.nodesource.com` and npm). Error: `docker build -t cactus-devcontainer src/devcontainer-image/`. Behind a proxy that inspects TLS, see below.
- **"could not rebuild the tools image … starts from the one built before"**: a new version of Cactus changed the image and the rebuild found no network; the session runs on the older image, and the next start tries again.
- **`curl: (60) SSL certificate problem: unable to get local issuer certificate`**, `self-signed certificate in certificate chain` (npm, pip, the AWS CLI): a company proxy that inspects TLS (Zscaler, Netskope…) signs HTTPS with its own CA, which a container does not know. Save that CA (on Windows: *certmgr.msc › Trusted Root Certification Authorities*, export the company's root as *Base-64 encoded X.509*) as `~/.cactus/ca-certificates.pem` (several in one file are fine): the next start rebuilds the tools image and the analysis sandboxes with it. Cactus itself, on your machine, uses your own settings: if `cactus` cannot reach AWS, set `AWS_CA_BUNDLE` to that file.
- **`docker: unknown command: docker buildx`** in the Dev Containers log: harmless (`docker-buildx` removes it).
- **VS Code does not open** (Web UI: *VS Code did not open on the session*): run the `code --folder-uri …` command the message gives (with Dev Containers, open the folder and run **Dev Containers: Reopen in Container**).
- **`code` fails with `…/.vscode-server/…/node: not found`**: the `PATH` still starts with the `code` of a closed or half-updated VS Code window. Use a new terminal, or VS Code's own command (on WSL, `"/mnt/c/Users/<you>/AppData/Local/Programs/Microsoft VS Code/bin/code"`). Cactus itself skips such a `code`.
- **Cursor does not open, or opens a local window**: `cursor` on the `PATH`, with `anysphere.remote-ssh` (with Dev Containers, `anysphere.remote-containers`; on WSL, also `anysphere.remote-wsl`).
- **`'cursor'` or `'kiro' command not found` on WSL** right after installing: open a new WSL terminal (or `wsl --shutdown`), or use the command Cactus printed.
- **"Could not establish connection to cactus-…"** (over SSH): check (1) the editor's SSH extension (`./install.sh --check --ide <editor>`; Kiro: Open Remote - SSH 0.4.0 or later); (2) `~/.ssh/config` starts with `Include cactus.conf` (on WSL, the Windows file); (3) the container runs (`docker ps --filter name=cactus-`); (4) `ssh cactus-<hash> true` works from the editor's side. Log: *Output › Remote - SSH*.
- **"sessions that attach over SSH need the Dev Containers CLI"**: install Node.js, then `npm install -g @devcontainers/cli`.
- **The Dev Containers CLI fails as the session starts** (`SyntaxError`, `Unexpected token`): Node.js is older than 18 (Ubuntu 22.04's is 12; `node --version`). Install Node.js 22 from [nodejs.org](https://nodejs.org) or NodeSource, then start again.
- **"cannot read the version of … on this machine"**: the editor's command gave no version and commit. On WSL Cactus reads them from the Windows install (its `resources/app/product.json`), so no WSL server is installed first; check that `<editor> --version` answers, or reinstall the editor.
- **"Installing the … server failed"**: the container downloads the server for the editor's exact version; with the allowlist its hosts are built in. Behind a proxy, check `egress.upstream`. Updating the editor during a session needs a new start.
- **Kiro attached, but no agent panel, the window stays open at stop, or Kiro's sign-in hangs on "We will take you to your default web browser…"** (log: `User declined to trust remote authority`): start again and answer **Trust and Connect** ([Over SSH](agents-and-editors.md#over-ssh)).
- **The editor reopens a stopped session: `network cactus-… not found`** (Kiro: *Could not establish connection*): set `"window.restoreWindows": "none"` ([how](platforms.md#keep-the-editor-from-reopening-a-finished-session)).
- **The Cursor window stays open after stop**: close it ([The window at stop](agents-and-editors.md#the-window-at-stop)).
- **`Ctrl+C` does not close the VS Code window**: with unsaved files it asks first (the container goes two seconds later). On WSL, a custom `window.title` can prevent it: Cactus looks for the workspace name and "SSH:" (with Dev Containers, "Dev Container").

## Inside the container

- **No AWS credentials**: is Cactus running? `~/.cactus/sessions/<id>/aws/` must hold a `.json` per profile and `config`. Container older than the session: stop and start again (with Dev Containers, **Dev Containers: Rebuild Container**).
- **`Unable to locate credentials`**: name the profile (`--profile <name>`, `AWS_PROFILE`), or set `default_profile`.
- **`sudo` does not work**: by design. `pip install <package>` installs into `~/.local`; or add the tool to the image ([Agent tools](container.md)).
- **Claude Code or Codex asks to sign in again, or "Failed to refresh OAuth token"**: sign in again in any session (or `codex login --device-auth` with `agent_cli`); workspaces share the login. Keep Cactus's terminal running: it syncs the copies.
- **The Claude Code or Codex extension is missing or does not start**: check the attach extension (`./install.sh --check --ide <editor>`), then start again (with Dev Containers, rebuild the container). Cursor's marketplace can lag behind; Kiro needs **Trust and Connect**.
- **Codex: "sandbox error" or "bwrap: No permissions to create a new namespace"**: choose *Agent (full access)*; *Agent* (workspace-write) falls back to read-only ([Codex](agents-and-editors.md#codex)).
- **"cactus: the host did not record this within 20 seconds, so it was not run"**: the session's process on your machine is not answering ([why](reports.md#when-the-host-does-not-answer)): it is stopping, paused (`Ctrl+Z`, a laptop that slept) or gone. Closing the browser does not stop it (reopen the page). If `cactus-ui --status` finds no server, `~/.cactus/api.log` may say why. On WSL, background processes can stop once no WSL terminal or window is open ([microsoft/WSL#13291](https://github.com/microsoft/WSL/issues/13291)): keep one open. The next `cactus-ui` start, or `cactus stop <workspace>`, ends the session; then start again.

## Permission requests

- **A request never gets an answer**: answer on Cactus's terminal, or in the Web UI for its sessions (no terminal: all denied). `cactus-perm wait` returns `pending` after 60 seconds, and the agent runs it again.
- **`cactus-perm: /run/cactus/requests is not writable`**: the session has `ask_access: false`; start again with requests on.
- **"GetScopedCredentials with the new policy failed … keeps its previous policy"**: usually the policy grew past 2,048 characters, or your credentials ended (sign in again). Nothing changed; answer again once fixed.

## Network and git

- **`403` from the proxy, "not on this session's allowlist"**: if the task needs the host, add it to `egress.allow` ([Network access](egress.md)).
- **"egress allowlist: cannot create the internal network"**: Docker is unreachable, or an earlier session's container still uses the network. `cactus stop <workspace>`, then start again.
- **"could not create a Docker network: the container uses Docker's default bridge"**: other containers there, other sessions' included, can reach this one. Stop it; if `docker network ls` shows Docker ran out of address pools, `docker network prune`; start again.
- **"session … can push to the same repositories"**: a warning: another session holds a token for them, and what one pushes the other can fetch and run with its AWS access ([Several sessions at once](cli.md#several-sessions-at-once)).
- **VS Code extensions fail to install with the allowlist**: add the host from the error to `egress.allow`, or list the extension in `extensions`.
- **"git token file … is readable by others"**: `chmod 600 <file>`.
- **`git push`: "Authentication failed"**: the repository is not in the host's `remotes` (git says so), or the token lacks the permission. Check the start line `Git: … HTTPS tokens for …`.
- **`git config` fails in the container**: by design; the session's git configuration and `.git/config` are read-only ([Git security](git.md)).

## Reports and monitoring

Which login an analysis needs: [Which model runs the analyses](reports.md#which-model-runs-the-analyses).

- **A report shows 0 write events**: CloudTrail takes about 5 minutes (up to 15); scan again later. Your profile needs `cloudtrail:LookupEvents` (failures show as warnings).
- **"Analysis failed: no Claude login to run the analysis with"**: sign in to Claude Code once in a session, create `~/.cactus/analyzer-token`, or use Nova (`analysis.engine: bedrock`).
- **"Analysis failed: no Codex login to run the analysis with"**: sign in to Codex once in a session, or choose another `analysis.engine`.
- **"Analysis failed … OAuth access token has been revoked"**: sign in again in a session, or use `~/.cactus/analyzer-token`; then scan again.
- **"Analysis failed: docker build failed"**: it needs `node:22-bookworm-slim` and Claude Code from npm. Error: `docker build -t cactus-analyzer src/sandbox/`.
- **"Monitoring: this window could not be checked"**: nothing to do; the next window retries, the final report covers everything.

## Web UI

- **`cactus-ui: command not found`**, or **`No module named 'cactus'`** in `~/.cactus/api.log`: run `venv/bin/pip install -e '.[ui]'` again from the repository root, and check `cactus-ui` is linked onto your `PATH` ([Install Cactus](getting-started.md#step-1-install-cactus)).
- **JSON with `"web_ui": "not built"`**, or **"This Web UI build is older than the Cactus server"** (options missing): `cd ui/web && npm install && npm run build`, reload, and reinstall the VS Code extension ([Updating](ui.md#updating)).
- **The server does not answer**: `cactus-ui --status`, `~/.cactus/api.log`, then `cactus-ui --stop; cactus-ui`.
- **A container still runs after `cactus-ui --stop`**: `~/.cactus/api.log` names sessions not stopped within 45 seconds ("Sessions still stopping"). Restarting the server ends them, as does `cactus stop <workspace>`.
- **Port already in use**: `cactus-ui --port 9000` (and `--ui-port` if you fixed the page's).
- **The desktop shortcut does nothing (WSL)**: rerun `cactus-ui --create-shortcut` from Cactus's virtual environment; then see `~/.cactus/api.log` and the shortcut's minimized console.
- **The browser does not open (WSL)**: `sudo apt install wslu`, or open the address `cactus-ui --url` prints.
- **"Open Cactus from its shortcut"**: use the shortcut, `cactus-ui` or **Cactus: Open Web UI** in VS Code; in another browser, the address `cactus-ui --url` prints (valid once, five minutes).
- **"Could not revoke" on a monitor alert**: revoke on the terminal that started the session; it asks when the alert arrives.
