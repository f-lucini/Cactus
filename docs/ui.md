# Web UI and VS Code extension

The Web UI and the VS Code extension run the same code as the `cactus` command: start sessions, answer permission requests, read reports, edit settings. Both use a small local API on `127.0.0.1` only.

**Topics**

- [Installing](#installing)
- [Starting the Web UI](#starting-the-web-ui)
- [Using the Web UI](#using-the-web-ui)
- [The help assistant](#the-help-assistant)
- [The VS Code extension](#the-vs-code-extension)
- [Updating](#updating)
- [How it works](#how-it-works)

## Installing

You need Cactus's [prerequisites](getting-started.md#prerequisites) and Node.js with npm (Node 20 or later for the extension). From the repository root:

```bash
pip install -e '.[ui]'                    # even if Cactus is installed: it registers `cactus-ui`
(cd ui/web && npm install && npm run build)
```

Without the build, the Web UI's address shows only a JSON page with the API links.

## Starting the Web UI

```bash
cactus-ui
```

It starts the server if needed and opens the browser, signed in. The first start also creates a desktop shortcut for this (a Windows shortcut on Windows and WSL, an application entry on Linux, a `Cactus UI` app in `~/Applications` on macOS). The API is on `127.0.0.1:8420`; the Web UI's port changes at every start, so open it from the shortcut, `cactus-ui` or VS Code. The server runs in the background: closing the browser does not stop it or its sessions, and the page opened again finds them. When it starts, it ends any session whose process was killed without ending it (its container would refuse every prompt), and says so with a notification.

| Command | What it does |
|---|---|
| `cactus-ui` | Start in the background and open the browser |
| `cactus-ui --no-browser` | Start the API only |
| `cactus-ui --port 9000` | Use another port |
| `cactus-ui --status` | Is the server running? |
| `cactus-ui --stop` | Stop the server and every session it started |
| `cactus-ui --url` | Print a signed-in address for another browser (valid once, for five minutes) |
| `cactus-ui --create-shortcut` | Create the desktop shortcut again |
| `cactus-ui --foreground` | Run in the foreground (troubleshooting) |

## Using the Web UI

The sidebar has five pages: **Sessions**, **Permissions**, **Reports**, **Settings** and **Documentation**, and at its bottom right the [help assistant](#the-help-assistant). Findings of a report or the live monitor show as a banner on every page, with **Revoke AWS session** for a running session; a session over its [budget](budget.md) shows there with **Stop session** or **Revoke AWS session**.

### Sessions

**Start a session** is `cactus start` as a form:

- **Workspace**: a missing directory is created after you confirm.
- **Organization**.
- **Coding agents**: Claude Code, Codex or both; none ticked keeps the configuration's. With Cursor or Kiro, none is ticked by default.
- **Editor**: VS Code, Cursor or Kiro. Codex, Cursor and Kiro are *experimental*.
- **AWS profiles**, each with a session policy. *Admin* is only `AdministratorAccess` and raises the escalation guard to medium. Other names or ARNs go under *Custom*.

*Advanced* holds the other `cactus start` options. Its network and git settings apply to this session only, added to the configuration's and checked the same way:

- **Network**, with the allowlist: package registries, allowed and denied hosts. Hover a built-in allowed host and click ✕ to deny it, or a built-in deny entry to lift it ([`egress.undeny`](egress.md#aws-names-refused-by-default)); click ↺ to give back what you struck. This works in **Settings** too.
- **Git**: identity, extra git config keys, and which configured tokens and SSH key the session gets (with the allowlist, a host without its token stays reachable). **Tokens for this session** adds a host, a token file on this machine and owner/repo globs; only the file's path is sent.

The exact **Equivalent command** carries these as `--set` and `--git-token`.

Below the form are the running sessions, then the latest run for each workspace and set of permissions. A session's details show its agents, editor, profiles, credential expiry, [budget](budget.md) use and git review, with *Stop* and *Start again* (same options; those left to the configuration take its current value). A yellow triangle marks an escalation guard raised automatically.

### Permissions

A request raises a notification and a badge. It shows the reason, expected calls, statements, warnings, the review and IAM Access Analyzer findings. Answer **Approve**, **Always** (save it for the workspace), **Edit** (change the statements, then approve) or **Deny**. **Granted to running sessions** lists what each session got beyond its policies: take back one grant or all, or **Revoke AWS session** ([Permission requests](permission-requests.md#taking-permissions-back)).

### Reports

Generate a session's report at a level (`critical`, `medium`, `low`, or `off` for the evidence only) and read it ([Reports and monitoring](reports.md)).

### Settings

The selector at the top picks the file (the main configuration, or an organization's laid over it), creates an organization and marks the default. The form covers every key, as in the [Configuration reference](configuration.md), less used ones under *More*. An empty field shows the value that applies. *Raw YAML* edits the text. The file is checked before it is saved.

## The help assistant

The chat button at the bottom right of the sidebar opens the Cactus assistant: ask how to do something with Cactus, in any language, and it answers from this documentation, with links to the sections it used. It is a bot with guardrails: it answers only about Cactus, only from the documentation, and never explains how to get around Cactus's own controls.

- **Where it runs**: where the analyses do, on their cheapest model: Claude Haiku (or Codex at low effort) in the [analysis sandbox](reports.md#which-model-runs-the-analyses) on your shared login, or Amazon Nova Micro with `analysis.engine: bedrock`. The first question may build the sandbox image.
- **What it is sent**: your question, the last turns of the conversation, and the documentation sections that match the question. No session data, configuration or credentials. Do not paste secrets into it.
- **Turning it off**: `assistant: false` (**Settings → Advanced**) hides the button. It is on by default.

The conversation is kept by the page only, until you reload it or click *Clear*.

## The VS Code extension

Build and install it once:

```bash
cd ui/vscode-extension
npm install
npm run package                                 # writes cactus-<version>.vsix
code --install-extension cactus-*.vsix
```

With Node older than 20 (Ubuntu 24.04 ships 18), package it with a newer one, without installing it: `npx -p node@20 -- node node_modules/@vscode/vsce/vsce package`.

The extension calls the API at the `cactus.apiUrl` user setting (default `http://127.0.0.1:8420`; loopback only, and a workspace cannot change it), with the token in `~/.cactus/api-token`. **Cactus: Start API Server** starts the server. With VS Code on Windows and the server in WSL, it reads the token through `\\wsl.localhost`.

| View | What it does |
|---|---|
| Sessions | Start a session (profiles and policy, then *Start* in the open folder, or *Customize…*), stop it, show its details |
| Permission Requests | Approve, always, edit or deny, from the list or the notification |
| Reports | Generate and open reports |

*Customize…* (and *Edit & Start again*) asks for the workspace, role, region, permission requests, **coding agents** (none keeps the configuration's), **editor** and editor window. Notifications are VS Code messages; a monitor alert offers **Revoke AWS session**, a budget alert **Stop session** or **Revoke AWS session**. Edit settings in the Web UI, or as a file with **Cactus: Edit Config File**. The extension is untested in Cursor and Kiro, but manages sessions in any editor.

## Updating

After you update Cactus (`git pull`, or a new package), rebuild what is built from its sources, or it keeps the old version's options:

```bash
pip install -e '.[ui]'
(cd ui/web && npm install && npm run build)             # then reload the page
(cd ui/vscode-extension && npm install && npm run package && code --install-extension cactus-*.vsix --force)
cactus-ui --stop && cactus-ui                           # if the page asks for a server restart
```

The Web UI warns when its build and the server differ in age. The extension does not: reinstall it after every update, then run **Developer: Reload Window**.

## How it works

Design: [The Web UI server](design/platforms.md#the-web-ui-server), in [Architecture and design](design/overview.md).
