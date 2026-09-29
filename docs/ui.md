# Web UI and VS Code extension

The Web UI and the VS Code extension are graphical front ends to the same code as the `cactus` command: start sessions, answer permission requests, read reports and edit the settings. Both talk to a small local API that listens on `127.0.0.1` only.

**Topics**

- [Installing](#installing)
- [Starting the Web UI](#starting-the-web-ui)
- [Using the Web UI](#using-the-web-ui)
- [The VS Code extension](#the-vs-code-extension)
- [Updating](#updating)
- [How it works](#how-it-works)

## Installing

Prerequisites: Cactus's own [prerequisites](getting-started.md#prerequisites), and Node.js with npm (Node 20 or later for the extension package). From the repository root:

```bash
pip install -e '.[ui]'                    # even if Cactus is installed: it registers `cactus-ui`
(cd ui/web && npm install && npm run build)
```

Without the build, the Web UI's address shows only a JSON page with the API links.

## Starting the Web UI

```bash
cactus-ui
```

It starts the server in the background if needed and opens the browser, signed in. The first start also creates a desktop shortcut that does the same (a Windows shortcut on WSL and Windows, an application entry on Linux, a `Cactus UI` app in `~/Applications` on macOS). The API is on `127.0.0.1:8420`, but the Web UI's port changes at every start: open it from the shortcut, `cactus-ui` or VS Code.

| Command | What it does |
|---|---|
| `cactus-ui` | Start in the background and open the browser |
| `cactus-ui --no-browser` | Start the API only |
| `cactus-ui --port 9000` | Use another port |
| `cactus-ui --status` | Is the server running? |
| `cactus-ui --stop` | Stop the server and every session it started |
| `cactus-ui --url` | Print a signed-in address for a browser the launcher cannot open (valid once, for five minutes) |
| `cactus-ui --create-shortcut` | Create the desktop shortcut again |
| `cactus-ui --foreground` | Run in the foreground, for troubleshooting |

## Using the Web UI

The sidebar has five pages: **Sessions**, **Permissions**, **Reports**, **Settings** and **Documentation**. When a report or the live monitor finds something, a banner appears on every page; an alert about a running session offers **Revoke AWS session**.

### Sessions

**Start a session** is `cactus start` as a form: the workspace (a missing directory is created after a confirmation), the organization, the **coding agents** (Claude Code, Codex or both; none ticked keeps the configuration's), the **editor** (VS Code, Cursor or Kiro; Codex, Cursor and Kiro are *experimental*), and the AWS profiles with a session policy each. With Cursor or Kiro no agent is ticked by default (their own AI); the extensions and allowlist hosts shown follow the agents and editor chosen, and so does the analysis engine the form names when reports or monitoring are on. The policy list proposes common AWS managed policies (*Admin* holds only `AdministratorAccess`, which raises the escalation guard to medium); any other name or ARN goes under *Custom*.

*Advanced* holds the other `cactus start` options (role, region, permission requests, network access, escalation guard, extensions and tools, `--report-after`, `--monitor-every`, `--no-ide`, inline policy files) and shows the equivalent command. It also takes a few settings with no flag, for this session only, added to the configuration's and checked like it:

- with the allowlist: extra allowed and denied hosts, and package registries (`egress.allow`, `egress.deny`, `egress.packages`);
- the git identity and extra git config keys (`git.identity`, `git.host_config`);
- which configured git tokens and SSH key the session gets (the secrets are set in *Settings* only; with the allowlist, a git host stays reachable without its token).

Below the form: the running sessions, then the latest run of each workspace and permission combination, each naming its agents and editor (*Claude Code + Codex in VS Code*). A session's details add its profiles, credential expiry, git review, *Stop* and *Start again* (the same options; those left to the configuration take its current value). A yellow triangle marks an escalation guard raised automatically.

### Permissions

A request raises a desktop notification and a badge, and shows the reason, expected calls, statements and warnings, then the review and IAM Access Analyzer findings. Answer **Approve**, **Always** (save it for the workspace), **Edit** (change the statements, then approve) or **Deny**. **Granted to running sessions** lists what each session received beyond its policies: take back one grant or all, or **Revoke AWS session** ([Permission requests](permission-requests.md#taking-permissions-back)).

### Reports

Generate a session's report at a level (`critical`, `medium`, `low`, or `off` for the evidence only) and read it ([Reports and monitoring](reports.md)).

### Settings

The selector at the top picks the file (the main configuration or an organization's, laid over it), creates an organization, and marks the default one. The form covers every key, in the sections of the [Configuration reference](configuration.md), less used ones under *More*; an empty field shows the value that applies. *Raw YAML* edits the text. The file is validated before it is written.

## The VS Code extension

Build and install it once:

```bash
cd ui/vscode-extension
npm install
npm run package                                 # writes cactus-<version>.vsix
code --install-extension cactus-*.vsix
```

With a Node older than 20 (Ubuntu 24.04 ships 18), run the packaging through a newer one without installing it: `npx -p node@20 -- node node_modules/@vscode/vsce/vsce package`.

The extension uses the same API (`cactus.apiUrl`, default `http://127.0.0.1:8420`, a loopback-only user setting a workspace cannot change) with the token in `~/.cactus/api-token`; **Cactus: Start API Server** starts the server. With VS Code on Windows and the server in WSL, it reads the token through `\\wsl.localhost` and translates dialog paths.

| View | What it does |
|---|---|
| Sessions | Start a session (profiles and policy, then *Start* in the open folder, or *Customize…*), stop it, show its details and the agents and editor it ran |
| Permission Requests | Approve, always, edit or deny, from the list or from the notification |
| Reports | Generate and open reports |

*Customize…* (and *Edit & Start again*) asks for the workspace, role, region, permission requests, **coding agents** (one or both; none keeps the configuration's), **editor** and editor window. Notifications appear as VS Code messages, a monitor alert with **Revoke AWS session**. Settings are edited in the Web UI, or as a file with **Cactus: Edit Config File**. The extension is untested in Cursor and Kiro, but manages sessions whatever editor they open.

## Updating

After you update Cactus (`git pull`, or a new package), rebuild what is built from its sources, or it keeps showing the options of its old version:

```bash
pip install -e '.[ui]'
(cd ui/web && npm install && npm run build)             # then reload the page
(cd ui/vscode-extension && npm install && npm run package && code --install-extension cactus-*.vsix --force)
cactus-ui --stop && cactus-ui                           # if the page asks for a server restart
```

The Web UI says when its build is older than the server, or the server older than the page. The extension has no such check: reinstall it after every update, then run **Developer: Reload Window**.

## How it works

Design: [The Web UI server](design/platforms.md#the-web-ui-server), in [Architecture and design](design/overview.md).
