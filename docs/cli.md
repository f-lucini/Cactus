# Using the terminal

Everything Cactus does is in the `cactus` command. The [Web UI](ui.md) runs the same code.

**Topics**

- [Commands](#commands)
- [Starting a session](#starting-a-session)
- [The configuration file](#the-configuration-file)
- [Working with several accounts](#working-with-several-accounts)
- [Settings per organization](#settings-per-organization)

## Commands

| Command | What it does |
|---|---|
| `cactus start <workspace>`, or `cactus <workspace>` | Starts a session: you confirm its roles and policies, the editor opens, and Cactus renews credentials and answers requests until you stop it |
| `cactus stop <workspace>` | Stops that workspace's session from any terminal, or cleans up after one whose process died. A [remote](remote.md) one's work comes back (`--discard`: not) |
| `cactus scan [<session id>]` | Scans a finished session and writes its [activity report](reports.md); without an id, lists the recent sessions |
| `cactus channel setup\|test\|companion` | [Telegram](telegram.md): pair your bot (`--totp`: and an authenticator app), send a test message, show the code that pairs the companion and its buttons in your cactus chat (`--new-key`: a new one; `--page`: the companion's page, to host on Telegram Serverless) |
| `cactus setup …` | [Deploys the roles](aws-setup.md), optionally the Athena table; `--remote PROFILE[=ROLE]`: also the remote instances' role, which the roles trust. `cactus setup remote [--remote PROFILE[=ROLE]] [--roles-in PROFILE]`: that role, and the roles deployed before updated to trust it ([remote sessions](remote.md)); `cactus setup remote --remove-companion`: deletes the companion's AWS hosting earlier versions made (its page is on [Telegram](telegram.md#1-host-its-page-on-telegram) now); `cactus setup remote --prepare [--network config\|public\|private] [--keep-nat] [--keep-disk-key] [--image [--image-agents A,B]]`: make once what remote sessions need, what costs only when asked ([Set up](remote.md#set-up)); `cactus setup remote --cleanup`: what cactus keeps for remote sessions in that account, with its cost, and removing what no session needs ([remote sessions](remote.md#what-stays-in-the-account)) |
| `cactus update [--check] [-y]` | Shows a newer release and, once you say yes, installs it after checking its signature ([Updating](updating.md)); `--check` only lists what is new |

One session per workspace runs at a time, and never two whose workspaces nest ([Several sessions at once](#several-sessions-at-once)). Stop it with `Ctrl+C`, `cactus stop` or the Web UI. `cactus <command> -h` lists a command's options, followed by a few notes and examples. `cactus report`, the earlier name of `scan`, still works.

## Starting a session

```bash
cactus ~/proj                                   # profiles and policies from the configuration (default: `default`, read-only)
cactus ~/proj -p default=poweruser              # PowerUserAccess for this session
cactus ~/proj -p dev=poweruser -p prod          # dev as power user, prod as configured
cactus ~/proj -p 'dev-*=readonly' -p 'dev-*=AWSLambda_FullAccess' --policy-file 'dev-*=~/extra.json'
cactus ~/proj -p dev:TeamRole=poweruser         # another role than CactusAgentRole in dev's account
cactus ~/proj -p none                           # no AWS credentials at all
cactus ~/proj --egress allowlist                # the container reaches only allowed hosts
cactus ~/proj --egress allowlist,deny=marketplace.visualstudio.com   # one more denied host, this session only
cactus ~/proj --git token=github.com            # only the github.com token from git.credentials
cactus ~/proj --scan after=5,every=15           # a scan after the session, a review every 15 min
cactus ~/proj -b tokens=500000,aws=5 --scan every=10   # a budget for this session
```

### Options

In the order `cactus start -h` lists them: the ones with a short form first.

| Option | Meaning |
|---|---|
| `-p`, `--permission PROFILE[:ROLE][=POLICY][/n[@SOURCE]]` | A host profile from `~/.aws/config` (name or glob) and the [managed policy](session-policies.md) **this session** gets there: a short form (`readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit`), a name or an ARN, within the role's policy. Without `=POLICY`, the configuration's. `:ROLE`: the IAM role to assume in that profile's account instead of `CactusAgentRole`. `/n` at the end: the profile's own role, [without the cactus role](#without-the-cactus-role); with `:ROLE`, that role of the profile's account; `/n@SOURCE`, assumed from the host profile `SOURCE` ([from a management profile](#from-a-management-profile)). Repeatable. `-p none`: no AWS credentials (with `auth: bedrock`, only the agent's profile); git and the editor still work |
| `-r`, `--role ROLE` | The IAM role to assume in every profile (default `CactusAgentRole`): *which* role, not a permission level. One profile: `-p PROFILE:ROLE` |
| `-n`, `--no-role` | Every profile assumes its own role, [without the cactus role](#without-the-cactus-role). One profile: `-p PROFILE/n`; the `no_role` entries of the configuration, and the `-p PROFILE:ROLE/n@SOURCE`, keep their role and source |
| `-a`, `--ask-access true\|false` | Let the agent [ask for permissions](permission-requests.md) (default `true`) |
| `-g`, `--escalation-guard off\|low\|medium\|high` | The [escalation guard](session-policies.md#escalation-guard) |
| `-b`, `--budget KEY=VALUE,…` | The session's [budget](reports.md#session-budget). `tokens=N`: the agents' tokens (default `budget.agent_tokens`); `aws=USD`: the estimated AWS spend, with live monitoring (default `budget.aws_usd`); `0`: none. `enforce=true`: over a limit the session stops, or loses its AWS credentials, instead of only alerting you |
| `-w`, `--with KEY=VALUE,…` | `tool=PACKAGE`: an extra Ubuntu package in the [tools image](container.md); `ext=ID`: an extra editor extension (`publisher.name`). `tool=-terraform`, `tool=-aws-cli` or `ext=-ms-vscode.live-server` leaves a built-in one out |
| `-s`, `--set KEY=VALUE` | Any configuration key, for this session, repeatable. See [below](#changing-a-setting-for-one-session) |
| `-c`, `--config PATH` | Configuration file (default `~/.cactus/cactus.yaml`) |
| `-y`, `--yes` | Do not ask to confirm the policies or to create a missing workspace |
| `--agent claude-code\|codex\|none` | The [coding agent](agents-and-editors.md) (default from `agent`: Claude Code, none with Cursor and Kiro). Both: `claude-code,codex`. `none`: the editor's own AI |
| `--ide vscode\|cursor\|kiro` | The editor (default from `ide`: VS Code). [Kiro](agents-and-editors.md#kiro) connects over SSH |
| `--egress MODE,KEY=VALUE,…` | [Network access](egress.md): `open` or `allowlist`; `allow=HOST`, `deny=HOST`, `undeny=HOST` add to `egress.allow`, `deny`, `undeny`; `packages=false` closes the package registries; `upstream=http://HOST:PORT` goes through [your network's proxy](egress.md#behind-a-company-proxy) |
| `--git KEY=VALUE,…` | [Git](git.md) in the container. `token=HOST`: only these hosts' `git.credentials` tokens (`token=none`: none; with the allowlist, a host without its token stays reachable); `identity=host`, `none` or `Name <email>`; `ssh_key=false`: leave `git.ssh_key` out; `host_config=KEY`: one more key of your git config; `clone=true`: [clone mode](git.md#clone-mode), with `push_branches=GLOB` the branches it may push back instead of `git.push_branches` |
| `--scan KEY=VALUE,…` | `after=MINUTES`: [scan](reports.md) that long after the session (default `analysis.auto_minutes`); `every=MINUTES`: review the activity every 5 to 240 minutes while it runs (default `analysis.monitor_minutes`); `0`: off |
| `--policy-file [PROFILE=]PATH` | An inline JSON policy replacing the configuration's, for the matching profiles (all without `PROFILE=`) |
| `--region REGION` | STS region (default: each profile's) |
| `--org NAME` | The organization settings (default: the one selected in the Web UI; `--org ''`: the main configuration alone) |
| `--no-ide` | Do not open the editor; open the folder yourself or with the `devcontainer` CLI. With Kiro the container still starts |
| `--remote` | Run the session on an EC2 instance ([Remote sessions](remote.md)): the agent works on `--task`, and you follow it from your mobile device. `--continue`: carry on the workspace's last conversation |
| `--task TEXT`, `--task-file PATH` | With `--remote`: the agent's first instruction |

### KEY=VALUE options

`-b`, `-w`, `--egress`, `--git` and `--scan` group related settings. Separate the items with commas, or repeat the option: `-w tool=jq,tool=ripgrep` is `-w tool=jq -w tool=ripgrep`. Quote an item with spaces: `--git 'identity=Ada Lovelace <ada@example.com>'`.

Any other key is set in the same section of the configuration, as with `-s`: `--egress analysis=false` is `-s egress.analysis=false`, `--scan level=low` is `-s analysis.level=low`.

Before assuming any role, Cactus prints this and waits for `y`:

```
Profile       Account       Role               Session policies (managed)            Inline
-------------------------------------------------------------------------------------------------------
dev-payments  111111111111  CactusAgentRole    ReadOnlyAccess, AWSLambda_FullAccess  /home/me/extra.json
prod-a        222222222222  CactusProdViewOnly job-function/ViewOnlyAccess           (deny sts:AssumeRole* only)
```

### Changing a setting for one session

`-s KEY=VALUE` (`--set`) sets a [configuration](configuration.md) key for this session, dotted into its section (`egress.packages`). `KEY+=VALUE` adds to a list. VALUE is YAML (`true`, `[a, b]`, `{name: Ada, email: ada@example.com}`). Text YAML cannot read, such as `*.example.com`, is kept as it is. An empty VALUE means the default. It is checked as in the file, where an unknown top-level key is an error. The dedicated options (`-p`, `--egress`, `-w`, …) win over it.

```bash
cactus ~/proj -s 'policy_validation.critical_actions+=s3:DeleteBucket'
cactus ~/proj -s 'git.credentials+={host: gitlab.example.com, token_file: ~/.tokens/gitlab}'   # a token for this session
cactus ~/proj --egress 'undeny=*.execute-api.*.amazonaws.com'   # your API Gateway endpoint
```

Before lifting a built-in deny entry, read [AWS names refused by default](egress.md#aws-names-refused-by-default).

### Scan options

| Option | Meaning |
|---|---|
| `--no-analysis` | Evidence and rule-based findings only, no model |
| `--level critical\|medium\|low` | How much to report; `low` adds read events |
| `--athena true\|false` | Query the organization trail in the log archive account, not CloudTrail LookupEvents |
| `--engine claude\|codex\|bedrock` | [Where the analysis runs](reports.md#which-model-runs-the-analyses): that agent's CLI in the sandbox, or Amazon Nova on `analysis.profile` |
| `--no-notify` | Do not raise a notification |
| `--build` | Rebuild the analysis image |
| `--org NAME`, `-c PATH` | As for `start` |

## The configuration file

`~/.cactus/cactus.yaml` (or `--config`) stays on your machine, never in the container. Every key is optional; command-line options win. The Web UI's **Settings** page edits it. See the [Configuration reference](configuration.md) and the annotated [examples/cactus.yaml](../examples/cactus.yaml).

## Working with several accounts

Map a role and a policy to each host profile (first match wins):

```yaml
profiles: [dev-payments, dev-orders, "prod-*"]

role_name: CactusAgentRole      # assumed in every account...
roles:                          # ...except where a profile matches one of these
  "prod-*": CactusProdViewOnly

policies:
  default:
    managed: [ReadOnlyAccess]
  rules:
    - match: "prod-*"
      managed: [job-function/ViewOnlyAccess]
    - match: "dev-*"
      managed: [ReadOnlyAccess, AWSLambda_FullAccess]
```

Each profile becomes a container profile of the same name (`aws --profile dev-orders ...`). `default_profile` makes one of them the container's `[default]`. `-p PROFILE=POLICY` and `-p PROFILE:ROLE` come before the file's rules.

## Several sessions at once

Sessions on different workspaces run side by side, each with its own credentials, container, network and agent home: one cannot read another's credentials or reach its container. What they can share is what one session writes and another runs, and that is what to watch when their AWS access differs:

- **Nested workspaces never run at the same time.** With a session on `~/proj`, one on `~/proj/api` is refused, and the other way round. The outer container could write every file of the inner workspace, `.git/hooks` included, and a hook planted there would run with the inner session's AWS access. To work on one repository in two sessions, use two clones of it, or [clone mode](git.md#clone-mode).
- **A repository both can push to.** What one session pushes, the other, your CI or a colleague can fetch and run with their own access. The start warns when another running session has a token for the same repositories (`git.credentials`), and the [review at stop](git.md#protecting-your-machines-git) lists the remote branches that moved. Give sessions with different access tokens for different repositories, protect the branches on the server, or use clone mode, where nothing reaches the server without you.
- **The workspace's files.** An agent or editor you open on the folder on your machine runs or obeys `.claude/`, `.mcp.json`, `.vscode/tasks.json`, `.cursor/`, `.kiro/` and the like, with your machine's access. The review at stop lists the ones the session changed: look before you open the folder outside Cactus.
- **The agent's home**, kept per workspace. Hooks, MCP servers, permissions and instructions a session leaves there run in every later session on the workspace, whatever its profiles. The start lists the ones it finds; the review at stop and [live monitoring](reports.md#live-monitoring) list those the session changed. Before a session with broader access on a workspace a less trusted session used, review them, or delete everything but the login (`.credentials.json`, `auth.json`) in `~/.cactus/workspaces/<hash>/claude-data` or `codex-data` (the hash is printed next to the workspace at start).
- **AWS resources.** Code or settings a session writes where others run them (function code, container images, SSM documents and parameters, build projects, pipelines, launch templates) run with those others' access. Reports and live monitoring mark these writes as *code or settings that other principals run*; keep them out of the policies of the sessions you trust less.
- **The agent's sign-in** is shared by every workspace ([Agent sign-in](sign-in.md)).
- **The network.** When Docker cannot create the session's own network, the session runs on Docker's default bridge, where other containers, other sessions' included, can reach it. The start says so, in the terminal and as a notification: stop it and start again once the network can be created.

Design: [Sessions side by side](design/container.md#sessions-side-by-side).

## Without the cactus role

**Recommended: sign in with IAM Identity Center and assume a [deployed cactus role](aws-setup.md).** Its policy is a ceiling no session can go beyond, whatever the agent asks for, and its trust names who may use it.

If you have administrator access from the management account and do not want to deploy a role, a session can instead assume an administrator role of each account (`OrganizationAccountAccessRole`, `AWSControlTowerExecution`), two ways:

- **[From a management profile](#from-a-management-profile)**, with no change to your AWS configuration: you name the role and the profile that assumes it on the command line.

  ```bash
  cactus ~/proj -p 'acme-*:OrganizationAccountAccessRole=readonly/n@acme-management'
  ```

- **The role a profile switches to**, the `role_arn` of a profile such as:

  ```ini
  [profile acme-dev-admin]
  role_arn = arn:aws:iam::111122223333:role/OrganizationAccountAccessRole   # or AWSControlTowerExecution
  source_profile = acme-management
  ```

  ```bash
  cactus ~/proj -p acme-dev-admin=readonly/n     # this profile only
  cactus ~/proj -p acme-dev-admin -p acme-test-admin -n     # every profile
  ```

Cactus makes the same AssumeRole such a profile makes, from its source profile, with the session policy added. Either way, this is not recommended, though technically possible:

- **There is no ceiling** but that role's own policy, usually administrator: what the session may do is the session policy alone, and an approved [permission request](permission-requests.md) can grant anything the role can do.
- The session policy always denies `sts:AssumeRole*`, whatever the [escalation guard](session-policies.md#escalation-guard), so the agent cannot leave it behind by assuming another role. When the role can rewrite IAM, Cactus offers the `medium` guard before the start.
- Revoking a session's credentials writes the short-lived `CactusRevokedSessions` inline policy on that role, as on a cactus role.
- An IAM Identity Center profile (`sso_session`, `sso_role_name`) has no role of its own to assume: its role trusts only SSO, so Cactus stops with an error unless you name the role and the profile that assumes it ([below](#from-a-management-profile)). Profiles with `mfa_serial` or `credential_source` are not supported either.

In the configuration file: `no_role: true` (every profile) or a list of profile globs (`no_role: ["acme-*-admin"]`).

### From a management profile

You do not need a `role_arn` profile for each account. Name the role to assume in the profile's account with `:ROLE`, and the host profile that assumes it with `@SOURCE` after `/n`:

```bash
# Every acme-* profile: OrganizationAccountAccessRole in its account, assumed from acme-management
cactus ~/proj -p 'acme-*:OrganizationAccountAccessRole=readonly/n@acme-management'
# One profile
cactus ~/proj -p 'acme-dev:OrganizationAccountAccessRole=readonly/n@acme-management'
```

Each matching profile only says **which account**: its `role_arn`'s, its `sso_account_id` (an Identity Center profile, even with only a read-only permission set there), or, for any other kind, the account its credentials answer for. The session is the AssumeRole of `arn:aws:iam::<that account>:role/<ROLE>` made from `SOURCE`, with the session policy added: what a profile with that `role_arn` and `source_profile = SOURCE` would give. The container profile keeps the matching profile's name.

- Either part can be given alone: `-p acme-dev:OtherRole/n` assumes another role of the account from the profile's own `source_profile`; `-p acme-dev/n@acme-management` assumes the profile's `role_arn` from `acme-management`.
- A glob that also matches `SOURCE` (`-p '*:OrganizationAccountAccessRole/n@acme-management'`) includes it like the others, on the role of its own account assumed from itself, when that account has the role. When it has not (`OrganizationAccountAccessRole` is usually only in the member accounts), Cactus says so and leaves `SOURCE` out: it only assumes the role for the others. Other profiles the glob matches, from other organizations, say, are included like any other: Cactus lists the accounts and their roles before you confirm.
- `@SOURCE` is read from the end of the option, so a policy name with `@` is not mistaken for it: in `-p dev=team@policy/n@acme-management` the policy is `team@policy`. `SOURCE` is a profile name, not a glob.
- Cactus makes its own IAM calls on the role (taking back the credentials, its checks before the start) as that role, assumed from `SOURCE` without the session policy, on the host; the container never sees those credentials.

In the configuration file, an entry names the role and the source; the first entry that matches a profile applies:

```yaml
no_role:
  - {profile: "acme-*", role: OrganizationAccountAccessRole, source: acme-management}
  - "legacy-*-admin"   # the role the profile switches to, as above
```

## Settings per organization

An organization file in `~/.cactus/orgs/` is laid over the main configuration. It holds only what differs, usually profiles, roles and the log archive account. `cactus setup --org <name>` writes one.

```bash
cactus start --org acme ~/project
cactus scan <id> --org acme
```

Without `--org`, the one selected in the Web UI's **Settings** (**Use for new sessions**) applies; `--org ''` uses the main configuration alone, whatever Settings selects.
