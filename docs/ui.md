# Web UI and VS Code extension

Start sessions, answer requests, read reports and change settings from a browser or from VS Code.

<!-- cards -->
- 🖥️ [Web UI](#using-the-web-ui): every session, request, alert, report and setting, page by page.
- 🖥️ [VS Code extension](#the-vs-code-extension): start, approve and scan without leaving the editor.
- 🤖 [Help assistant](#the-help-assistant): questions about Cactus, answered from these pages.
- ⌨️ [Same as terminal](cli.md): `cactus-ui` runs sessions exactly as `cactus start` does.

**In short:** install it once, then run `cactus-ui`:

```bash
./install.sh --ui      # from the repository root: the server, the page and cactus-ui
cactus-ui              # starts the server and opens the browser, signed in
```

## Starting the Web UI

The Web UI is optional: [the installer](getting-started.md#step-1-install-cactus) asks at the end, and `--ui` installs it without asking. It adds the server's Python packages (`.[ui]`), builds the page (Node.js 20.19 or 22.12 and later; with an older one it says what to install, and fetches no Node.js itself) and links `cactus-ui`. By hand: `venv/bin/pip install -e '.[ui]'`, then `(cd ui/web && npm ci --ignore-scripts && npm run build)`. Without the page build, the address shows only the API's JSON. The [VS Code extension](#the-vs-code-extension) needs the server, and is a step of its own (Node 22 or later to package it).

`cactus-ui` starts the server if needed and opens the browser, signed in. The first start creates a desktop shortcut that does the same. Closing the browser stops neither the server nor its sessions. At start, the server ends any session whose process was killed; while it runs, it runs the [schedule](cli.md#the-schedule) and, with `channel.commands`, your cactus chat's commands.

The API is on `127.0.0.1:8420`; the page gets a new port at every start, so open it from the shortcut, `cactus-ui` or VS Code.

| Command | What it does |
|---|---|
| `cactus-ui --no-browser` | Start the server only |
| `cactus-ui --port 9000` / `--ui-port 9001` | Another API port / a fixed page port ([a risk](#security)) |
| `cactus-ui --status` | Is the server running? |
| `cactus-ui --stop` | Stop the server and every session it started |
| `cactus-ui --url` | A signed-in address for another browser (once, for five minutes) |
| `cactus-ui --create-shortcut` | Create the desktop shortcut again |
| `cactus-ui --foreground` | Run in the foreground (troubleshooting) |

## Using the Web UI

![The Local sessions page: the bar with the agents, editor and sign-in new sessions get, the Recent cards with Remove from Recent, Timeline, Analysis and Start again, and the selected session's details](images/ui-sessions.png)

The sidebar groups the pages by purpose; the [help assistant](#the-help-assistant) is at its bottom.

| Group | Page | What it holds |
|---|---|---|
| Sessions | **Local** | Sessions on this computer: start, details, stop, start again; agents at their [usage limit](usage-limits.md), what is scheduled |
| | **Remote** | [Remote sessions](remote.md), their templates, the account's settings; what is scheduled |
| Governance | **Permissions** | [Permission requests](permission-requests.md), grants, [session policies](session-policies.md) |
| | **Guardrails** | The container's [network](egress.md), [git](git.md), the agent's [allowed tools](container.md#limiting-the-agents-tools) |
| Observability | **Analysis** | Scans and [reports](reports.md); alerts, and running sessions' spend against their [budget](budget.md) |
| | **Mobile** | [Telegram](telegram.md): pairing, authenticator, companion, session bots |
| Below | **Settings** | Configuration files, AWS access, advanced keys, raw YAML |
| | **Documentation** | These pages |

A count on a page's link says something waits there: requests, alerts, usage limits. Security alerts also show above every page, with **Revoke AWS session** or **Stop session**.

### Each page's settings

- **The bar** under the title holds the page's most-changed settings (Local: agents, editor, how it attaches, sign-in; Remote: template, instance, idle stop; Analysis: scans and live checks…). A choice there is not saved: the next sessions started from this window get it, shown in the start panel's fields and command. **Save as default** writes the page's choices to the file (**Undo** takes it back), **Reset** drops them. Mobile's choices act only once saved.
- **Configure**, the page's last tab, holds the rest of its [configuration keys](configuration.md) (what the bar holds is not repeated), with plain-words labels; an empty field shows the value that applies. Local's has the model and effort of each agent the configuration picks, and of the editor's own AI. Changes wait for **Save**, which checks the file first, and stay while you visit other pages.
- **Configuration**, at the top of the sidebar, is the file every page edits: yours or an [organization's](cli.md#settings-per-organization).

The address names the page and tab (`#/remote/configure`), for bookmarks and links.

### Local and Remote

**New session** and **New remote session** open `cactus start` as a panel, with its **Command** (**Copy**) next to **Start**:

![The start panel: the workspace, the usage-limit choice and Schedule, the chips, two AWS profiles each with its session policy, credentials, ceiling and inline policy, then the AWS options with the escalation guard](images/ui-start-panel.png)

- **Workspace**. Remote: it goes to the instance; a path that does not exist is offered as a [new folder](remote.md#on-a-new-folder) (nothing of yours goes). With **Task**; the start button first reads **Check what is sent**: it shows what goes to the instance, and starts on the next click.
- **One line of chips** for what the bar holds, opened with the bar's choices and changeable for this session: **Configuration** (an organization, `--org`, or **Main config only**), **Agents**, **Editor**, **Attach with** ([how](agents-and-editors.md#how-the-editor-attaches)), and the page's other choices (sign-in; remote: template, **Instance region** `-s remote.region=`, instance, idle stop…). A dot marks a value that is not the configuration's.
- **Model and effort** of each agent the session runs (`-s models=`), under the chips, following the **Agents** and **Editor** chips (a remote session with Kiro or Cursor and no agent: their CLI's): type any model or pick a suggestion, and one of the efforts that agent takes ([models](configuration.md#4-agent-editor-and-the-container)); empty keeps the configuration's.
- **Container**, next to the chips, opens the rest of the container's options: extensions and tools, agent CLI, locked installs, **Limit agent tools**, and (local) **Do not open the editor**.
- **AWS profiles**, each with a [session policy](session-policies.md): Cactus's own (`readonly`, `viewonly`, `netadmin`...: listed as the compact part on scoped credentials and as the AWS policy on a role, the same choice either way), common AWS policies, and under **Custom, saved** the policies you saved (**New custom policy…** pastes one and saves it in `~/.cactus/policies`). **+ Add a policy** puts another one beside it. Under it, a bar counts the session policy's characters as the start will (of 2,048, what is left for requests, and what the guards take of their own layers), or says why the profile would not start; on a role, the inline policy of `AssumeRole` and the policies passed by ARN ([what it counts](session-policies.md#choosing-a-session-policy)). It dims while it counts again. With no profile picked the session gets the configuration's profiles: the start asks first, showing each with its policy, the same count and what its policies allow of IAM's escalation actions (read from their statements, a custom policy's too), and whether the escalation guard is raised for them. **Unrestricted**, beside it, gives the profile no session policy of its own ([`unrestricted`](session-policies.md#cactuss-own-policies)): only the guards narrow it. **Credentials, ceiling and inline policy per profile** adds its **Credentials**, *Scoped* or *Role* (a [cactus role](aws-setup.md#a-cactus-role) by name: empty, the configuration's `role_name`, else the template's `CactusAgentRole`; **Profile role** `/n` on the same line is the profile's own role, or, with a profile in **@**, the role named assumed from it: the [discouraged ways](aws-setup.md#other-roles-not-recommended)), its **Ceiling** ([scoped credentials](session-policies.md#the-ceiling); none, a listed or saved policy, or **Name, ARN or JSON file…**) and an **Inline policy** file. A field that cannot apply is greyed: the ceiling on a role (the role's policy is its ceiling), the inline file beside a saved policy (which is one). What **For all profiles** sets (below) is each row's default, shown as *(all profiles)*. A policy that can rewrite IAM raises the [escalation guard](session-policies.md#escalation-guard), read from its statements as the start reads them (a custom policy with `iam:*` as much as `AdministratorAccess`): the panel opens *AWS* and scrolls to it.
- **For all profiles**, folded at the bottom of *Options › AWS*: the **Region** (`--region`), a **Session policy** for each picked profile with none of its own, the **Credentials** (`-s role_name=`; with **Profile role** `/n`, every profile's own role, `-n`, or with a profile in **@**, the role named assumed from it by each picked profile without a choice of its own), **Ceiling** (`-s ceiling=`) and **Inline policy** (`--policy-file`) of every profile, the picked ones or, with none picked, the configuration's. A choice on a profile's own row takes precedence for that profile, as on the command line: `-p PROFILE:ROLE` over `-s role_name=`, `--policy-file PROFILE=PATH` over `--policy-file PATH`, a ceiling mapping's own entry over its `"*"`. With **No AWS access**, what only applies to AWS (region, requests, guards, ceiling, the AWS budget, the exfiltration guard, the CloudTrail source) is left out of the start and its command.
- Under the workspace, on one line: **At the usage limit**, for a session started now or later: *Ask me* or *Resume at the reset* ([Usage limits](usage-limits.md)); and **Schedule**: tick it to start the session later (*In 1 hour*, *In 3 hours*, a date and time), with a **First instruction** for a local one ([Scheduling a session](usage-limits.md#scheduling-a-session)).
- **Options**: every other `cactus start` option in tabs (AWS, Network, Git, Analysis and budget, More), for this session only: an empty field keeps the configuration's value, **Reset all** goes back. In Analysis and budget, the level, model, notifications and the CloudTrail source its scans and live monitoring use ([when they apply](reports.md#when-the-settings-apply)): LookupEvents in each account, or Athena on the organization trail when the chosen **Configuration** has a log archive account ([one per organization](reports.md#events-from-athena)). In Network, the [exfiltration guard](egress.md#exfiltration-guard) (Off, Organization, Account; Account by default with the allowlist), since copies inside AWS bypass the allowlist.

A start the server refuses keeps the panel as you set it, with the reason; when a setting of this session fixes it, a button under the reason sets it (a remote start refused because `remote.mobile_signin` needs the companion: **Start without the phone sign-in**, `-s remote.mobile_signin=false`). Closing the panel any way but **Cancel** (✕, Escape, a click outside it, another page) keeps what it holds as a draft: **New session** opens it again, as does **Reopen** in the box at the bottom of the window, on every page; **Discard** forgets it. A draft lives in the page until you reload it.

Local lists running sessions, then each workspace's latest run, as cards shaped like Remote's: the state, the access, and **Timeline**, **Analysis** (its [report](reports.md)), **Stop** or **Start again**. Closing the editor's window does not stop a session (the agent may still be at work, and a window reload closes it too): **Reopen editor** opens it again on the same container, until the session is stopped. A yellow **permission request** opens *Permissions*, where it is answered. **Remove from Recent** takes a finished one off the list (with the earlier runs it stands for, counted on the card; a run removed from Recent before is not one of them and stays where it is) until that workspace runs again with the same access. It asks first: **Remove from Analysis too**, and **Also delete its analysis, logs and journal from disk**, both off; with neither, nothing is deleted and *Analysis* still has its report. Details show access, credential expiry, [budget](budget.md) use, the agent's usage limit, the git review, and *Stop*, *Start again*, **Continue on a remote instance…**.

![Changing a running session's AWS access: the note on what applies at once, the profile and its policy, the permissions saved for the workspace, the AWS options, and Apply to the running session (made-up data)](images/ui-change-running.png)

**Changing a running session**: the gear on a running card, or **AWS access…** in its details, opens the start panel on the options the session started with, showing only what applies at once:

| Tab | Changes at once |
|---|---|
| *Options › AWS* | The profiles (add or remove one), each one's credentials, session policy, ceiling and inline policy, the region, the escalation and destructive guards |
| *Options › Network* | The exfiltration guard; with the allowlist, its allowed and denied hosts and the package registries (the proxy reads its list at each connection; hosts you approved earlier stay) |
| *Options › Git* | The identity, the HTTPS tokens (a new host also joins the allowlist), the SSH key, the settings carried from your git config, the branches clone mode may push back (git reads its config and tokens at each command) |

**Apply to the running session** reads the new tokens and issues the new credentials before anything changes: if a token cannot be read or a credential is refused, the session keeps what it had. Then the credential files, the container's AWS config, git's files and the allowlist are replaced, the agent's instructions rewritten, and the change recorded (timeline: *AWS access changed by the user*); grants carry over, and *Start again* starts with the new options. **Claude Code is told** what changed with the answer to its next prompt or tool call (as it is when you take a grant back or revoke the session's AWS credentials); Codex reads the rewritten instructions at its next start only. As when a grant is taken back, a copy of earlier scoped credentials keeps the earlier permissions until it expires (30 minutes at most; a cactus role's are revoked at once), which the note says (or that nothing changes, when no profile's access does). A permission request still pending for a profile you remove is answered as denied, since nothing could grant it any more. Everything else (agents, editor, container, the network mode, clone mode, analyses, budget, `mcp_only`, permission requests) is fixed when the container starts and is not offered: stop the session and use **Modify options and start**. A session started from a terminal changes only at its next start.

Remote has a card per session with its state (*starting*, *running*, *stopped*, *continues 07:30*, *brought back*, *failed*) and its actions: **Stop and bring back**, **Continue…**, **Bring back**, **Apply**, **Terminate**, and **Edit and start again…**, which opens the start panel with the options that session started with (its task included), to change and start a new remote session. Once its records are back on your computer, **Timeline** shows the [session timeline](#session-timeline) and **Analysis** opens its report. A terminated session keeps its card (the latest ten, under *Terminated*), as finished local sessions do, with both when its records were brought back before it was terminated; **Remove** takes it off, asking the same as Local's. **Templates** edits `remote.templates`; **Configure** has the account, **Set up…** and **Clean up…**.

**Scheduled**, on Local and Remote, lists what is set for later (**Cancel**) and, folded, what the last ones did; it says when no cactus process runs the schedule. An agent at its usage limit shows a banner on Local: **Resume at …**, **Other time…**, **Not now**. A running local session's **Instruction…**, a remote session's **Continue…** and a resume each take a time when **Schedule** is ticked.

### Session timeline

**Timeline**, on a session's card and in its details (a remote session's once its records are back), puts the session on one time axis:

![A session's timeline: the chat, the AWS calls with a denied one, the requests (approved, given back, the access changed) and a refused host, on one axis, then the list below (made-up data)](images/ui-timeline.png)

| Lane | Shows |
|---|---|
| Chat | Your messages, the agent's replies and tool calls (not their output), from the [journal](reports.md#the-chat-journal) |
| AWS calls | CloudTrail events once the session is [scanned](reports.md#getting-a-report) (the timeline never calls AWS; **Scan now** after it ends). Denied calls are red diamonds |
| Requests | [Permission requests](permission-requests.md) when answered, and those waiting; permissions the agent gave back, and changes you made to the session's AWS access while it ran |
| Refused | Hosts the [allowlist](egress.md) refused, tool calls `allowed_tools` refused |

Click a point to find it in the list below; lane chips, **Denials only**, the search box and per-tool chips filter both. It refreshes while the session runs.

### Governance, Observability, Settings

![A request approved on Permissions, then a session's report on Analysis: verdict, counts, findings (made-up data)](images/ui-permissions-analysis.gif)

- **Permissions**: each request with its reason, statements, warnings, review and Access Analyzer findings: **Approve**, **Always**, **Edit**, **Deny**. **Granted to running sessions** takes grants back, and lists what the agent **gave back** on its own. **Saved for workspaces**: what was approved with **Always**, by workspace and profile, to remove ([why it matters](permission-requests.md#taking-permissions-back)). **Configure**: session policies, escalation guard, request checks.
- **Guardrails**: **Network** (with the exfiltration guard), **Git** (identity, tokens, clone mode, branches), **Agent's tools**.
- **Analysis**: **Scan** with the bar's choices (level, model, CloudTrail source, notify), as `cactus scan` with its options; **Evidence only, no model**, above the list, is `--no-analysis`. Read the report. **Remove** takes a finished session out of Analysis and Recent; its records stay on disk unless you tick **Also delete its analysis, logs and journal from disk**. **Monitoring**: the alerts, and each running session's tokens and AWS spend against its budget. **Configure**: what the bar does not hold, such as Athena's table.
- **Mobile**: **Status** pairs Telegram, the authenticator and the companion; **Configure** says what reaches your phone.
- **Settings**: **Configuration files** (**Use for new sessions**, a new organization, **Delete**), **AWS access**, **Advanced**, **Raw YAML**; **Updates** is at the bottom of the sidebar. **Find a setting** searches every key and opens its page.
- **Documentation**: the search lists matching titles, then sections holding every word typed (as the start of a word).

## The help assistant

**Ask the assistant** answers questions about Cactus, in any language, from this documentation and Cactus's own source, with links to its sources. It answers nothing else, and never how to get around Cactus's controls.

- **Runs on** the analyses' engine: Claude in the [analysis sandbox](reports.md#which-model-runs-the-analyses), Sonnet unless `assistant_model` names another (`haiku` answers faster), or Codex at medium effort; Amazon Nova Lite with `analysis.engine: bedrock`. The first question may build the sandbox image.
- **Reads the source** too (`assistant_code: true`, the default): the excerpts of Cactus's code that best match the question, from the files git tracks in your Cactus checkout, which are the code published on GitHub at the version you installed. Nothing is fetched from the network and your own workspaces are never read. `assistant_code: false` sends the documentation only.
- **Is sent** your question, the last turns, matching documentation sections and source excerpts; no session data, configuration or credentials. Do not paste secrets.
- Only the page keeps the conversation, until you reload or *Clear*. `assistant: false` (*Settings › Advanced*) hides it; `assistant_model` and `assistant_code` are there too.

## The VS Code extension

```bash
cd ui/vscode-extension
npm install
npm run package                                 # writes cactus-<version>.vsix
code --install-extension cactus-*.vsix          # or: cursor / kiro --install-extension cactus-*.vsix
```

With an older Node (Ubuntu 24.04 ships 18): `npx -p node@22 -- node node_modules/@vscode/vsce/vsce package`. Cursor and Kiro take the same file (tested in VS Code only).

It calls the API at `cactus.apiUrl` (default `http://127.0.0.1:8420`, loopback only) with the token in `~/.cactus/api-token`; **Cactus: Start API Server** starts the server. From Windows with the server in WSL: [Platforms](platforms.md#the-web-ui-and-the-extension-from-windows).

| View | What it does |
|---|---|
| Local Sessions | Start a session in the open folder (*Customize…* for other options, [clone mode](git.md#clone-mode) included), stop it, details |
| Permissions | Approve, always, edit or deny, from the list or the notification |
| Reports | **Scan Session…** and open the report |

Alerts offer **Revoke AWS session** or **Stop session**; a usage limit, **Resume at …**, **Resume at…** (`18:30`, `+2h`, `now`) or, set by itself, **Cancel resume**. **Cactus: Open Web UI Page…** (also in each view's *…* menu) opens any Web UI page, by the groups of its sidebar; **Cactus: Edit Config File** opens the settings file.

## Updating

[`./install.sh --update`](updating.md) reinstalls the package and rebuilds the page. Then rebuild the extension and restart the server:

```bash
(cd ui/vscode-extension && npm ci && npm run package && code --install-extension cactus-*.vsix --force)
cactus-ui --stop && cactus-ui                           # then reload the page
```

Both front ends say when their version differs from the server's. After reinstalling the extension, run **Developer: Reload Window**.

## Security

- **Every call needs a token**: on some engines, containers reach `127.0.0.1`. Programs running as you can read it, as they can your SSO cache.
- **`--ui-port`** fixes the page's port, losing the new port at each start that keeps the token from a page left on an old address.
- **On a shared Linux machine**, another user can glimpse the browser's one-time sign-in code: mount `/proc` with `hidepid=2`, or do not run the Web UI there.

*How it works and why:* [The Web UI and its tokens](design/overview.md#the-web-ui-and-its-tokens).
