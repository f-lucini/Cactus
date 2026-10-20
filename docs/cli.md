# Using the terminal

Everything Cactus does is in the `cactus` command; the [Web UI](ui.md) runs the same code. `cactus <command> -h` lists a command's options.

| Command | What it does |
|---|---|
| `cactus <workspace>` or `cactus start <workspace>` | [Starts a session](#starting-a-session) and keeps it running (credentials, requests) until you stop it |
| `cactus stop <workspace>` | [Stops it](#stopping-a-session) from any terminal, or cleans up after a process that died |
| `cactus resume <session\|workspace>` | [Resumes the agent](#resuming-after-a-usage-limit) stopped at its usage limit, when it resets or at a time |
| `cactus continue <remote id\|workspace>` | [Continues a remote session](#continuing-a-remote-session) on its stopped instance, now or at a time |
| `cactus schedule [list\|run\|cancel <job>]` | [The continuations scheduled](#the-schedule), and the process that runs them |
| `cactus scan [<session id>]` | [The activity report](#scanning-a-session) of a finished session; without an id, the recent sessions |
| `cactus channel setup\|test\|companion\|bots` | [Telegram](#telegram) on your mobile device |
| `cactus setup …` | [Deploys the roles](aws-setup.md); `cactus setup remote …` prepares [remote sessions](#setting-up-aws) |
| `cactus update [--check] [-y] [-c PATH]` | Installs a newer release once you say yes, after checking its signature; `--check` only says whether one exists ([Updating](updating.md)) |

One session per workspace at a time; never two nested ones ([below](#several-sessions-at-once)).

## Starting a session

```bash
cactus ~/proj                                   # the configuration's profiles and policies (default: `default`, read-only)
cactus ~/proj -p dev=poweruser -p prod          # dev with PowerUserAccess, prod as configured
cactus ~/proj -p 'dev-*=readonly' -p 'dev-*=AWSLambda_FullAccess' --policy-file 'dev-*=~/extra.json'
cactus ~/proj -p none --egress allowlist        # no AWS credentials; only allowed hosts
cactus ~/proj --git token=github.com --scan after=5,every=15 -b tokens=500000,aws=5
```

Options change the [configuration](configuration.md) for this session. Cactus shows the plan and waits for `y`:

```
Profile       Account       Role               Session policies (managed)            Inline
dev-payments  111111111111  CactusAgentRole    ReadOnlyAccess, AWSLambda_FullAccess  /home/me/extra.json
prod-a        222222222222  CactusProdViewOnly job-function/ViewOnlyAccess           (deny sts:AssumeRole* only)
```

### Options

| Option | Meaning |
|---|---|
| `-p`, `--permission PROFILE[:ROLE][=POLICY][/n[@SOURCE]]` | A profile and its session policy. Repeatable ([below](#the--p-option)) |
| `-r`, `--role ROLE` | The role assumed in every profile (default `CactusAgentRole`) |
| `-n`, `--no-role` | Every profile assumes its own role ([without the cactus role](#without-the-cactus-role)); the configuration's `no_role` entries and `-p …/n@SOURCE` keep theirs |
| `-a`, `--ask-access true\|false` | Let the agent [ask for permissions](permission-requests.md) (default `true`) |
| `-g`, `--escalation-guard off\|low\|medium\|high` | The [escalation guard](session-policies.md) |
| `-b`, `--budget KEY=VALUE,…` | [Budget](reports.md#session-budget): `tokens=N`, `aws=USD` (needs live monitoring), `0` for none; `enforce=true` stops the session or its AWS access instead of alerting |
| `-w`, `--with KEY=VALUE,…` | `tool=PACKAGE` (Ubuntu, in the [tools image](container.md)), `ext=publisher.name` (editor); `tool=-terraform`, `tool=-aws-cli`, `ext=-ms-vscode.live-server` leave a built-in one out |
| `-s`, `--set KEY=VALUE` | Any configuration key ([below](#changing-a-setting-for-one-session)) |
| `-c`, `--config PATH` | Configuration file |
| `-y`, `--yes` | Do not ask to confirm the policies or a new workspace |
| `--agent claude-code\|codex\|none` | The [agent](agents-and-editors.md); both: `claude-code,codex`; `none`: the editor's own AI (default with Cursor and Kiro) |
| `--ide vscode\|cursor\|kiro` | The editor (default VS Code) |
| `--attach ssh\|dev-container` | How it attaches: over SSH (default), or with VS Code's or Cursor's Dev Containers, which forwards your SSH agent and credentials ([how](agents-and-editors.md#how-the-editor-attaches)) |
| `--egress MODE,KEY=VALUE,…` | [Network](egress.md): `open` or `allowlist`; `allow=`, `deny=`, `undeny=HOST`; `packages=false`; `upstream=http://HOST:PORT`, your network's proxy |
| `--git KEY=VALUE,…` | [Git](#the---git-option) in the container |
| `--scan KEY=VALUE,…` | `after=MINUTES`: a [report](reports.md) after the session; `every=MINUTES` (5 to 240): reviews while it runs; `0`: off |
| `--policy-file [PROFILE=]PATH` | An inline JSON policy replacing the configuration's, for the matching profiles (all without `PROFILE=`) |
| `--region REGION` | STS region (default: the profile's) |
| `--org NAME` | [Organization settings](#settings-per-organization) (default: the Web UI's choice; `''`: none) |
| `--no-ide` | Do not open the editor: open it yourself or with the `devcontainer` CLI (Kiro's container still starts) |
| `--remote`, `--task TEXT`, `--task-file PATH`, `--continue` | Run on an EC2 instance, the agent alone on the task; `--continue`: the last conversation, stopping a running session once you confirm ([Remote sessions](remote.md)) |
| `--template NAME` | `--remote`: a template of `remote.templates` (repositories, image, tools, setup); default `remote.template` ([Templates](remote.md#templates)) |
| `--new-folder` | `--remote`: `<workspace>` is a new folder, made here only when the work comes back: a bare name goes under `remote.folders`. Nothing of this computer's is sent ([On a new folder](remote.md#on-a-new-folder)) |

### The -p option

- **PROFILE**: a name or glob from `~/.aws/config`. `-p none`: no AWS credentials (with `auth: bedrock`, only the agent's profile); git and the editor still work.
- **=POLICY**: `readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit`, a managed policy name or an ARN, within the role's ceiling. Without it, the configuration's (`ReadOnlyAccess` by default).
- **:ROLE**: the role to assume in that account instead of `CactusAgentRole`.
- **/n**: the profile's own role, or with `:ROLE` that role of its account; **/n@SOURCE**: assumed from the host profile `SOURCE` ([without the cactus role](#without-the-cactus-role)).

### The --git option

| Item | Meaning |
|---|---|
| `token=HOST` | Only these hosts' `git.credentials` tokens (`none`: none). With the allowlist, a host without its token stays reachable |
| `identity=host\|none\|Name <email>` | The commit identity (quote it: `--git 'identity=Ada <ada@example.com>'`) |
| `ssh_key=false` | Leave `git.ssh_key` out |
| `host_config=KEY` | One more key of your own git config |
| `clone=true`, `push_branches=GLOB` | [Clone mode](git.md), and the branches it may push back (replaces the configuration's) |

### Changing a setting for one session

`-b`, `-w`, `--egress`, `--git` and `--scan` take items separated by commas, or repeated (`-w tool=jq -w tool=ripgrep`). Any other key of their section works as with `-s`: `--scan level=low` is `-s analysis.level=low`.

`-s KEY=VALUE` sets any [configuration](configuration.md) key, dotted (`egress.packages`); `KEY+=VALUE` adds to a list. VALUE is YAML (`true`, `[a, b]`, `{name: Ada}`); text YAML cannot read, such as `*.example.com`, stays as it is; empty means the default. An unknown top-level key is an error here (in the file, a warning). The dedicated options win over it.

```bash
cactus ~/proj -s 'policy_validation.critical_actions+=s3:DeleteBucket'
cactus ~/proj -s 'git.credentials+={host: gitlab.example.com, token_file: ~/.tokens/gitlab}'
cactus ~/proj --egress 'undeny=*.execute-api.*.amazonaws.com'
```

Before an `undeny`, read [AWS names refused by default](egress.md#aws-names-refused-by-default).

## Stopping a session

`Ctrl+C` in the session's terminal, the Web UI, or `cactus stop <workspace>` from any terminal. For a [remote session](remote.md) (by id, or by workspace when no local session runs there), its work and records come back, you are asked before they touch the folder, and the instance is terminated: `--discard` brings nothing back, `-y` does not ask.

## Resuming after a usage limit

When the agent of a running local session stops at its plan's usage limit ([Agents and editors](agents-and-editors.md#when-the-agent-reaches-its-usage-limit)):

```bash
cactus resume ~/proj                # when the limit resets (the session's id works too)
cactus resume ~/proj --at 18:30     # or +2h, now, a date and time (2026-10-20T07:30)
cactus resume ~/proj --cancel
```

The session's own process applies it within seconds, in whichever terminal or server runs it.

With Cursor or Kiro and no agent, `--at` resumes their CLI's latest conversation in the container, if you use the CLI there: cactus cannot tell their limit, so the time is yours ([What is supported](agents-and-editors.md#what-is-supported)).

## Continuing a remote session

`cactus continue <remote id | workspace>` starts a remote session's stopped instance again and carries the agent's conversation on ([Remote sessions](remote.md#continuing-a-session-on-its-instance)). It shows the plan and asks first.

| Option | Meaning |
|---|---|
| `--at TIME` | `HH:MM`, `+2h`, or a date and time, up to 8 days ahead: [scheduled](#the-schedule) (default now) |
| `--task TEXT` | The agent's instruction (default: carry on where it left off; after a usage limit, `resume.message`) |
| `-y`, `--yes` | Do not ask |
| `-c`, `--config PATH` | Configuration file |

Continuing now cancels a time set before.

## The schedule

Remote sessions scheduled to continue are kept in `~/.cactus/schedule.json` and run by one cactus process on this computer: `cactus-ui`'s server while it runs, or `cactus schedule run`, which also reads your cactus chat's [commands](telegram.md#commands-in-your-cactus-chat) (`channel.commands`). `Ctrl+C` stops it.

| Command | What it does |
|---|---|
| `cactus schedule` (`list`) | The jobs: scheduled, running, done, failed, missed, cancelled |
| `cactus schedule run [-c PATH]` | Runs the schedule until stopped; refused while another cactus process runs it |
| `cactus schedule cancel <job>` | Cancels a job, by its id or its remote session's |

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

`cactus channel setup` pairs your bot (`--totp`: and an authenticator app; `--new-token`: a new bot token), `test` sends a test message, `companion` hosts and pairs the sign-in companion (`--new-key`: a new key), `bots` lists the session bots (`--remove`: give up the unused ones). See [Telegram](telegram.md).

## Setting up AWS

`cactus setup`: [Setting up AWS](aws-setup.md#reference). `cactus setup remote`, in the account of `remote.profile` ([Remote sessions](remote.md)):

| Command | What it does |
|---|---|
| `--remote PROFILE[=ROLE]\|ROLE_ARN [--roles-in PROFILE]` | Deploys the instances' role (with an ARN, uses that existing role) and updates the roles that profile deployed before to trust it |
| `--prepare [--network config\|public\|private]` | Makes once what sessions need: with `public` or `private`, a VPC of cactus's (its subnet written to your settings). The options below cost money and are off by default |
| `--prepare --keep-nat`, `--keep-disk-key` | Keep the private network's NAT gateway (else one is made at each start) or one disk key (else one per session) |
| `--prepare --image [--image-agents A,B]` | An image (AMI) with the tools images of these agents (`claude-code`, `codex`, `editor`; default: your settings') |
| `--prepare --image --image-template NAME` | An image for that [template](remote.md#templates), from its `base` and with its `tools`, kept apart from the general one |
| `--cleanup` | Lists what cactus keeps there, with its cost, and removes what no session needs |

## Working with several accounts

Map a role and a policy to each host profile; the first match wins. The file is `~/.cactus/cactus.yaml` (or `--config`), on your machine only, edited by the Web UI's **Settings** ([Configuration](configuration.md), annotated [examples/cactus.yaml](../examples/cactus.yaml)).

```yaml
profiles: [dev-payments, dev-orders, "prod-*"]
role_name: CactusAgentRole      # in every account...
roles: {"prod-*": CactusProdViewOnly}   # ...except where a profile matches
policies:
  default: {managed: [ReadOnlyAccess]}
  rules:
    - {match: "prod-*", managed: [job-function/ViewOnlyAccess]}
    - {match: "dev-*", managed: [ReadOnlyAccess, AWSLambda_FullAccess]}
```

Each profile becomes a container profile of the same name (`aws --profile dev-orders …`); `default_profile` makes one the container's `[default]`. `-p PROFILE=POLICY` and `-p PROFILE:ROLE` come before the file's rules.

## Settings per organization

A file in `~/.cactus/orgs/`, laid over the main configuration, holds what differs: usually profiles, roles and the log archive account. `cactus setup --org <name>` writes one. Use it with `--org acme` on `start` or `scan`; without `--org`, the one selected in the Web UI's **Settings** (**Use for new sessions**) applies, and `--org ''` uses the main configuration alone.

## Several sessions at once

Sessions on different workspaces each get their own credentials, container, network and agent home. What passes between them is what one writes and another runs:

| What is shared | What Cactus does | What you do |
|---|---|---|
| **Nested workspaces** (`~/proj`, `~/proj/api`): the outer could plant a git hook run with the inner's access | Refuses the second | Two clones, or [clone mode](git.md) |
| **A repository both can push to**: others run what one pushed | Warns when tokens overlap; lists moved branches at stop | Separate tokens, protected branches, clone mode |
| **The workspace's agent and editor files** (`.claude/`, `.mcp.json`, `.vscode/tasks.json`, `.cursor/`, `.kiro/`), obeyed on your machine | Lists changed ones at stop | Look before opening the folder outside Cactus |
| **The agent's home** (per workspace): its hooks, MCP servers, permissions, instructions | Lists them at start, changes at stop and in [live monitoring](reports.md) | Review them, or delete all but the login (`.credentials.json`, `auth.json`) in `~/.cactus/workspaces/<hash>/claude-data` or `codex-data` (the start prints the hash) |
| **AWS resources others run** (function code, images, SSM documents and parameters, build projects, pipelines, launch templates) | Reports mark *code or settings that other principals run* | Keep them out of less trusted sessions' policies |
| **The agent's sign-in** | Shared by every workspace ([Agent sign-in](sign-in.md)) | |
| **Docker's default bridge**, when the session's own network cannot be made | Says so, in the terminal and as a notification | Stop, and start again once it can |

Design: [Sessions side by side](design/container.md#sessions-side-by-side).

## Without the cactus role

**Recommended: a [deployed cactus role](aws-setup.md)**, whose ceiling no session can pass. With administrator access from the management account, a session can instead assume an administrator role of each account (`OrganizationAccountAccessRole`, `AWSControlTowerExecution`):

- **There is no ceiling** but that role, usually administrator: an approved [request](permission-requests.md) can grant anything it can do.
- **No hopping**: the session policy always denies `sts:AssumeRole*`. When the role can rewrite IAM, Cactus offers the `medium` [escalation guard](session-policies.md). Revoking works as on a cactus role.

**The role a profile switches to.** Cactus makes the AssumeRole a `role_arn` profile makes, from its `source_profile`, with the session policy added:

```ini
[profile acme-dev-admin]
role_arn = arn:aws:iam::111122223333:role/OrganizationAccountAccessRole
source_profile = acme-management
```

`-p acme-dev-admin=readonly/n` for this profile, `-n` for every profile.

Identity Center profiles (`sso_session`, `sso_role_name`) have no such role (theirs trusts only SSO): name one with `:ROLE` and `@SOURCE`, below. Profiles with `mfa_serial` or `credential_source` are not supported.

### From a management profile

No `role_arn` profile per account: name the role with `:ROLE` and the host profile that assumes it with `/n@SOURCE`.

```bash
cactus ~/proj -p 'acme-*:OrganizationAccountAccessRole=readonly/n@acme-management'   # every acme-* account
```

- **A matching profile only names the account**: its `role_arn`'s, its `sso_account_id` (even a read-only permission set), or the one its credentials answer for. The container profile keeps its name.
- **Either part alone**: `-p acme-dev:OtherRole/n` uses the profile's own `source_profile`; `-p acme-dev/n@acme-management` assumes its `role_arn` from `acme-management`.
- **A glob that matches `SOURCE` too** includes it, on its own account's role; if that account lacks the role (`OrganizationAccountAccessRole` is usually only in members), Cactus says so and leaves it out. Check the listed accounts: a glob can match other organizations' profiles.
- **`@SOURCE` is read from the end** (`-p dev=team@policy/n@acme-management`: the policy is `team@policy`), and is a profile name, not a glob.

In the configuration, `no_role: true`, a list of profile globs, or entries naming the role and source (the first match applies):

```yaml
no_role:
  - {profile: "acme-*", role: OrganizationAccountAccessRole, source: acme-management}
  - "legacy-*-admin"   # the role the profile switches to
```

Design: [Without the cactus role](design/overview.md#without-the-cactus-role).
