# Cactus UI: installation and use

How to install and use the graphical front ends of Cactus: the **Web UI** (a
local page served by a small API) and the **VS Code extension**. Both talk to
the same API, which runs the same code as the terminal command.

## Requirements

- Python 3.10+ and pip
- Docker (for the sessions)
- The AWS CLI configured with profiles (`~/.aws/config`)
- Node.js and npm, only to build the Web UI (any recent Node) and the
  extension package (Node >= 20)

## Installation

### 1. Install the package with the UI dependencies

From the repository root (an editable install, recommended while developing):

```bash
pip install -e '.[ui]'
```

> If `cactus` was installed earlier (for example with `pip install -e .`), run
> the command above again anyway. `pip install cactus[ui]` does not work: the
> package is not on PyPI and, when the same version is already installed, pip
> answers "Requirement already satisfied" without registering the `ui` extra or
> the `cactus-ui` script.

### 2. Build the Web UI

Without a build, `http://127.0.0.1:8420` shows only a JSON page with the API
links (the API itself works, for example for the VS Code extension). To get the
interface in the browser:

```bash
cd ui/web
npm install
npm run build
```

The server detects the build on the next request: no restart, just reload the
page.

### 3. First start (creates the desktop shortcut)

```bash
cactus-ui
```

The first start creates a launcher with the Cactus icon:

- **WSL**: `Cactus UI.lnk` on the Windows Desktop (made through PowerShell, no
  extra dependency). It points to `%LOCALAPPDATA%\cactus\cactus-ui.bat`, which
  starts the launcher in the current distro with the Python of the virtualenv
  the package is installed in; the icon is copied next to it. If PowerShell is
  not reachable, a plain `cactus-ui.bat` goes on the Desktop instead (no icon).
- **Linux**: `~/.local/share/applications/cactus-ui.desktop` with `Icon=` pointing
  to the PNG in the package (`api/assets/cactus.png`).
- **macOS**: the script `~/Applications/cactus-ui` (no icon: that would need an
  `.app` bundle).
- **Native Windows**: `Cactus UI.lnk` (or a `.bat`) on the Desktop.

From then on the shortcut is all you need: it starts the API in the background
if it is not running and opens the browser on `http://127.0.0.1:8420`.

## Use

### From the shortcut

Double-click the shortcut. The browser opens on `http://127.0.0.1:8420`.

### From a terminal (optional)

```bash
cactus-ui                    # start in the background and open the browser
cactus-ui --no-browser       # API only
cactus-ui --port 9000        # another port
cactus-ui --foreground       # in the foreground, for debugging
cactus-ui --status           # is the server running?
cactus-ui --stop             # stop the server (every running session is stopped too)
cactus-ui --create-shortcut  # (re)create the desktop shortcut
```

## The Web UI

The sidebar has five pages: **Sessions**, **Permissions**, **Reports**,
**Settings** and **Documentation**; the connection status and a theme switch (light/dark,
following the OS until you choose) are at the bottom.

### Sessions

**Start a session** is the terminal's `cactus start` as a form:

