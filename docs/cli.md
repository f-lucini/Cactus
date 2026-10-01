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
| `cactus stop <workspace>` | Stops that workspace's session from any terminal, or cleans up after one whose process died |
| `cactus report [<session id>]` | A session's [activity report](reports.md); without an id, the recent sessions |
| `cactus setup …` | [Deploys the roles](aws-setup.md), optionally the Athena table |

One session per workspace runs at a time. Stop it with `Ctrl+C`, `cactus stop` or the Web UI.

## Starting a session

```bash
cactus ~/proj                                   # profiles and policies from the configuration (default: `default`, read-only)
cactus ~/proj -p default=poweruser              # PowerUserAccess for this session
cactus ~/proj -p dev=poweruser -p prod          # dev as power user, prod as configured
cactus ~/proj -p 'dev-*=readonly' -p 'dev-*=AWSLambda_FullAccess' --policy-file 'dev-*=~/extra.json'
cactus ~/proj -p none                           # no AWS credentials at all
cactus ~/proj --egress allowlist                # the container reaches only allowed hosts
cactus ~/proj --egress allowlist --set egress.deny+=marketplace.visualstudio.com   # one more denied host, this session only
cactus ~/proj --git-token github.com            # only the github.com token from git.credentials
cactus ~/proj --report-after 5 --monitor-every 15   # a report after the session, a review every 15 min
cactus ~/proj --token-budget 500000 --monitor-every 10 --aws-budget 5   # a budget for this session
```

### Options

| Option | Meaning |
|---|---|
| `-p`, `--permission PROFILE[=POLICY]` | A host profile from `~/.aws/config` (name or glob) and the [managed policy](session-policies.md) **this session** gets there: a short form (`readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit`), a name or an ARN, within the role's policy. Without `=POLICY`, the configuration's. Repeatable |
| `--no-aws`, or `-p none` | No AWS credentials; with `auth: bedrock`, only the agent's profile. Git and the editor still work |
| `--policy-file [PROFILE=]PATH` | An inline JSON policy replacing the configuration's, for the matching profiles (all without `PROFILE=`) |
| `-r`, `--role [PROFILE=]ROLE` | The IAM role to assume (default `CactusAgentRole`): *which* role, not a permission level |
| `--region REGION` | STS region (default: each profile's) |
| `-a`, `--ask-access true\|false` | Let the agent [ask for permissions](permission-requests.md) (default `true`) |
| `-g`, `--escalation-guard off\|low\|medium\|high` | The [escalation guard](session-policies.md#escalation-guard) |
| `--egress open\|allowlist` | [Network access](egress.md) |
| `--agent claude-code\|codex\|none` | The [coding agent](agents-and-editors.md) (default from `agent`: Claude Code, none with Cursor and Kiro). Both: `claude-code,codex`. `none`: the editor's own AI |
| `--ide vscode\|cursor\|kiro` | The editor (default from `ide`: VS Code). [Kiro](agents-and-editors.md#kiro) connects over SSH |
| `--report-after MINUTES` | A report that long after the session; `0`: off (default `analysis.auto_minutes`) |
| `--monitor-every MINUTES` | Review activity every 5 to 240 minutes; `0`: off (default `analysis.monitor_minutes`) |
| `--token-budget TOKENS` | The agents' [token budget](reports.md#session-budget) for this session; `0`: none (default `budget.agent_tokens`) |
| `--aws-budget USD` | The estimated [AWS spend budget](reports.md#session-budget), with live monitoring; `0`: none (default `budget.aws_usd`) |
| `-e`, `--extension ID` | An extra editor extension (`publisher.name`), repeatable; `-e=-ms-vscode.live-server` leaves Live Preview out |
| `-t`, `--tool PACKAGE` | An extra Ubuntu package in the [tools image](container.md), repeatable; `-t=-terraform` or `-t=-aws-cli` leaves that one out |
| `-s`, `--set KEY=VALUE` | Any configuration key, for this session, repeatable. See [below](#changing-a-setting-for-one-session) |
| `--git-token HOST` | Only these hosts' `git.credentials` tokens (repeatable, or comma-separated); `none`: no token. With the allowlist, a host without its token stays reachable |
| `--org NAME` | The organization settings (default: the one selected in the Web UI) |
| `-c`, `--config PATH` | Configuration file (default `~/.cactus/cactus.yaml`) |
| `-y`, `--yes` | Do not ask to confirm the policies or to create a missing workspace |
| `--no-ide` | Do not open the editor; open the folder yourself or with the `devcontainer` CLI. With Kiro the container still starts |

Before assuming any role, Cactus prints this and waits for `y`:

```
Profile       Account       Role               Session policies (managed)            Inline
-------------------------------------------------------------------------------------------------------
dev-payments  111111111111  CactusAgentRole    ReadOnlyAccess, AWSLambda_FullAccess  /home/me/extra.json
prod-a        222222222222  CactusProdViewOnly job-function/ViewOnlyAccess           (deny sts:AssumeRole* only)
```

### Changing a setting for one session

`--set KEY=VALUE` sets a [configuration](configuration.md) key for this session, dotted into its section (`egress.packages`). `KEY+=VALUE` adds to a list. VALUE is YAML (`true`, `[a, b]`, `{name: Ada, email: ada@example.com}`). Text YAML cannot read, such as `*.example.com`, is kept as it is. An empty VALUE means the default. It is checked as in the file, where an unknown top-level key is an error. The dedicated flags (`--egress`, `-p`, `--tool`, …) win over it.

```bash
cactus ~/proj --set 'git.identity={name: Ada, email: ada@example.com}' --set git.ssh_key=   # no SSH key
cactus ~/proj --set 'egress.undeny+=*.execute-api.*.amazonaws.com'   # your API Gateway endpoint
```

Before lifting a built-in deny entry, read [AWS names refused by default](egress.md#aws-names-refused-by-default).

### Report options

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

Each profile becomes a container profile of the same name (`aws --profile dev-orders ...`). `default_profile` makes one of them the container's `[default]`. `-p PROFILE=POLICY` and `-r PROFILE=ROLE` come before the file's rules.

## Settings per organization

An organization file in `~/.cactus/orgs/` is laid over the main configuration. It holds only what differs, usually profiles, roles and the log archive account. `cactus setup --org <name>` writes one.

```bash
cactus start --org acme ~/project
cactus report <id> --org acme
```

Without `--org`, the one selected in the Web UI's **Settings** applies.
