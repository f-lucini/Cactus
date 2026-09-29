# Using the terminal

Everything Cactus does is available from the `cactus` command; the [Web UI](ui.md) drives the same code.

**Topics**

- [Commands](#commands)
- [Starting a session](#starting-a-session)
- [Working with several accounts](#working-with-several-accounts)
- [The configuration file](#the-configuration-file)
- [Settings per organization](#settings-per-organization)

## Commands

| Command | What it does |
|---|---|
| `cactus start <workspace>`, or `cactus <workspace>` | Starts a session: resolves profiles, roles and policies, asks you to confirm them, assumes the roles, opens the editor on the container, then renews the credentials and answers permission requests until you stop it |
| `cactus stop <workspace>` | Stops the session on that workspace, from any terminal; also cleans up after a session whose process died |
| `cactus report [<session id>]` | The activity report of a session; without an id, lists the recent sessions. See [Reports and monitoring](reports.md) |
| `cactus setup …` | Deploys the Cactus roles, and optionally the Athena table: see [Setting up AWS](aws-setup.md) |

One session per workspace runs at a time. Stop it with `Ctrl+C` in its terminal, with `cactus stop`, or from the Web UI.

## Starting a session

```bash
cactus ~/proj                                   # the configuration's profiles and policies (default: `default`, read-only)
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
| `-p`, `--permission PROFILE[=POLICY]` | A host profile (name or glob from `~/.aws/config`), and optionally the managed policy **this session** gets there: a short form (`readonly`, `poweruser`, `viewonly`), a name or an ARN, always inside the role's own policy. Repeatable, also for several policies on one profile. Without `=POLICY`, the configuration's policy for that profile. See [Session policies](session-policies.md) |
| `--no-aws`, or `-p none` | No AWS credentials: no role is assumed and nothing is mounted at `~/.aws` (with `auth: bedrock`, only the agent's own profile). The container, git and the editor work as usual |
| `--policy-file [PROFILE=]PATH` | The inline JSON policy of the matching profiles (all without `PROFILE=`), in place of the configuration's |
| `-r`, `--role [PROFILE=]ROLE` | The IAM role to assume (default `CactusAgentRole`): *which* role, not a permission level |
| `--region REGION` | Region for the STS calls (default: each profile's) |
| `-a`, `--ask-access true\|false` | Let the agent ask for more permissions (default `true`). See [Permission requests](permission-requests.md) |
| `-g`, `--escalation-guard off\|low\|medium\|high` | Privilege-escalation denies. See [Escalation guard](session-policies.md#escalation-guard) |
| `--egress open\|allowlist` | The container's network access. See [Network access](egress.md) |
| `--agent claude-code\|codex\|none` | The coding agent (default from `agent`: Claude Code, none with Cursor and Kiro). Both: `--agent claude-code,codex`, or the option twice; `none` for the editor's own AI only. See [Agents and editors](agents-and-editors.md) |
| `--ide vscode\|cursor\|kiro` | The editor that opens on the container (default from `ide`: VS Code). Kiro attaches over SSH: see [Kiro](agents-and-editors.md#kiro) |
| `--report-after MINUTES` | Run the activity report that many minutes after the session ends; `0` is off (default `analysis.auto_minutes`) |
| `--monitor-every MINUTES` | Review new activity every that many minutes (5 to 240) while the session runs; `0` is off (default `analysis.monitor_minutes`) |
| `-e`, `--extension ID` | An extra editor extension (`publisher.name`); repeatable |
| `-t`, `--tool PACKAGE` | An extra Ubuntu package in the tools image; repeatable. See [Container tools](container.md) |
| `--org NAME` | The organization settings (default: the one selected in the Web UI) |
| `-c`, `--config PATH` | Configuration file (default `~/.cactus/cactus.yaml`) |
| `-y`, `--yes` | Do not ask to confirm the policies, or to create a missing workspace directory |
| `--no-ide` | Do not open the editor (open the folder yourself, or use the `devcontainer` CLI; with Kiro the container is started anyway) |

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
| `--no-analysis` | Evidence and deterministic findings only; no model |
| `--level critical\|medium\|low` | How much to report; `low` also analyses read events |
| `--athena true\|false` | Query the organization trail in the log archive account instead of CloudTrail LookupEvents |
| `--engine claude\|codex\|bedrock` | Where the analysis runs: that agent's CLI in the sandbox, or Amazon Nova on `analysis.profile`. See [Which model runs the analyses](reports.md#which-model-runs-the-analyses) |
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
```

Each profile becomes a container profile of the same name (`aws --profile dev-orders ...`), all renewed by one loop. Commands in the container name their profile, unless `default_profile` makes one of them the container's `[default]`. For one session, `-p PROFILE=POLICY` and `-r PROFILE=ROLE` are checked before the file's rules.

## The configuration file

`~/.cactus/cactus.yaml`, or the file given with `--config`, stays on your machine and is never mounted into the container. Every key is optional; command-line options win over the file, and the file over the defaults. The Web UI's **Settings** page edits the same file. Every key is in the [Configuration reference](configuration.md); [examples/cactus.yaml](../examples/cactus.yaml) is an annotated example.

## Settings per organization

An organization file, under `~/.cactus/orgs/`, has the same keys and is laid over the main configuration: it says only what differs, typically profiles, roles and the log archive account. `cactus setup --org <name>` writes one with the roles it deployed.

```bash
cactus start --org acme ~/project
cactus report <id> --org acme
```

Without `--org`, the organization selected in the Web UI's **Settings** applies to the terminal too. To share organization files with a team, point `orgs_dir` at a synced folder.