| In the form | On the terminal |
|---|---|
| Workspace directory (a path picker and the recent workspaces). A directory that does not exist is created **after a confirmation dialog** | `<workspace>`, `--yes` |
| AWS profiles: one search bar that expands into the host profiles (the chevron), with **Select all** as the first row (all of them, or all matching the search; click again to deselect). A glob typed in the same bar (`dev-*`) is added as a pattern. The selected profiles are listed under the bar, each with its session policy and a remove button; **Clear** empties the selection. Nothing selected means the config's profiles | `-p PROFILE` |
| Session policy per profile: the first choice is what the config gives that profile (resolved from `policies.rules` / `policies.default`), then the common read-only, development and admin managed policies by name, then *Custom* (names or ARNs) | `-p PROFILE=POLICY` |
| *Advanced* (folded by default): IAM role for every profile; region; permission requests on/off | `--role`, `--region`, `--ask-access` |
| *Advanced*: the **escalation guard** slider for this session's policy: off (grey) → low (yellow) → medium (orange) → high (red), with what each level costs of the 2048-character inline policy (at most 256 / 512 / 1024) | `--escalation-guard` |
| *Advanced*: **extensions** and **tools** as chips, with the built-in ones (`anthropic.claude-code`; `aws-cli`, `terraform`) and the config's shown locked; add more for this session | `--extension`, `--tool` |
| *Advanced*: inline policy file for every profile (and, per selected profile, an inline file and a role). Next to *Browse…*, the `{ }` button opens an editor to **paste a policy document**: it is validated, saved under `~/.cactus/policies/`, and its path is used | `--policy-file [PROFILE=]PATH`, `--role PROFILE=ROLE` |
| **Configuration**: the main config alone or an organization's file laid over it, preselected with the one chosen in Settings (shown only when organization files exist) | `--org` |
| *Advanced*: config file | `--config` |
| *Advanced*, last: the **equivalent command** | — |

VS Code is always opened in the container (there is no `--no-ide` in the UI).
Below the form: the active sessions, then **Recent**: the latest run of each
workspace + permissions combination, up to 10 (the Reports page still lists
every session). Each card shows its permissions as `profile = Policy` chips
(*no AWS access* for `--no-aws`); the detail of a session repeats them with the
profiles, the credential expiry countdown, git findings, *Stop* and *Start again*.
The VS Code extension's Sessions view lists the same sessions, with the
permissions as each item's description.

### Permission requests (`cactus-perm`)

- Desktop notification and a badge on *Permissions* in real time (WebSocket,
  recounted on load)
- Reason, expected calls, the complete statements and the tool's warnings
- The same answers as the terminal: **Approve** (`y`), **Always** (`a`, saved for
  the workspace), **Edit** (`e`: edit the statements' JSON in the browser, then
  approve/always), **Deny** (`n`)
- Every answer goes through the terminal's code path: logged to
  `permission-requests.jsonl`, the diff of an edit is told to the agent
- Below the pending requests, **Granted to running sessions**: per session, what
  it was granted on top of its policies (this session's approvals and the
  grants saved for the workspace). The trash icon takes one back; **Remove all
  additional permissions** takes them all back; **Revoke AWS session** removes
  the session's AWS access while its container keeps running. Each also revokes
  the credentials issued before, in AWS (see the README, *Taking permissions
  back*); a revocation AWS refuses is shown as a warning

### Reports

- Generate the report of a session at a **level**: `critical` (default),
  `medium`, `low` (read events too) or `off` (evidence and deterministic
  findings only, the terminal's `--no-analysis`). The list refreshes on its own
  when the report is ready
- The report is rendered from its Markdown (tables, deterministic findings, the
  Claude analysis)

### Settings

- The selector at the top picks the file: the main config
  (`~/.cactus/cactus.yaml`) or an organization's file (`~/.cactus/orgs/<name>.yaml`,
  laid over the main config, sections merged key by key), or creates a new
  organization. It also deletes an organization file and marks the one **used by
  new sessions** (also by `cactus start` / `cactus report` without `--org`)
- The same form edits either file: every key (`profiles`, `role_name`, `roles`,
  `region`, `default_profile`, `policies` default/rules, `escalation_guard`,
  `ask_access`, `editor`, the Access Analyzer checks, `analysis.*`, the logging
  account with Athena and the Bedrock cross-check, `extensions`, `tools`,
  `claude_cli`, `debug_renewal_seconds`, `orgs_dir`), plus a **Raw YAML** tab
- `escalation_guard` is the same slider as the session form: it sets the
  **default for the session policy** only. The
  deployed role's level (`EscalationGuardLevel`) is decided when the
  CloudFormation template is deployed and is not a config setting
