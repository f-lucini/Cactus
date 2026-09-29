# Using the terminal

Everything Cactus does is available from the `cactus` command; the [Web UI](ui.md) drives the same code. This page covers the commands, the options of a session, and the configuration file.

**Topics**

- [Commands](#commands)
- [Starting a session](#starting-a-session)
- [Working with several accounts](#working-with-several-accounts)
- [The configuration file](#the-configuration-file)
- [Settings per organization](#settings-per-organization)

## Commands

| Command | What it does |
|---|---|
| `cactus start <workspace>`, or just `cactus <workspace>` | Starts a session: resolves profiles, roles and policies, asks you to confirm them, assumes the roles, opens the editor on the container, renews the credentials and answers permission requests until you stop it |
| `cactus stop <workspace>` | Stops the session running on that workspace, from any terminal. Also cleans up after a session whose process died |
| `cactus report [<session id>]` | The activity report of a session; without an id, lists the recent sessions. See [Reports and monitoring](reports.md) |
| `cactus setup -p <profile>=<policy>` | Deploys the role in that profile's own account, with that policy on the role (always spelled out, and it caps every session there). With `-m <management profile> -o <ou>=<policy>` (repeatable), as StackSets on organizational units; `-a [<profile>=]<bucket>` adds the Athena table, `<file>` deploys a setup file instead. See [Setting up AWS](aws-setup.md) |

One session per workspace runs at a time. Stop a session with `Ctrl+C` in its terminal, with `cactus stop`, or from the Web UI.

## Starting a session

```bash
cactus start ~/proj                             # the profiles and policies of the configuration (default: `default`, read-only)
cactus ~/proj                                   # the same thing: `start` is implied
cactus ~/proj -p default=poweruser              # PowerUserAccess for this session
cactus ~/proj -p dev=poweruser -p prod          # dev power user, prod as configured
cactus ~/proj -p 'dev-*=readonly' -p 'dev-*=AWSLambda_FullAccess' --policy-file 'dev-*=~/extra.json'
cactus ~/proj -p none                           # no AWS credentials at all
cactus ~/proj --egress allowlist                # the container reaches only allowed hosts
cactus ~/proj --report-after 5 --monitor-every 15   # an automatic report, and a review every 15 min
```

### Options

| Option | Meaning |
|---|---|
| `-p`, `--permission PROFILE[=POLICY]` | A host profile (name or glob from `~/.aws/config`) to include, and optionally the managed policy **this session** gets there: a short form (`readonly`, `poweruser`, `viewonly`), a policy name, or an ARN. It applies inside the role's own policy, which `cactus setup -p` set and which no session can exceed. Repeat for several profiles, or several policies for one profile. Without `=POLICY`, the profile gets the policy the configuration maps to it |
| `--no-aws`, or `-p none` | No AWS credentials: no role is assumed and nothing is mounted at `~/.aws` (with `auth: bedrock`, only the agent's own profile). The container, git and the editor work as usual |
| `--policy-file [PROFILE=]PATH` | An inline JSON policy added to the session policy of the matching profiles (every profile without `PROFILE=`) |
| `-r`, `--role [PROFILE=]ROLE` | The name of the IAM role to assume (default `CactusAgentRole`). This is *which* role, not a permission level |
| `--region REGION` | Region for the STS calls (default: each profile's region) |
| `-a`, `--ask-access true\|false` | Let the agent ask you for more permissions (default `true`). See [Permission requests](permission-requests.md) |
| `-g`, `--escalation-guard off\|low\|medium\|high` | Privilege-escalation denies for this session. See [Session policies](session-policies.md#escalation-guard) |
| `--egress open\|allowlist` | Network access of the container for this session. See [Network access](egress.md) |
| `--agent claude-code\|codex\|none` | The coding agent in the container (default from `agent`: Claude Code, or none with Cursor and Kiro). Both in one session: `--agent claude-code,codex`, or the option twice; `none` for the editor's own AI only. See [Agents and editors](agents-and-editors.md) |
| `--ide vscode\|cursor\|kiro` | The editor that opens on the container (default from `ide`: VS Code). Kiro attaches over SSH: see [Kiro](agents-and-editors.md#kiro) |
| `--report-after MINUTES` | Run the activity report that many minutes after this session ends; `0` is off. Default from `analysis.auto_minutes` |
| `--monitor-every MINUTES` | Review the session's new activity every that many minutes while it runs (5 to 240); `0` is off. Default from `analysis.monitor_minutes` |
| `-e`, `--extension ID` | An extra editor extension (`publisher.name`) for this session; repeatable |
| `-t`, `--tool PACKAGE` | An extra Ubuntu package baked into the tools image; repeatable. See [Container tools](container.md) |
| `--org NAME` | The organization settings to use (default: the one selected in the Web UI) |
| `-c`, `--config PATH` | Configuration file (default `~/.cactus/cactus.yaml`) |
| `-y`, `--yes` | Do not ask to confirm the policies, or to create a missing workspace directory |
| `--no-ide` | Do not open the editor (open the folder yourself, or use the `devcontainer` CLI; for Kiro the container is started anyway) |

Before anything is assumed, Cactus prints what it resolved and waits for `y`:

```
Profile       Account       Role               Session policies (managed)            Inline
-------------------------------------------------------------------------------------------------------
dev-payments  111111111111  CactusAgentRole    ReadOnlyAccess, AWSLambda_FullAccess  /home/me/extra.json
prod-a        222222222222  CactusProdViewOnly job-function/ViewOnlyAccess           (deny sts:AssumeRole* only)
```

### Report options

| Option | Meaning |
|---|---|
| `--no-analysis` | Collect the evidence and the deterministic findings only; no model |
| `--level critical\|medium\|low` | How much to report; `low` also analyses read events |
| `--athena true\|false` | Query the organization trail in the log archive account instead of CloudTrail LookupEvents |
| `--engine claude\|bedrock` | Where the analysis runs: Claude in the sandbox, or Amazon Nova on `analysis.profile` (no Claude tokens) |
| `--no-notify` | Do not raise a notification |
| `--build` | Rebuild the analysis image |
| `--org NAME`, `-c PATH` | As for `start` |

## Working with several accounts

List the host profiles, and map a role and a policy to each; the first match wins:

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
      inline: ~/.cactus/policies/dev-extra.json
```

Each profile becomes a container profile with the same name (`aws --profile dev-orders ...`). Every command in the container names its profile, unless `default_profile` makes one of them the container's `[default]`. One renewal loop keeps all of them valid.

The same choices are available per session: `-p PROFILE=POLICY` and `-r PROFILE=ROLE` are checked before the file's rules; `-p PROFILE` alone uses the file's mapping.

## The configuration file

`~/.cactus/cactus.yaml`, or the file given with `--config`. Every key is optional; the file stays on your machine and is never mounted into the container. Command-line options win over the file, and the file over the built-in defaults.

```yaml
profiles: [default]          # host profiles (names or globs); [] = no AWS
role_name: CactusAgentRole
policies:
  default:
    managed: [ReadOnlyAccess]
escalation_guard: "off"      # off | low | medium | high
egress: open                 # open | allowlist
analysis:
  auto: false                # the activity report after every session
  monitor_minutes: 0         # live monitoring every N minutes; 0 = off
agent: claude-code           # or codex, [claude-code, codex], or none (the default with cursor and kiro)
ide: vscode                  # or cursor, kiro
auth: login                  # or {mode: bedrock, agent_profile: <profile for the agent>}
analysis:
  engine: claude             # a preference between a session's agents, or bedrock with profile: <profile for Nova>
```

Unknown keys produce a warning; invalid values stop the command before any AWS call. The Web UI's **Settings** page edits the same file. Every key is described in the [Configuration reference](configuration.md), and [examples/cactus.yaml](../examples/cactus.yaml) is an annotated example.

## Settings per organization

An organization file is a YAML file under `~/.cactus/orgs/` with the same keys, laid over the main configuration: it only says what differs, typically its profiles, roles and log archive account. `cactus setup --org <name>` writes one for you, with the roles it deployed and the log archive account.

```bash
cactus start --org acme ~/project
cactus report <id> --org acme
```

Without `--org`, the organization selected in the Web UI's **Settings** applies to the terminal too, so both start the same session. To share organization files with a team, point `orgs_dir` at a synced folder.
