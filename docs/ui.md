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

The sidebar groups the pages by what they are for; the [help assistant](#the-help-assistant) is at its bottom.

| Group | Page | What it holds |
|---|---|---|
| Sessions | **Local** | Sessions on this computer: start, details, stop, start again |
| | **Remote** | [Remote sessions](remote.md), their templates, the account's settings |
| | **Schedule** | Agents stopped at their [usage limit](agents-and-editors.md#when-the-agent-reaches-its-usage-limit), continuations set for later |
| Governance | **Permissions** | [Permission requests](permission-requests.md), grants, [session policies](session-policies.md) |
| | **Guardrails** | The container's [network](egress.md), [git](git.md), the agent's allowed tools |
| Observability | **Monitoring** | Alerts, and what running sessions spend against their [budget](reports.md#session-budget) |
| | **Reports** | Scans and [reports](reports.md) |
| | **Mobile** | [Telegram](telegram.md): pairing, authenticator, companion, session bots |
| Below | **Settings** | Configuration files, AWS access, advanced keys, raw YAML |
| | **Documentation** | These pages |

A count on a page's link says something waits there: requests to answer, alerts, usage limits. Security alerts also show above every page, with **Revoke AWS session** or **Stop session**.

### Each page's settings

- **The bar** under the title holds the settings of that page you change most (Local: agents and editor; Remote: template, instance, idle stop; Monitoring: live checks and budgets...). A choice there is not saved: the next sessions started from this window get it (the start panel shows it in its fields and its command), and its button is marked. **Save as default** writes the page's choices to the file (**Undo** takes it back), **Reset** drops them. Schedule's and Mobile's choices act only once saved.
- **Configure**, the page's last tab, holds the rest of its [configuration keys](configuration.md), each with a plain-words label; an empty field shows the value that applies. Changes wait for **Save**, which checks the file first, and stay while you visit other pages.
- **Configuration**, at the top of the sidebar, is the file every page edits: yours or an [organization's](cli.md#settings-per-organization), laid over it. It starts as the one new sessions use.

The address names the page and its tab (`#/remote/configure`), for a bookmark or a link.

### Local and Remote

**New session** (Local) and **New remote session** (Remote) open `cactus start` as a panel, with its **Equivalent command** (**Copy**) next to **Start**:

- **Workspace**, **coding agents**, **editor** and how it **attaches** (SSH, or Dev Containers with what it forwards; [how](agents-and-editors.md#how-the-editor-attaches)). Remote: **A remote instance** (your folder goes to it) or **Remote, on a new folder** (nothing of yours goes), with **Template**, **Task** and **Check what is sent**.
- **Configuration**: an organization (`--org`), the one in use preselected, or **Main config only** (`--org ''`).
- **AWS profiles**, each with a [session policy](session-policies.md). **Role and inline policy per profile** adds each profile's role, inline policy file, **The profile's own role** (`/n`) and **Assumed from** (`/n@SOURCE`) ([from a management profile](cli.md#from-a-management-profile)).
- **Launch options**: every other `cactus start` option, in tabs (AWS, Container, Network, Git, Scans and budget, More). They apply to this session only: an empty field keeps the configuration's value, **Reset all** goes back.

Local lists running sessions, then each workspace's latest run. Details show its access, credential expiry, [budget](reports.md#session-budget) use, its agent's usage limit and resume, and git review, with *Stop*, *Start again* and **Continue on a remote instance…**.

Remote has a card per session, its state as a pill (*starting*, *running*, *stopped*, *continues 07:30*, *brought back*, *failed*) and, as that state allows, **Stop and bring back**, **Continue…** (now or at a time), **Bring back**, **Apply** and **Terminate**. **Templates** edits `remote.templates`; **Configure** has the account, **Set up…** and **Clean up…**.

### Schedule

An agent at its usage limit offers **Resume at …**, **Other time…** and **Not now** (set by itself with `resume.local`: **Move…**, **Cancel resume**). Below: the continuations set for later, with **Cancel**, and what the last ones did. The header says whether a cactus process runs the schedule.

### Session timeline

**Timeline**, in a session's details, puts the session on one time axis:

| Lane | Shows |
|---|---|
| Chat | Your messages, the agent's replies and tool calls (not their output), from the [journal](reports.md#the-chat-journal) |
| AWS calls | CloudTrail events once the session is [scanned](reports.md#getting-a-report) (the timeline never calls AWS; **Scan now** after it ends). Denied calls are red diamonds |
| Requests | [Permission requests](permission-requests.md) when answered (approved, denied, returned, taken back), and those waiting |
| Refused | Hosts the [allowlist](egress.md) refused, tool calls `allowed_tools` refused |

Click a point to find it in the list below. Lane chips, **Denials only**, the search box and, for Chat, **Messages** and one chip per tool (`Bash`, `Read`…) filter both. It refreshes while the session runs.

### Governance, Observability, Settings

- **Permissions**: each request with its reason, statements, warnings, review and Access Analyzer findings; answer **Approve**, **Always**, **Edit** or **Deny**. **Granted to running sessions** takes grants back. **Configure**: session policies, the escalation guard, the request checks.
- **Guardrails**: **Network** (open or allowlist, the hosts), **Git** (identity, tokens, clone mode, branches it may push), **Agent's tools** (`allowed_tools`).
- **Monitoring**: unread alerts in full, and each running session's tokens and AWS spend against its budget, with its **Timeline**.
- **Reports**: **Scan** (or **Scan again**) at a level, and read the report. **Configure**: when scans run, at which level, on which model, and where the CloudTrail events come from.
- **Mobile**: **Status** pairs Telegram, the authenticator app and the companion; **Configure** says what reaches your phone.
- **Settings**: **Configuration files** (which one every page edits, **Use for new sessions**, a new organization, **Delete**), **AWS access**, **Advanced**, **Raw YAML**, and **Updates**. **Find a setting** searches every key and opens its page; the list below says where each area is.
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
| Local Sessions | Start a session in the open folder (*Customize…*: other options, [clone mode](git.md#clone-mode) included), stop it, details |
| Permissions | Approve, always, edit or deny, from the list or the notification |
| Reports | **Scan Session…** and open the report |

Alerts offer **Revoke AWS session** or **Stop session**; an agent at its usage limit, **Resume at …**, **Resume at…** (`18:30`, `+2h`, `now`) or, set by itself, **Cancel resume**. **Cactus: Open Web UI Page…** (also in each view's *…* menu) opens any page of the Web UI, listed by the groups of its sidebar; **Cactus: Edit Config File** opens the settings file.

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
