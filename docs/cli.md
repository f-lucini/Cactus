# Using the terminal

Everything Cactus does is in the `cactus` command; the [Web UI](ui.md) runs the same code. `cactus` alone lists the commands; `cactus <command> -h` shows a command's manual.

<!-- cards -->
- ⌨️ [Start a session](#starting-a-session): profiles, policies and options in one command.
- 🔁 [Continue a session](#continuing-a-session): after a usage limit, or a remote session later.
- 📊 [Scan](#scanning-a-session): the activity report of a finished session.
- 🪪 [Several accounts](#working-with-several-accounts): a policy per profile.

| Command | What it does |
|---|---|
| `cactus <workspace>` or `cactus start <workspace>` | [Starts a session](#starting-a-session) and keeps it running (credentials, requests) until you stop it |
| `cactus start --continue <workspace\|id>` | [Carries a session on](#continuing-a-session): a local one after its usage limit, a remote one on its instance |
| `cactus stop <workspace>` | [Stops it](#stopping-a-session) from any terminal, or cleans up after a process that died |
| `cactus status` | The Cactus version and the sessions running now: local ones (agent, editor, AWS access) and remote ones whose work has not come back. From this computer's records, without an AWS call |
| `cactus shell <workspace> [command]` | A shell in the running session's container, or a command there such as the agent's CLI ([without an editor](#without-an-editor)) |
| `cactus schedule [list\|run\|cancel <target>]` | [What is scheduled](#the-schedule), and the process that runs it |
| `cactus scan [<session id>]` | [The activity report](#scanning-a-session); without an id, the recent sessions |
| `cactus setup …` | [The optional Athena table](aws-setup.md); `setup remote` prepares [remote sessions](#setting-up-aws), `setup channel` [Telegram](#telegram) |
| `cactus settings [KEY[=VALUE]]` | [Shows or changes the configuration](#settings-from-the-terminal) |
| `cactus sweep [-n] [--days N] [--all]` | Removes the work images no session can use or used lately, after listing them ([Disk space](container.md#disk-space)); records and folders stay |

Updating Cactus is the install script's job: `./install.sh --update` in the Cactus folder ([Updating](updating.md)).

One session per workspace at a time; never two nested ones ([below](#several-sessions-at-once)).

## Starting a session

```bash
cactus ~/proj                                   # the configuration's profiles and policies (default: `default`, read-only)
cactus ~/proj -p dev=poweruser -p prod          # dev with PowerUserAccess, prod as configured
cactus ~/proj -p 'dev-*=readonly' -p 'dev-*=AWSLambda_FullAccess' --policy-file 'dev-*=~/extra.json'
cactus ~/proj -p none --egress allowlist        # no AWS credentials; only allowed hosts
cactus ~/proj --git token=github.com --scan after=5,every=15 -b tokens=500000,aws=5
cactus ~/proj --ide none                        # no editor: a shell in the container from another terminal
```

Options override the [configuration](configuration.md) for this session. Cactus shows the plan and waits for `y`:

```
Profile       Account       Scoped from                                   Session policies (named)          Inline
dev-payments  111111111111  AWSReservedSSO_Dev_.../jane.doe   readonly (cactus), AWSLambda_FullAccess  /home/me/extra.json
prod-a        222222222222  AWSReservedSSO_Read_.../jane.doe  readonly (cactus)                        -
```

The session gets at most what each profile can do itself: Cactus scopes the profile's own temporary credentials down ([Setting up AWS](aws-setup.md)).

### Options

| Option | Meaning |
|---|---|
| `-p`, `--permission PROFILE[=POLICY]` | A profile and its session policy. Repeatable ([below](#the--p-option)) |
| `-r`, `--role ROLE` | A [cactus role](aws-setup.md#a-cactus-role) for every profile, instead of your credentials scoped down (`role_name`; `none`: scoped) |
| `-a`, `--ask-access true\|false` | Let the agent [ask for permissions](permission-requests.md) (default `true`) |
| `-g`, `--escalation-guard off\|low\|medium\|high` | The [escalation guard](session-policies.md#escalation-guard) |
| `-b`, `--budget KEY=VALUE,…` | [Budget](budget.md): `tokens=N`, `aws=USD` (needs live monitoring), `0` for none; `enforce=true` stops the session or its AWS access instead of alerting |
| `-w`, `--with KEY=VALUE,…` | `tool=PACKAGE` (Ubuntu, in the [tools image](container.md)), `ext=publisher.name`; `tool=-terraform`, `tool=-aws-cli`, `ext=-ms-vscode.live-server` leave a built-in one out |
| `-s`, `--set KEY=VALUE` | Any configuration key ([below](#changing-a-setting-for-one-session)) |
| `-c`, `--config PATH` | Configuration file |
| `-y`, `--yes` | Do not ask to confirm the policies or a new workspace |
| `--agent claude-code\|codex\|none` | The [agent](agents-and-editors.md); both: `claude-code,codex`; `none`: the editor's own AI (default with Cursor and Kiro) |
| `--ide NAME[,attach=WAY]\|none` | The editor, `vscode` (default), `cursor` or `kiro`, and how it attaches: `attach=ssh` (default) or `attach=dev-container`, which forwards your SSH agent and credentials ([how](agents-and-editors.md#how-the-editor-attaches)); `none`: no editor ([below](#without-an-editor)) |
| `--egress MODE,KEY=VALUE,…` | [Network](egress.md): `open` or `allowlist`; `allow=`, `deny=`, `undeny=HOST`; `packages=false`; `upstream=http://HOST:PORT`, `upstream_credentials=FILE` (`USER:PASSWORD`); `exfiltration=off\|org\|account`: the [exfiltration guard](egress.md#exfiltration-guard) (default `account` with the allowlist, `off` without) |
| `--git KEY=VALUE,…` | [Git](#the---git-option) in the container |
| `--scan KEY=VALUE,…` | `after=MINUTES`: a [report](reports.md) after the session; `every=MINUTES` (5 to 240): reviews while it runs; `0`: off |
| `--policy-file [PROFILE=]PATH` | An inline JSON policy replacing the configuration's, for the matching profiles (all without `PROFILE=`, except those given a saved policy with `-p`) |
| `--region REGION` | STS region (default: the profile's) |
| `--org NAME` | [Organization settings](#settings-per-organization) (default: the Web UI's choice; `''`: none) |
| `--remote` | Run on an EC2 instance, the agent alone on `--task` ([Remote sessions](remote.md)); with `--continue`, the workspace's last conversation, stopping a running session once you confirm |
| `--continue` | [Carry a session on](#continuing-a-session) instead of starting one |
| `--at TIME` | `HH:MM`, `+2h`, `now`, or a date and time (`2026-10-20T07:30`), up to 8 days ahead: with `--continue`, when it goes on; without, a new session [scheduled](#the-schedule) |
| `--task TEXT\|@FILE` | The agent's instruction (`@FILE`: read from that file): a remote or scheduled session's first, a continued one's next |
| `--template NAME` | `--remote`: a template of `remote.templates` (repositories, image, tools, setup); default `remote.template` ([Templates](remote.md#templates)) |
| `--new-folder` | `--remote`: `<workspace>` is a new folder, made here only when the work comes back (a bare name goes under `remote.folders`); nothing of this computer's is sent ([On a new folder](remote.md#on-a-new-folder)) |

### The -p option

- **PROFILE**: a name or glob from `~/.aws/config`. `-p none`: no AWS credentials (with `auth: bedrock`, only the agent's profile); git and the editor still work.
- **PROFILE** is scoped from its temporary credentials: an SSO permission set, a role it switches to (`role_arn`), a `credential_process`; for an IAM user, a session token of the access keys, which without MFA cannot call IAM ([Your permissions](aws-setup.md#your-permissions)).
- **=POLICY**: `readonly` or `viewonly` (Cactus's compact read-only and view-only policies), `unrestricted` (no session policy of its own: the guards only; [Cactus's own](session-policies.md#cactuss-own-policies)), `poweruser`, `admin`, a managed policy name or an ARN, or a JSON file of your own (`=~/.cactus/policies/mine.json`, the Web UI's saved policies), never beyond what the profile itself can do. Its document is copied into the session policy, which holds 2,048 characters: AWS's `ReadOnlyAccess`, `ViewOnlyAccess` or `SecurityAudit` never fit. Without it, the configuration's applies (`readonly` by default).
- **:ROLE**: a [cactus role](aws-setup.md#a-cactus-role) for this profile only (`-p dev:CactusAgentRole=poweruser`); `:none`, its own credentials scoped, whatever the configuration says. The Web UI's **Credentials, ceiling and inline policy per profile** sets the same.
- **Which wins**: what names one profile wins over what is given for all of them. `-p dev:ROLE` over `-r` and `role_name` (but `roles:` in the file over `-r`), `--policy-file dev=…` over the bare `--policy-file`, a `ceiling:` entry for `dev` over its `"*"`. A saved policy (`-p dev=mine.json`) is an inline policy itself: the bare `--policy-file` leaves it alone, and `--policy-file dev=…` beside it is refused.

### The --git option

| Item | Meaning |
|---|---|
| `token=HOST` | Only these hosts' `git.credentials` tokens (`none`: none). With the allowlist, a host without its token stays reachable |
| `identity=host\|none\|Name <email>` | The commit identity (quote it: `--git 'identity=Ada <ada@example.com>'`) |
| `ssh_key=false` | Leave `git.ssh_key` out |
| `host_config=KEY` | One more key of your own git config |
| `clone=true`, `push_branches=GLOB` | [Clone mode](git.md#clone-mode), and the branches it may push back (replaces the configuration's) |

### Changing a setting for one session

`-b`, `-w`, `--ide`, `--egress`, `--git` and `--scan` take comma-separated items, or repeated ones (`-w tool=jq -w tool=ripgrep`); any other key of their section works as with `-s` (`--scan level=low` is `-s analysis.level=low`).

`-s KEY=VALUE` sets any [configuration](configuration.md) key, dotted (`egress.packages`); `KEY+=VALUE` adds to a list. VALUE is YAML (`true`, `[a, b]`, `{name: Ada}`); text YAML cannot read, such as `*.example.com`, stays as is; empty means the default. An unknown top-level key is an error here (in the file, a warning). The dedicated options win. For every session, use [`cactus settings`](#settings-from-the-terminal).

```bash
cactus ~/proj -s 'policy_validation.critical_actions+=s3:DeleteBucket'
cactus ~/proj -s 'git.credentials+={host: gitlab.example.com, token_file: ~/.tokens/gitlab}'
cactus ~/proj --egress 'undeny=*.execute-api.*.amazonaws.com'    # read the warning first
```

Before an `undeny`, read [AWS names refused by default](egress.md#aws-names-refused-by-default).

### Without an editor

`--ide none` starts the session and its container without an editor: the agents run from their CLI (`agent_cli` is on), and nothing of the editor's is installed or downloaded. Once it runs, a box shows the commands to run from another terminal:

```
┌────────────────────────────────────────────────────────────────────────────────────┐
│ A shell in the container, from another terminal:                                   │
│   cactus shell /home/me/proj                                                       │
│   cactus shell /home/me/proj claude   (the agent)                                  │
│ Its prompt says [cactus container]. This terminal is the host's: cactus asks here. │
└────────────────────────────────────────────────────────────────────────────────────┘
```

`cactus shell <workspace>` opens a shell in the running session's container, as the agent's user, in the session's folder; with a command (`claude`, `codex --resume`), it runs that instead. It works with an editor too, on WSL, Linux and macOS.

Keep the two apart: the container's shell prompt starts with a green `[cactus container]`; the session's terminal, which stays on your machine, asks its questions (permission requests, alerts, budget) with `cactus (host)` in front. With `--ide none,attach=dev-container` Cactus does not start the container: an editor's Dev Containers does when it opens the folder, or `devcontainer up --workspace-folder <folder>`.

## Stopping a session

`Ctrl+C` in the session's terminal, the Web UI, or `cactus stop <workspace>` from any terminal. For a [remote session](remote.md#bringing-the-work-back) (by id, or by workspace when no local session runs there), its work and records come back after asking, and the instance is terminated: `--discard` brings nothing back, `-y` does not ask.

## Continuing a session

`cactus start --continue <target>` carries a session on as it started, with its own settings and policies. The target says which:

| Target | What happens |
|---|---|
| A workspace where a local session runs, or that session's id | Its agent, stopped at its plan's [usage limit](usage-limits.md), resumes when the limit resets, or `--at` a time |
| A remote session's id, or its workspace when no local session runs there | The remote session goes on on its stopped instance, now or `--at` a time ([Continuing a session on its instance](remote.md#continuing-a-session-on-its-instance)) |
| A workspace, with `--remote` | Its last local conversation is carried to a new [remote session](remote.md) (a running session is stopped first, once you confirm) |

```bash
cactus ~/proj --continue                          # resume the agent when its limit resets
cactus ~/proj --continue --at 18:30               # or +2h, now, a date and time (2026-10-20T07:30)
cactus r20261019-213000-a1b2c3 --continue --at 07:30 --task "Now update the docs"
cactus ~/proj --remote --continue --task @next.md
```

It takes `--at`, `--task` (the instruction; default: carry on, after a usage limit `resume.message`), `-y`, `-c` and `--org`; any option that would shape a new session is refused. A local session's own process applies the resume within seconds. A remote continuation shows the plan and asks first; continuing now cancels a time set before.

With Cursor or Kiro and no agent, `--at` resumes their CLI's latest conversation in the container, if you use it there: Cactus cannot tell their limit, so the time is yours.

## The schedule

Scheduled continuations and new sessions scheduled with `--at` (or in the Web UI, [Scheduling a session](usage-limits.md#scheduling-a-session)) are kept in `~/.cactus/schedule.json` and run by one cactus process on this computer: `cactus-ui`'s server, or `cactus schedule run`, which also reads your cactus chat's [commands](telegram.md#commands-in-your-cactus-chat) (`channel.commands`). `cactus schedule run` starts new remote sessions but not local ones (their permission requests are answered in the Web UI, so only `cactus-ui`'s server starts them). `Ctrl+C` stops it. A resume set on a running local session is held by that session's own process.

```bash
cactus ~/proj --at 07:00 --task "Run the test suite and fix what fails"      # a new local session (cactus-ui)
cactus ~/proj --remote --at +3h --task @task.md                             # a new remote session
```

| Command | What it does |
|---|---|
| `cactus schedule` (`list`) | The jobs (scheduled, running, done, failed, missed, cancelled), and the resumes set on running local sessions |
| `cactus schedule run [-c PATH]` | Runs the schedule until stopped; refused while another process runs it |
| `cactus schedule cancel <target>` | Cancels a job by its id, or what is scheduled for a remote session's id, a local session's id or a workspace (a local session's resume too) |

A job runs at its time, or when a runner starts up to 24 hours later (*ran late*); later still, it is missed. Each outcome is a notification.

## Scanning a session

`cactus scan` lists recent sessions; `cactus scan <session id>` writes one's [report](reports.md).

| Option | Meaning |
|---|---|
| `--no-analysis` | Evidence and rule-based findings only, no model |
| `--level critical\|medium\|low` | How much to report (default `critical`); `low` adds read events |
| `--athena true\|false` | The organization trail through Athena, not CloudTrail LookupEvents |
| `--engine claude\|codex\|bedrock` | The agent's CLI in the sandbox, or Amazon Nova on `analysis.profile` |
| `--no-notify`, `--build` | No notification; rebuild the analysis image |
| `--org NAME`, `-c PATH` | As for `start` |

## Telegram

`cactus setup channel` pairs your bot (`--totp`: and an authenticator; `--totp-starts`: its entry for starting instances from the chat; `--new`: a new bot token); `cactus setup channel test` sends a test message; `companion` hosts and pairs the sign-in companion (`--new`: a new key); `bots` lists the session bots (`--add`: make one more now, for sessions at the same time; `--cleanup`: give up the unused ones). See [Telegram](telegram.md).

## Setting up AWS

`cactus setup`: [the Athena table](aws-setup.md#setup-options), optional; sessions need nothing deployed. `cactus setup remote`, in the account of `remote.profile` ([Remote sessions](remote.md)):

| Command | What it does |
|---|---|
| `--prepare [--network config\|public\|private]` | Makes once what sessions need; `public` or `private`: a VPC of Cactus's, its subnet written to your settings. The options below cost money and are off by default |
| `--prepare --keep-nat`, `--keep-disk-key` | Keep the private network's NAT gateway (else one is made at each start), or one disk key for every session (else one per session) |
| `--prepare --image [--image-agents A,B]` | An image (AMI) with the tools images of these agents (`claude-code`, `codex`, `editor`; default: your settings') |
| `--prepare --image --image-template NAME` | An image for that [template](remote.md#templates), from its `base` and with its `tools`, kept apart from the general one |
| `--cleanup` | Lists what Cactus keeps there, with its cost, and removes what no session needs |

## Settings from the terminal

`cactus settings` reads and changes `~/.cactus/cactus.yaml` (or `-c PATH`, or with `--org NAME` that organization's file), the file the Web UI's **Settings** edit:

```bash
cactus settings                                   # the file's path and content
cactus settings agent egress.mode                 # a key's value, or its default
cactus settings agent=codex egress.mode=allowlist # set keys
cactus settings 'egress.allow+=example.com'       # add to a list
cactus settings region=                           # remove a key: its default applies
cactus settings -e                                # edit it in $VISUAL or $EDITOR
```

Keys and values are written as with [`-s`](#changing-a-setting-for-one-session). The whole file is checked as a start checks it before anything is written, so a refused value never lands. Setting a key rewrites the file without its comments, after asking (`-y`: do not ask); `-e` keeps the file as you type it, and offers it again if it does not pass.

[Canaries](canaries.md) (experimental) are set here too. With a `canaries` key (`cactus settings canaries`, `'canaries.host.user_files+=~/.aws/config'`), the host lines the file asks for, or no longer wants, are then shown file by file and written only if you answer `y`; `--new-canary-token` does the same with a new token.

## Working with several accounts

Map a policy to each host profile; the first match wins. The file is `~/.cactus/cactus.yaml` (or `--config`), on your machine only, edited by the Web UI's **Settings** ([Configuration](configuration.md), [examples/cactus.yaml](../examples/cactus.yaml)).

```yaml
profiles: [dev-payments, dev-orders, "prod-*"]
policies:
  default: {managed: [readonly]}
  rules:
    - {match: "prod-*", managed: [AmazonS3ReadOnlyAccess]}
    - {match: "dev-*", managed: [readonly, AWSLambda_FullAccess]}
```

Each profile becomes a container profile of the same name (`aws --profile dev-orders …`); `default_profile` makes one the container's `[default]`. `-p PROFILE=POLICY` comes before the file's rules. Each profile's own permissions stay the ceiling, unless `ceiling:` ([Session policies](session-policies.md#the-ceiling)) or a [cactus role](aws-setup.md#a-cactus-role) narrows it.

## Settings per organization

A file in `~/.cactus/orgs/`, laid over the main configuration, holds what differs: usually profiles, policies and the log archive account. `cactus setup --org <name>` writes one. Use it with `--org acme` on `start` or `scan`; without `--org`, the one selected in the Web UI's **Settings** (**Use for new sessions**) applies, and `--org ''` uses the main configuration alone.

## Several sessions at once

Sessions on different workspaces each get their own credentials, container, network and agent home. What passes between them is what one writes and another runs:

| What is shared | What Cactus does | What you do |
|---|---|---|
| **Nested workspaces** (`~/proj`, `~/proj/api`): the outer could plant a git hook run with the inner's access | Refuses the second | Two clones, or [clone mode](git.md#clone-mode) |
| **A repository both can push to**: others run what one pushed | Warns when tokens overlap; lists moved branches at stop | Separate tokens, protected branches, clone mode |
| **The workspace's agent and editor files** (`.claude/`, `.mcp.json`, `.vscode/tasks.json`, `.cursor/`, `.kiro/`), obeyed on your machine | Lists changed ones at stop | Look before opening the folder outside Cactus |
| **The agent's home** (per workspace): hooks, MCP servers, permissions, instructions | Lists them at start, changes at stop and in [live monitoring](reports.md#live-monitoring) | Review them, or delete all but the login (`.credentials.json`, `auth.json`) in `~/.cactus/workspaces/<hash>/claude-data` or `codex-data` (the start prints the hash) |
| **AWS resources others run** (function code, images, SSM documents and parameters, build projects, pipelines, launch templates) | Reports mark *code or settings that other principals run* | Keep them out of less trusted sessions' policies |
| **The agent's sign-in** | Shared by every workspace ([Agent sign-in](sign-in.md)) | |
| **Docker's default bridge**, when the session's own network cannot be made | Says so, in the terminal and as a notification | Stop, and start again once it can |

Design: [Sessions side by side](design/container.md#sessions-side-by-side).
