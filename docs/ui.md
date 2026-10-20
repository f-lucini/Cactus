# Web UI and VS Code extension

The Web UI and the VS Code extension run the same code as the `cactus` command: start sessions, answer permission requests, read reports, edit settings.

**In short:** build the page once, then run `cactus-ui`:

```bash
(cd ui/web && npm install && npm run build)   # from the repository root; needs Node.js and npm
cactus-ui                                     # starts the server and opens the browser, signed in
```

## Installing

[Installing Cactus](getting-started.md#step-1-install-cactus) installs the server and `cactus-ui`. The page and the extension need Node.js with npm (Node 22 or later to package the extension, as CI does). Without the page build, the address shows only JSON with the API links.

## Starting the Web UI

`cactus-ui` starts the server if needed and opens the browser, signed in. The first start creates a desktop shortcut that does the same (later starts update its icon). Closing the browser stops neither the server nor its sessions. At start, the server ends any session whose process was killed, with a notification. While it runs, it also runs the [schedule](cli.md#the-schedule) and, with `channel.commands`, your cactus chat's commands.

The API is on `127.0.0.1:8420`; the page gets a new port at every start, so open it from the shortcut, `cactus-ui` or VS Code.

| Command | What it does |
|---|---|
| `cactus-ui --no-browser` | Start the server only |
| `cactus-ui --port 9000` / `--ui-port 9001` | Another API port / a fixed page port ([a risk](#security)) |
| `cactus-ui --status` | Is the server running? |
| `cactus-ui --stop` | Stop the server and every session it started |
| `cactus-ui --url` | A signed-in address for another browser (valid once, for five minutes) |
| `cactus-ui --create-shortcut` | Create the desktop shortcut again |
| `cactus-ui --foreground` | Run in the foreground (troubleshooting) |

## Using the Web UI

Five pages, and the [help assistant](#the-help-assistant) at the bottom of the sidebar. Two banners show on every page:

- **Security**: findings, with **Revoke AWS session**; a session over [budget](reports.md#session-budget), with **Stop session**.
- **Usage limits**: an agent stopped at its [usage limit](agents-and-editors.md#when-the-agent-reaches-its-usage-limit), with **Resume at …**, **Other time…** and **Not now** (set by itself with `resume.local`: **Move…**, **Cancel resume**); what a resume or a scheduled continuation did, to dismiss.

### Sessions

**New session** opens `cactus start` as a form, with its **Equivalent command** (**Copy**) next to **Start session**; **Remote session**, shown once `remote.profile` is set, opens it on a remote instance.

- **Where it runs**: **This computer**, **A remote instance** (your folder goes to it), or **Remote, on a new folder** (nothing of yours goes; **New folder** names it under `remote.folders`). Remote adds **Template**, **Task** and **Check what is sent** ([Remote sessions](remote.md)).
- **Workspace**, **coding agents** (none ticked: the configuration's), **editor** and how it **attaches** (SSH, or Dev Containers with what it forwards; [how](agents-and-editors.md#how-the-editor-attaches)).
- **Configuration**: an [organization](cli.md#settings-per-organization) laid over yours (`--org`), preselected as in **Settings**, or **Main config only** (`--org ''`).
- **AWS profiles**, each with a [session policy](session-policies.md). **Role and inline policy per profile** adds, for each profile, its role, its inline policy file, **The profile's own role** (`/n`) and **Assumed from** (`/n@SOURCE`) ([from a management profile](cli.md#from-a-management-profile)). **Each profile's own role** (`-n`, in the **AWS** tab) runs [without the cactus role](cli.md#without-the-cactus-role), which is not recommended. In **Settings** it is `no_role`.
- **Launch options**: every other `cactus start` option, in tabs: **AWS** (role, region, requests, escalation guard, inline policy), **Container** (extensions, tools, agent CLI, no editor), **Network**, **Git** ([clone mode](git.md#clone-mode), branches it may push, identity, tokens), **Scans and budget**, and **More** (config file, any key as `KEY=VALUE`).

These apply to this session only: an empty field keeps the configuration's value, **Reset all** goes back, ✕ removes a built-in entry and ↺ restores it.

Below the form: running sessions, then each workspace's latest run. Details show its access, credential expiry, [budget](reports.md#session-budget) use, its agent's usage limit and resume (**Resume when it resets**, **Resume at…** or **Move…**, **Cancel resume**) and git review, with *Stop* and *Start again*.

**Remote**, above them, has a card per [remote session](remote.md), its state as a pill (*starting*, *running*, *stopped*, *continues 07:30*, *brought back*, *failed*) and, as that state allows, **Stop and bring back**, **Continue…** (now or at a time, with an instruction), **Bring back**, **Apply** and **Terminate**. It says when a continuation is scheduled but no cactus process runs the schedule.

### Session timeline

**Timeline**, in a session's details, puts the session on one time axis:

| Lane | Shows |
|---|---|
| Chat | Your messages, the agent's replies and tool calls (not their output), from the [journal](reports.md#the-chat-journal) |
| AWS calls | CloudTrail events once the session is [scanned](reports.md#getting-a-report) (the timeline never calls AWS; **Scan now** after it ends). Denied calls are red diamonds |
| Requests | [Permission requests](permission-requests.md) when answered (approved, denied, returned, taken back), and those waiting |
| Refused | Hosts the [allowlist](egress.md) refused, tool calls `allowed_tools` refused |

Click a point to find it in the list below. Lane chips, **Denials only**, the search box and, for Chat, **Messages** and one chip per tool (`Bash`, `Read`…) filter both. It refreshes while the session runs.

### Permissions, Reports, Settings, Documentation

- **Permissions**: each request with its reason, statements, warnings, review and Access Analyzer findings; answer **Approve**, **Always**, **Edit** or **Deny**. **Granted to running sessions** takes grants back ([Permission requests](permission-requests.md)).
- **Reports**: **Scan** (or **Scan again**) at a level, and read the report ([Reports and monitoring](reports.md)).
- **Settings**: pick your configuration or an organization's (**+ New organization…**); **Use for new sessions** makes it the default for `cactus start` without `--org`. One section at a time, from links grouped by purpose: *Sessions* (AWS access, Agent and editor, Usage limits, Remote, Mobile), *Guardrails* (Policies, Requests, Network and git), *Review* (Reports), *Other* (Advanced). The address names the section (`#/settings/remote`); **Show all sections** brings back one long page. Less used settings are under **More**; *Remote* has the **Templates** editor. Every [configuration key](configuration.md) has a plain-words label; an empty field shows the value that applies. **Save** checks the file first; *Raw YAML* edits the text.
- **Documentation**: these pages. The search lists matching titles, then sections holding every word typed (as the start of a word).

## The help assistant

**Ask the assistant** answers questions about Cactus, in any language, from this documentation, with links to its sources. It answers nothing else, and never how to get around Cactus's controls.

- **Where it runs**: on the analyses' cheapest model, Claude Haiku or Codex at low effort in the [analysis sandbox](reports.md#which-model-runs-the-analyses), or Nova Micro with `analysis.engine: bedrock`. The first question may build the sandbox image.
- **What it is sent**: your question, the last turns and matching documentation sections; no session data, configuration or credentials. Do not paste secrets.
- The page alone keeps the conversation, until you reload or click *Clear*. `assistant: false` (*Settings › Advanced*) hides it.

## The VS Code extension

```bash
cd ui/vscode-extension
npm install
npm run package                                 # writes cactus-<version>.vsix
code --install-extension cactus-*.vsix          # or: cursor / kiro --install-extension cactus-*.vsix
```

With an older Node (Ubuntu 24.04 ships 18): `npx -p node@22 -- node node_modules/@vscode/vsce/vsce package`. Cursor and Kiro take the same file (tested in VS Code only).

It calls the API at `cactus.apiUrl` (default `http://127.0.0.1:8420`, loopback only) with the token in `~/.cactus/api-token`; **Cactus: Start API Server** starts the server. From Windows with the server in WSL, see [The Web UI and the extension from Windows](platforms.md#the-web-ui-and-the-extension-from-windows).

| View | What it does |
|---|---|
| Sessions | Start a session in the open folder (*Customize…*: other options, [clone mode](git.md#clone-mode) included), stop it, details |
| Permission Requests | Approve, always, edit or deny, from the list or the notification |
| Reports | **Scan Session…** and open the report |

Alerts offer **Revoke AWS session** or **Stop session**; an agent at its usage limit, **Resume at …**, **Resume at…** (`18:30`, `+2h`, `now`) or, set by itself, **Cancel resume**. **Cactus: Edit Config File** opens the settings file.

## Updating

[`cactus update`](updating.md) reinstalls the package and rebuilds the page. Then rebuild the extension and restart the server:

```bash
(cd ui/vscode-extension && npm ci && npm run package && code --install-extension cactus-*.vsix --force)
cactus-ui --stop && cactus-ui                           # then reload the page
```

Both front ends say when their version differs from the server's. After reinstalling the extension, run **Developer: Reload Window**.

## Security

- **Every call needs a token**: on some engines, containers reach `127.0.0.1`. Programs running as you can read it, as they can your SSO cache.
- **`--ui-port`** fixes the port. You then lose the new port at each start, which keeps the token away from a page another program left on an old address.
- **On a shared Linux machine**, another user can glimpse the browser's one-time sign-in code: mount `/proc` with `hidepid=2`, or do not run the Web UI there.

## How it works

Design: [The Web UI and its tokens](design/overview.md#the-web-ui-and-its-tokens).
