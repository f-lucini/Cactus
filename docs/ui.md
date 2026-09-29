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

Prerequisites: Cactus's own [prerequisites](getting-started.md#prerequisites), and Node.js with npm to build the Web UI (Node 20 or later for the extension package).

1. Install the package with the UI extra, from the repository root:

   ```bash
   pip install -e '.[ui]'
   ```

   Run this even if Cactus is already installed: it registers the `cactus-ui` command.

2. Build the Web UI:

   ```bash
   cd ui/web
   npm install
   npm run build
   ```

   Without a build, the Web UI's address shows only a JSON page with the API links.

## Starting the Web UI

```bash
cactus-ui
```

The first start also creates a desktop shortcut with the Cactus icon: on WSL a Windows shortcut, on Windows a `.lnk` on the Desktop (wherever that folder is, OneDrive included), on Linux an application entry (also on the desktop, when it has a folder), on macOS a `Cactus UI` app in `~/Applications` with an alias on the Desktop. It starts the server in the background if needed and opens the browser on the Web UI, signed in. The server's API is on `127.0.0.1:8420`; the Web UI is on a port of its own that changes at every start, so always open it from the shortcut, `cactus-ui` or VS Code (a bookmark to 8420 shows how).

| Command | What it does |
|---|---|
| `cactus-ui` | Start in the background and open the browser |
| `cactus-ui --no-browser` | Start the API only |
| `cactus-ui --port 9000` | Use another port |
| `cactus-ui --status` | Is the server running? |
| `cactus-ui --stop` | Stop the server; every session it started is stopped too |
| `cactus-ui --url` | Print an address that opens the Web UI signed in, for a browser the launcher cannot open (valid once, for five minutes) |
| `cactus-ui --create-shortcut` | Create the desktop shortcut again |
| `cactus-ui --foreground` | Run in the foreground, for troubleshooting |

## Using the Web UI

The sidebar has five pages: **Sessions**, **Permissions**, **Reports**, **Settings** and **Documentation**.

### Sessions

