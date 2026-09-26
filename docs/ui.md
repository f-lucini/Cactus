# Web UI and VS Code extension

The Web UI and the VS Code extension are graphical front ends to the same code as the `cactus` command: start sessions, answer permission requests, read reports and edit the settings. Both talk to a small local API that listens on `127.0.0.1` only.

**Topics**

- [Installing](#installing)
- [Starting the Web UI](#starting-the-web-ui)
- [Using the Web UI](#using-the-web-ui)
- [The VS Code extension](#the-vs-code-extension)
- [Design notes](#design-notes)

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

**Start a session** is `cactus start` as a form: the workspace (a missing directory is created after a confirmation), the AWS profiles with a session policy for each, and the organization settings to use. The policy list proposes common AWS managed policies by group; the only one in *Admin* is `AdministratorAccess`, which raises the escalation guard to medium. Any other name or ARN can still be typed under *Custom*. *Advanced* holds the other options: role, region, permission requests, the escalation guard slider, network access, extra extensions and tools, the automatic report and live monitoring (`--report-after`, `--monitor-every`), `--no-ide`, inline policy files, and it shows the equivalent command.

*Advanced* also takes a few settings that have no `cactus start` flag. They apply to this session only and are added to the configuration's:

- with the allowlist: extra allowed and denied hosts, and whether package registries are reachable (`egress.allow`, `egress.deny`, `egress.packages`);
- the git identity, and extra git config keys to carry over (`git.identity`, `git.host_config`);
- which of the configured git tokens and SSH key the session gets. The tokens and the key themselves are set in *Settings* only; the form never sends one. With the allowlist, a git host is allowed because it has a token: a host whose token the session does not get is not reachable either, unless it is also among the allowed hosts.

They are checked like the same keys in the configuration file, listed under the equivalent command, and kept for *Start again*.

Below the form: the running sessions, then the recent ones (the latest run of each workspace and permission combination). A session's details show its profiles, the credential expiry, the git review, *Stop* and *Start again*. A yellow triangle marks a session whose escalation guard was raised automatically.

### Permissions

A request from the agent raises a desktop notification and a badge. Each request shows the reason, the expected calls, the statements and the warnings, then the review and IAM Access Analyzer findings as soon as they are ready. Answer with **Approve**, **Always** (save it for the workspace), **Edit** (change the statements, then approve) or **Deny**.

Below the requests, **Granted to running sessions** lists what each session received beyond its policies. Take back one grant, remove them all, or **Revoke AWS session**. See [Permission requests](permission-requests.md#taking-permissions-back).

### Reports

Generate the report of a session at a level (`critical`, `medium`, `low`, or `off` for the evidence only) and read it. See [Reports and monitoring](reports.md).

### Notifications

When a report or the live monitor finds something that needs a look, a banner appears on every page. A live-monitor alert about a running session comes with **Revoke AWS session**. A clean session never raises a notification.

### Settings

The selector at the top picks the file to edit: the main configuration or an organization's file (laid over it), creates a new organization, and marks the one sessions use when none is named. The form covers every key, in the same seven sections as the [Configuration reference](configuration.md): AWS access, session policies, permission requests, Claude and the container, network and git, reports and monitoring, advanced, with the less used keys of each section folded under *More*. *Raw YAML* edits the text. A field left empty shows the value that applies. The file is validated before it is written.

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

## Design notes

- The API listens on `127.0.0.1` only and answers only its own page: a request with a non-local `Host`, or coming from any other page, another website, or another port on `localhost` such as a web server in the dev container that VS Code forwarded, is refused, so no page can answer permission requests for you. The page itself runs only the server's scripts and cannot be framed by another site.
- Every call needs a token, with nothing to type: every server start writes 32 new random bytes to `~/.cactus/api-token` (readable by you only). The extension and `cactus-ui --stop` send it only after the server has proved it holds the same token (it answers a random challenge with its HMAC), so whatever else may answer on port 8420 is never handed it. The shortcut, `cactus-ui` and the extension open the page with a one-time sign-in code in the address, which the page trades for the token and keeps for that address only; the extension reads the file. So a program that merely reaches `127.0.0.1`, such as a container on Docker Desktop, colima or podman (they can reach the host's loopback), or another user of the machine, cannot answer your permission requests. A browser on port 8420 gets a page without scripts saying how to open the Web UI. The Web UI's own port is new at every start: whatever a browser kept for an old address (a cached page, a service worker left there by something else while the server was down) is never used with the real server, and a tab left open across a restart asks to be opened again from the shortcut. The theme you pick is kept on your machine, not in the browser.
- Programs running as you on the host can still read the token file, as they can read your AWS SSO cache: the token keeps out containers, other users and web pages, not malware in your own account. On Linux, another user of the machine can see a browser's command line, and with it the one-time sign-in code for the second before the page uses it; on a shared machine mount `/proc` with `hidepid=2`, or better, do not run the Web UI on a machine you share with people you do not trust.
- The extension's commands that answer a permission request act on the request you clicked in its view; invoked any other way they ask you which request, so another extension cannot approve one for you.
- The API never exposes credentials. Every answer goes through the same code as the terminal, including validation and the request log.
- Stopping the server stops every session it started.