- `extensions` and `tools` are chip lists with the built-in entries shown locked
- An empty field means the key is absent from the file: the value that applies
  is shown as the placeholder (the main config's for an organization, else the
  default). Booleans are plain true/false selects showing the value that applies
- The file is validated exactly as it is on start before it is written (unknown
  keys or invalid values → error, file untouched)

### Documentation

The repository's documentation (the README, this file, the setup and security
guides, extending, the UI architecture), served by the API from the checkout
and rendered in the page, with the links between the documents working.

## VS Code extension

### 1. Build the `.vsix` package

The `.vsix` is not in the repository: it is generated from the sources. This
needs **Node >= 20** (`vsce` does not run on Node 18; with nvm: `nvm install 20`
or `nvm use 22`).

```bash
node --version           # must be >= 20
cd ui/vscode-extension
npm install              # also installs @vscode/vsce
npm run package          # compiles (dist/) and writes cactus-<version>.vsix in the folder
```

If `npm run package` ends with `vsce: not found`, `npm install` was not run
again after `@vscode/vsce` was added to the devDependencies. If it ends with
`ReferenceError: File is not defined`, Node is too old.

### 2. Install it in VS Code

1. Open VS Code
2. `Ctrl+Shift+P` → "Extensions: Install from VSIX..."
3. Choose `ui/vscode-extension/cactus-<version>.vsix` (from Windows with the
   repository in WSL: `\\wsl.localhost\<distro>\home\<user>\...`)

Or from a terminal:

```bash
code --install-extension ui/vscode-extension/cactus-*.vsix
```

For development without packaging: `npm run compile` (or `npm run watch`), then
open `ui/vscode-extension` in VS Code and press F5 (Extension Development Host).

### Use

The extension talks to the API (`cactus.apiUrl`, default
`http://127.0.0.1:8420`); when the server is not running, `Cactus: Start API
Server` starts it in a terminal.

With VS Code on Windows and the server in WSL (a folder opened as
`\\wsl.localhost\<distro>\...`, without Remote-WSL) the paths chosen in the
dialogs are translated for the server: `\\wsl.localhost\<distro>\home\x` →
`/home/x`, `C:\x` → `/mnt/c/x`. The extension decides from the `platform` field
of `/api/health`: if you get "Workspace must be an absolute path" from a server
started before this version, restart it (`cactus-ui --stop && cactus-ui`).

Views in the sidebar:

- **Sessions**: a two-step start — profiles (a multi-select over `~/.aws`; a
  glob typed in the search box, e.g. `dev-*`, appears as a pattern entry to
  tick, or just press Enter) and policy (from config / ReadOnlyAccess /
  PowerUserAccess / custom, for all or per profile) — then **Start** (workspace
  = the open folder, the rest from the config, no confirmation) or
  **Customize…** (workspace from a dialog or the recent ones, role, region,
  ask-access, VS Code, inline policy and config file). Stop, details. The `…`
  menu: Settings (Web UI), Edit Config File, Start/Stop API Server
- **Permission Requests**: click → choose Approve / Always / Edit / Deny; inline
  actions ✓ ✎ ✕; details in a Markdown document. The native notifications offer
  "Answer…"
- **Reports**: generate (with a level, with/without analysis) and view (Markdown
  + preview)

Commands (`Ctrl+Shift+P`, category *Cactus*): Start New Session…, Stop Session,
Answer Permission Request…, Approve / Approve Always / Edit Statements and
Approve… / Deny Permission, Generate Report…, View Report, Open Web UI, Open
Settings (Web UI), Edit Config File, Start/Stop API Server, Refresh.

The full Settings page is the Web UI's (linked from the extension); from VS Code
the config file opens directly in the editor.

## API endpoints

The REST API is documented at `http://127.0.0.1:8420/api/docs` (Swagger UI).