**Start a session** is `cactus start` as a form: the workspace (a missing directory is created after a confirmation), the organization settings to use, the **coding agents** (Claude Code, Codex, or both ticked; none ticked keeps the configuration's) and the **editor** (VS Code, Cursor or Kiro; `--agent`, `--ide`), and the AWS profiles with a session policy for each. Codex, Cursor and Kiro are marked *experimental*; the defaults follow the editor chosen: with Cursor or Kiro no agent is ticked (their own AI), and the extensions and, with the allowlist, the reachable hosts shown as fixed are those of the agents and the editor chosen; when reports or monitoring are on, the form says which engine runs them for those agents. The policy list proposes common AWS managed policies by group; the only one in *Admin* is `AdministratorAccess`, which raises the escalation guard to medium. Any other name or ARN can still be typed under *Custom*. *Advanced* holds the other options: role, region, permission requests, network access, the escalation guard slider, extra extensions and tools, the automatic report and live monitoring (`--report-after`, `--monitor-every`), `--no-ide`, inline policy files, and it shows the equivalent command.

*Advanced* also takes a few settings that have no `cactus start` flag. They apply to this session only and are added to the configuration's:

- with the allowlist: extra allowed and denied hosts, and whether package registries are reachable (`egress.allow`, `egress.deny`, `egress.packages`);
- the git identity, and extra git config keys to carry over (`git.identity`, `git.host_config`);
- which of the configured git tokens and SSH key the session gets. The tokens and the key themselves are set in *Settings* only; the form never sends one. With the allowlist, a git host stays reachable when the session does not get its token.

They are checked like the same keys in the configuration file, listed under the equivalent command, and kept for *Start again*.

Below the form: the running sessions, then the recent ones (the latest run of each workspace and permission combination). Each card names the agents and the editor the session ran (*Claude Code + Codex in VS Code*). A session's details show them too, with its profiles, the credential expiry, the git review, *Stop* and *Start again*. *Start again* uses the options the session was started with; an option left to the configuration then (the agents, say) takes the configuration's current value. A yellow triangle marks a session whose escalation guard was raised automatically.

### Permissions

A request from the agent raises a desktop notification and a badge. Each request shows the reason, the expected calls, the statements and the warnings, then the review and IAM Access Analyzer findings as soon as they are ready. Answer with **Approve**, **Always** (save it for the workspace), **Edit** (change the statements, then approve) or **Deny**.

Below the requests, **Granted to running sessions** lists what each session received beyond its policies. Take back one grant, remove them all, or **Revoke AWS session**. See [Permission requests](permission-requests.md#taking-permissions-back).

### Reports

Generate the report of a session at a level (`critical`, `medium`, `low`, or `off` for the evidence only) and read it. See [Reports and monitoring](reports.md).

### Notifications

When a report or the live monitor finds something that needs a look, a banner appears on every page. A live-monitor alert about a running session comes with **Revoke AWS session**. A clean session never raises a notification.

### Settings

The selector at the top picks the file to edit: the main configuration or an organization's file (laid over it), creates a new organization, and marks the one sessions use when none is named. Under *Agent, editor and the container*, tick one agent or both (`agent`), and pick the editor (`ide`); the extensions and the allowlist's hosts listed as always there follow what you pick. The form covers every key, in the same seven sections as the [Configuration reference](configuration.md): AWS access, session policies, permission requests, agent, editor and the container, network and git, reports and monitoring, advanced, with the less used keys of each section folded under *More*. *Raw YAML* edits the text. A field left empty shows the value that applies. The file is validated before it is written.

## The VS Code extension

Build and install it once:

```bash
cd ui/vscode-extension
npm install
npm run package                                 # writes cactus-<version>.vsix
code --install-extension cactus-*.vsix
```

`npm run package` needs Node 20 or later. With an older Node (Ubuntu 24.04 ships 18), run it through a newer one without installing it: `npx -p node@20 -- node node_modules/@vscode/vsce/vsce package`.

The extension talks to the same API (`cactus.apiUrl`, default `http://127.0.0.1:8420`, a user setting on this machine's loopback only: a workspace cannot change it), with the token from `~/.cactus/api-token` (with VS Code on Windows and the server in WSL, from the distro through `\\wsl.localhost`); **Cactus: Start API Server** starts it when it is not running. With VS Code on Windows and the server in WSL, paths chosen in dialogs are translated for the server.

| View | What it does |
|---|---|
| Sessions | Start a session (profiles and policy, then *Start* in the open folder, or *Customize…*), stop it, show its details |
| Permission Requests | Approve, always, edit or deny, from the list or from the notification |
| Reports | Generate and open reports |

Notifications from reports and from live monitoring appear as VS Code messages; a monitor alert offers **Revoke AWS session**. The full settings page is the Web UI's; **Cactus: Edit Config File** opens the file in the editor.

*Customize…* asks, in seven steps, for the workspace, the role, the region, permission requests, the **coding agents** (a multi-select: tick one or both; none keeps the configuration's), the **editor**, and the editor window. *Edit & Start again* on a finished session has the same agent and editor step. The session tree's tooltip and the session's details name the agents and the editor it ran.

The extension is a VS Code extension; installing it in Cursor or Kiro has not been checked. It manages sessions whatever editor they open.

## Updating

After you update Cactus (`git pull`, or a new package), rebuild what is built from its sources, or it keeps showing the options of the version it was built from:

```bash
pip install -e '.[ui]'                                  # the Python package, as in Installing
(cd ui/web && npm install && npm run build)             # the Web UI: reload the page, no restart needed
(cd ui/vscode-extension && npm install && npm run package && code --install-extension cactus-*.vsix --force)
cactus-ui --stop && cactus-ui                           # restart the server if the page asks for it
```

The Web UI says when its build is older than the server (*This Web UI build is older than the Cactus server*), and when the server is older than the page (*The Cactus API server is older than this Web UI*). The extension has no such check: reinstall it after every update, then run **Developer: Reload Window**.

## How it works

Why it is built this way: [Web UI and API](design/web-ui.md), in [Architecture and design](design/overview.md).
