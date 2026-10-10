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

You need Cactus [installed](getting-started.md#step-1-install-cactus), which also installs the server and `cactus-ui`, and Node.js with npm (Node 20 or later for the extension). Build the page once, from the repository root:

```bash
(cd ui/web && npm install && npm run build)
```

Without the build, the Web UI's address shows only a JSON page with the API links.

## Starting the Web UI

```bash
cactus-ui
```

It starts the server if needed and opens the browser, signed in. The first start also creates a desktop shortcut that does the same; a later start brings its icon up to date after an update. The server runs in the background: closing the browser stops neither it nor its sessions. When it starts, it ends any session whose process was killed (its container would refuse every prompt), with a notification.

The API is on `127.0.0.1:8420`. The Web UI gets a new port at every start, so a page or service worker that another program left on an earlier address is never used with the real UI: open it from the shortcut, `cactus-ui` or VS Code. `--ui-port` fixes it, if you accept that risk.

| Command | What it does |
|---|---|
| `cactus-ui` | Start in the background and open the browser |
| `cactus-ui --no-browser` | Start the server only |
| `cactus-ui --port 9000` / `--ui-port 9001` | Another API port / a fixed Web UI port |
| `cactus-ui --status` | Is the server running? |
| `cactus-ui --stop` | Stop the server and every session it started |
| `cactus-ui --url` | A signed-in address for another browser (valid once, for five minutes) |
| `cactus-ui --create-shortcut` | Create the desktop shortcut again |
| `cactus-ui --foreground` | Run in the foreground (troubleshooting) |

## Using the Web UI

The sidebar has five pages, and the [help assistant](#the-help-assistant) at its bottom right. Findings of a report or of the live monitor show as a banner on every page, with **Revoke AWS session**; a session over its [budget](reports.md#session-budget), with **Stop session**.

### Sessions

**Start a session** is `cactus start` as a form, with the **Equivalent command** at its bottom (**Copy** puts it on the clipboard), next to **Start session**; both stay in view while you scroll:

- **Workspace** (the recent ones a click away), **coding agents** (none ticked keeps the configuration's) and **editor**.
- **Configuration**, when you have organization files: the [organization](cli.md#settings-per-organization) laid over your configuration for this session (`--org`), preselected as in **Settings**; **Main config only** for your configuration alone (`--org ''`).
- **AWS profiles**, each with a [session policy](session-policies.md). With **Role and inline policy per profile** ticked, each profile's IAM role and inline policy file, and **The profile's own role** (`/n`), with **Assumed from** (`/n@SOURCE`) and the IAM role field naming another role of its account ([from a management profile](cli.md#from-a-management-profile)); in the **AWS** tab, next to the role of every profile, **Each profile's own role** (`-n`): [without the cactus role](cli.md#without-the-cactus-role), not recommended. **Settings** has the same as `no_role`.
- **Launch options**: every other option of `cactus start`, one tab each for **AWS** (role, region, permission requests, escalation guard, inline policy for every profile), **Container** (extensions, tools, the agent's CLI, not opening the editor), **Network**, **Git** ([clone mode](git.md#clone-mode) and the branches it may push back, identity, tokens), **Scans and budget** and **More** (the config file, and any other key of the configuration as `KEY=VALUE`). A field left empty keeps the configuration's value; each tab counts what it changes, and **Reset all** goes back to the configuration. These changes apply to this session only. On a built-in entry, ✕ removes it and ↺ restores it, as in **Settings**.

Below the form: the running sessions, then the latest run of each workspace. A session's details show its access, credential expiry, [budget](reports.md#session-budget) use and git review, with *Stop* and *Start again*.

**Timeline**, in a session's details, puts on one time axis what happened in it, one lane each:

- **Chat**: your messages, the agent's replies and its tool calls (their output is left out), from the session's [journal](reports.md).
- **AWS calls**: the session's CloudTrail events, once the session has been [scanned](reports.md): the timeline never calls AWS itself. Until then it says so, with **Scan now** once the session has ended. Denied calls (`AccessDenied` and the like) are red diamonds.
- **Requests**: [permission requests](permission-requests.md), at the time they were answered (approved, denied, returned, taken back), and those still waiting.
- **Refused**: hosts the [allowlist](egress.md) refused, and tool calls refused by `allowed_tools`.

Hover a point for its details, click it to find it in the list below, which has every point in order. The lane chips and **Denials only** filter both, and so do the two controls above the list: the search box, which keeps only the points whose text contains the words typed, marked in the list; and, while the Chat lane is shown, its chips: **Messages** (yours and the agent's replies; turn it off to see the tool calls alone) and one per tool the agent called (`Bash`, `Read`, `Write`…), which hide or show that tool's calls. A running session's timeline refreshes itself.

### Permissions

A request raises a notification and a badge, with its reason, statements, warnings, review and IAM Access Analyzer findings. Answer **Approve**, **Always** (for the workspace), **Edit** or **Deny**. **Granted to running sessions** takes grants back ([Permission requests](permission-requests.md#taking-permissions-back)).

### Reports

**Scan** a session at a level (`cactus scan`; **Scan again** once it has a report) and read its report ([Reports and monitoring](reports.md)).

### Settings

The selector at the top picks the file: your configuration, or an organization's laid over it (**+ New organization…** creates one). **Use for new sessions** makes it the one sessions start with when they name none (`cactus start` without `--org`). The form covers every key of the [Configuration reference](configuration.md), each named in plain words next to its key; an empty field shows the value that applies. The sections are listed on the left, the one you are reading marked, and a dot marks those with changes not saved yet. **Save** and **Discard** stay at the bottom of the window. *Raw YAML* edits the text. The file is checked before it is saved.

### Documentation

These pages, with an index and a search: it lists the pages whose title matches, then the sections that hold every word you typed, each word as the start of a word.

## The help assistant

**Ask the assistant**, at the bottom of the sidebar, opens the Cactus assistant: ask how to do something with Cactus, in any language, and it answers from this documentation, with links to the sections it used. It is a bot with guardrails: it answers only about Cactus, only from the documentation, and never explains how to get around Cactus's own controls.

- **Where it runs**: where the analyses do, on their cheapest model: Claude Haiku (or Codex at low effort) in the [analysis sandbox](reports.md#which-model-runs-the-analyses), signed in as your agents are, or Amazon Nova Micro with `analysis.engine: bedrock`. The first question may build the sandbox image.
- **What it is sent**: your question, the last turns of the conversation, and the documentation sections that match the question. No session data, configuration or credentials. Do not paste secrets into it.
- **Turning it off**: `assistant: false` (**Settings → Advanced**) hides the button as soon as you save. It is on by default.

The conversation is kept by the page only, until you reload it or click *Clear*.

## The VS Code extension

Build and install it once:

```bash
cd ui/vscode-extension
npm install
npm run package                                 # writes cactus-<version>.vsix
code --install-extension cactus-*.vsix          # or: cursor / kiro --install-extension cactus-*.vsix
```

With Node older than 20 (Ubuntu 24.04 ships 18), package it with a newer one: `npx -p node@20 -- node node_modules/@vscode/vsce/vsce package`. The same file installs in Cursor and Kiro, which are built on VS Code; the extension is tested in VS Code only.

It calls the API at the `cactus.apiUrl` user setting (default `http://127.0.0.1:8420`, loopback only), with the token in `~/.cactus/api-token`. **Cactus: Start API Server** starts the server. With VS Code on Windows and the server in WSL, it reads the token through `\\wsl.localhost`, and starts and stops the server in a terminal of the WSL distribution ([The Web UI and the extension from Windows](platforms.md#the-web-ui-and-the-extension-from-windows)).

| View | What it does |
|---|---|
| Sessions | Start a session in the open folder (or *Customize…* for the other options, [clone mode](git.md#clone-mode) included), stop it, show its details |
| Permission Requests | Approve, always, edit or deny, from the list or the notification |
| Reports | Scan a session (**Scan Session…**) and open its report |

Alerts are VS Code notifications, with **Revoke AWS session** or **Stop session**. Settings are edited in the Web UI, or as a file with **Cactus: Edit Config File**.

## Updating

A banner says when a new release is out, and the Updates page (at the bottom of the sidebar) shows what changes ([Updating](updating.md)). `cactus update` installs it, reinstalls the Python package and rebuilds the Web UI's page. Then rebuild the extension and restart the server:

```bash
(cd ui/vscode-extension && npm ci && npm run package && code --install-extension cactus-*.vsix --force)
cactus-ui --stop && cactus-ui                           # then reload the page
```

The Web UI and the extension both say when they and the server come from different versions, with what to run; after reinstalling the extension, run **Developer: Reload Window**.

## How it works

Design: [The Web UI server](design/overview.md#the-web-ui-and-its-tokens), in [Architecture and design](design/overview.md).