| Method | Endpoint | Description |
|---|---|---|
| GET | `/api/health` | Health check (with the server's `platform`) |
| GET | `/api/sessions` | List sessions |
| POST | `/api/sessions` | Start a session |
| GET | `/api/sessions/{id}` | Session details |
| DELETE | `/api/sessions/{id}` | Stop a session |
| GET | `/api/sessions/{id}/permissions` | Pending requests |
| POST | `/api/sessions/{id}/permissions/{req_id}` | Answer a request |
| GET | `/api/reports` | List reports |
| GET | `/api/reports/{id}` | Report content |
| POST | `/api/reports/{id}?level=&no_analysis=` | Generate a report |
| GET / PUT | `/api/config` | Effective configuration / write the file (mapping) |
| GET / PUT | `/api/config/file` | The YAML file as text |
| GET | `/api/config/profiles` | Host profiles from `~/.aws` |
| POST | `/api/config/policy-files` | Save a pasted policy document under `~/.cactus/policies` |
| GET | `/api/fs/list?path=&files=` | Directory listing (for the pickers) |
| GET | `/api/fs/stat?path=` | Whether a path exists (the create-workspace confirmation) |
| GET | `/api/workspaces` | Workspaces of recent sessions |
| GET | `/api/documentation[/{name}]` | The documentation pages as Markdown |

`POST /api/sessions` takes the terminal's options with the same syntax:
`permissions` (`PROFILE[=POLICY]`), `policy_files` (`[PROFILE=]PATH`), `roles`
(`[PROFILE=]ROLE`), `region`, `ask_access`, `escalation_guard`, `extensions`,
`tools`, `create_workspace`, `config_path` (and `launch_ide`, which the Web UI
always leaves on).

### WebSocket

Connection: `ws://127.0.0.1:8420/api/ws`

Events:

- `session_started`, `session_stopped`, `session_error`
- `permission_request`, `permission_responded`
- `credentials_renewed`, `credentials_expiring`

## Troubleshooting

### `cactus-ui: command not found`

The package is installed with old metadata (without the `ui` extra and the
script). Reinstall from the repository root with the virtualenv active:

```bash
pip install -e '.[ui]'
```

Check that the script exists:

```bash
ls venv/bin | grep cactus-ui
```

### The server does not answer

```bash
cactus-ui --status          # state
cat ~/.cactus/api.log       # log
cactus-ui --stop; cactus-ui # restart
```

### The desktop shortcut does nothing (WSL)

Check that the `.bat` (`%LOCALAPPDATA%\cactus\cactus-ui.bat`, or `cactus-ui.bat`
on the Desktop in the fallback layout) names the right distro and the Python of
the virtualenv the package is installed in:

```batch
@echo off
wsl.exe -d Ubuntu-24.04 /home/<user>/cactus/venv/bin/python -m api.launcher --port 8420
```

The distro name must be **unquoted**: run from a batch file, `wsl.exe -d
"Ubuntu-24.04"` fails with `WSL_E_DISTRO_NOT_FOUND`. A `.bat` written by an
earlier version has the quotes: regenerate it with `cactus-ui --create-shortcut`
from the active virtualenv.

### The browser does not open (WSL)

The launcher uses `wslview` when present, else `cmd.exe /c start`. If neither
works, open `http://127.0.0.1:8420` by hand; to install `wslview`:
`sudo apt install wslu`.

### The report says "Analysis failed … OAuth access token has been revoked" (or "was logged out")

The sandboxed analysis uses the shared Claude login
(`~/.cactus/claude-auth/.credentials.json`), the same one the containers use. If
the token was revoked (a new login elsewhere, a consumed refresh token) the
analysis cannot run. Two fixes:

1. Log in again **inside a container**: start a session, open VS Code in the
   container and run `/login` in Claude Code. The new login is copied to the
   shared file and reused by every workspace and by the report.
2. Or use a token dedicated to the analysis: `claude setup-token` (or an
   Anthropic API key) in `~/.cactus/analyzer-token`, `chmod 600`.

Then regenerate the report (*Regenerate* on the Reports page, or
`cactus report <id>`). If the shared file was emptied by a logout, the tool no
longer propagates it to the workspace copies: a valid login in a workspace copy
is restored automatically.

### Port already in use

```bash
cactus-ui --port 9000   # another port
lsof -i :8420           # or find what holds it
```

### The browser shows a JSON with `"web_ui": "not built"`

The API works but the React UI is not built (or the build failed):

```bash
cd ui/web
npm install
npm run build
ls dist/index.html   # must exist
```

Then reload the page.

## Security notes

- The API listens on `127.0.0.1` only (not reachable from the network)
- A `Host` header other than localhost → 400 (DNS-rebinding protection)
- POST/PUT/DELETE requests and WebSocket connections with a non-localhost
  `Origin` are refused (an external web page can neither approve permissions
  nor read the requests). Clients without an `Origin` (curl, the VS Code
  extension) are the user's own local processes and are accepted, like the
  terminal
- AWS credentials are never exposed through the API
- Permission requests need an explicit user action and go through the
  terminal's code path (validation, log in `permission-requests.jsonl`,
  rollback if AssumeRole fails)
- `cactus-ui --stop` only signals a process that really is the server (the pid
  file is not followed blindly)
- When the server shuts down every active session is closed: credential files
  deleted, containers stopped
- The backend runs on the host, not in the sandbox container

## Development workflow

After modifying the source code, follow these steps to apply changes and test:

### Python backend changes (src/cactus/, api/)

1. **Reinstall the package** (if you added dependencies or changed entry points):
   ```bash
   pip install -e '.[ui]'
   ```

2. **Restart the API server**:
   ```bash
   cactus-ui --stop
   cactus-ui --no-browser
   ```

3. **Verify the server is running**:
   ```bash
   curl http://127.0.0.1:8420/api/health
   # Should return: {"status":"ok","version":"...","sessions_active":0,"platform":"linux"}
   ```

### Web UI changes (ui/web/src/)

1. **Rebuild the frontend**:
   ```bash
   cd ui/web
   npm run build
   ```
   
   If TypeScript errors occur, fix them and rebuild. Common issues:
   - Type mismatches: check `types.ts` for the correct interface definitions
   - Missing props: add them to the component's props interface

2. **Hard reload the browser** (`Ctrl+Shift+R` or `Cmd+Shift+R`) to bypass cache.
   If changes still don't appear:
   ```bash
   # Clear the build and rebuild
   rm -rf ui/web/dist
   npm run build
   ```

3. **For development with hot reload** (optional):
   ```bash
   cd ui/web
   npm run dev
   # Opens on http://localhost:5173 with hot module replacement
   # API calls are proxied to http://127.0.0.1:8420
   ```

### VS Code extension changes (ui/vscode-extension/src/)

1. **Rebuild the extension**:
   ```bash
   cd ui/vscode-extension
   npm run compile
   ```

2. **Package and reinstall** (for testing in VS Code):
   ```bash
   npm run package
   code --install-extension cactus-*.vsix --force
   ```

3. **Reload VS Code** (`Ctrl+Shift+P` → "Developer: Reload Window")

### Quick restart script

For a complete restart after any changes:

```bash
# From the repository root
cd ui/web && npm run build && cd ../..
pip install -e '.[ui]'
cactus-ui --stop 2>/dev/null
cactus-ui --no-browser
echo "Server restarted. Hard reload the browser (Ctrl+Shift+R)"
```

### Verifying changes

After restart, verify your changes work:

1. **Check the API health**: `curl http://127.0.0.1:8420/api/health`
2. **Open the Web UI**: http://127.0.0.1:8420 (hard reload if needed)
3. **Check browser console** (F12) for JavaScript errors
4. **Check the server log**: `cat ~/.cactus/api.log`
