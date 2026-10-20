# Configuration reference

Every setting, with its default. All are optional; most people set only the first two sections.

## Where settings come from

Cactus reads `~/.cactus/cactus.yaml` (or `--config`), with the selected [organization's file](cli.md#settings-per-organization) laid over it. The Web UI edits the same file, on the page each area belongs to: its bar and its *Configure* tab ([Each page's settings](ui.md#each-pages-settings)); *Settings › Find a setting* finds any key. The sections below follow the annotated [examples/cactus.yaml](../examples/cactus.yaml).

Precedence, highest first: command-line options (including [`--set KEY=VALUE`](cli.md#changing-a-setting-for-one-session), for any key), the organization file, the main file, the defaults. An unknown top-level key in the file is ignored with a warning. An unknown key inside a section (`remote`, `git`, `egress`, …) or an invalid value stops the command before any AWS call.

## 1. AWS access

| Key | Default | What it does |
|---|---|---|
| `profiles` | `[default]` | Host profiles from `~/.aws/config` (names or globs). Each becomes a container profile ([several accounts](cli.md#working-with-several-accounts)). `[]`: no AWS. CLI: `-p` |
| `source_profile` | none | One profile's name: the same as `profiles: [<name>]`. `profiles` wins over it |
| `default_profile` | none | A profile also written as the container's `[default]`; without it, commands name their profile |
| `role_name` | `CactusAgentRole` | The IAM role assumed in every account. CLI: `-r` |
| `roles` | `{}` | Profile glob → role name, first match wins. CLI: `-p PROFILE:ROLE` |
| `no_role` | `false` | Assume the profile's own role (`role_arn`, from its `source_profile`) instead of the cactus role. `true` (every profile), or a list of profile globs. An entry `{profile: GLOB, role: ROLE, source: PROFILE}` names the role and the profile that assumes it ([from a management profile](cli.md#from-a-management-profile)). First match wins. [Not recommended](cli.md#without-the-cactus-role): no ceiling but that role. CLI: `-n`, `-p PROFILE/n`, `-p PROFILE:ROLE/n@SOURCE` |
| `region` | each profile's | STS region, and the region of the profiles in the container. CLI: `--region` |

## 2. Session policies

| Key | Default | What it does |
|---|---|---|
| `policies.default` | `managed: [ReadOnlyAccess]` | The [session policy](session-policies.md) when no rule matches. `null`: a profile no rule matches is an error |
| `policies.rules[]` | `[]` | `match` (glob or list), `managed` (up to 10 names, short forms or ARNs), `inline` (a JSON policy file). CLI: `-p`, `--policy-file` |
| `escalation_guard` | `off` | `off`, `low`, `medium` or `high`: denies against privilege escalation ([Session policies](session-policies.md)). CLI: `-g` |

## 3. Permission requests

[Permission requests](permission-requests.md).

| Key | Default | What it does |
|---|---|---|
| `ask_access` | `true` | Gives the agent `cactus-perm`. CLI: `-a` |
| `editor` | `$VISUAL`, `$EDITOR`, `nano`, `vi` | The text editor for the `e` (edit) answer, such as `vim` or `code --wait` |
| `policy_validation.validate` | `true` | Check requests with IAM Access Analyzer `ValidatePolicy` (when `analysis.auto_minutes` is set) |
| `policy_validation.auto_fix` | `true` | Offer Access Analyzer's corrected statements first |
| `policy_validation.check_access_not_granted` | `false` | Also check requests against `critical_actions` (billed per call) |
| `policy_validation.critical_actions` | IAM, STS, audit, KMS actions | Checked by the above |

## 4. Agent, editor and the container

| Key | Default | What it does |
|---|---|---|
| `agent` | `claude-code`; `none` with `ide: cursor` or `kiro` | `claude-code`, `codex`, both (`[claude-code, codex]`, the first is the primary), or `none`: the [editor's own AI](agents-and-editors.md). CLI: `--agent` |
| `ide` | `vscode` | `vscode`, `cursor` or `kiro`. CLI: `--ide` |
| `attach` | `ssh` | How the editor attaches: `ssh`, or `dev-container` (VS Code and Cursor; it forwards your SSH agent and credentials into the container). Kiro attaches over SSH whatever it says ([how](agents-and-editors.md#how-the-editor-attaches)). CLI: `--attach` |
| `auth` | `login` | `login`, or `{mode: bedrock, agent_profile, region, model}`: `agent_profile` is the host profile copied in for the agent. See [Agent sign-in](sign-in.md) |
| `extensions` | `[]` | Extra editor extensions, besides the agents' own and Live Preview in VS Code. `-ms-vscode.live-server` leaves Live Preview out ([Container tools](container.md)). CLI: `-w ext=` |
| `tools` | `[]` | Extra Ubuntu packages in the [tools image](container.md). `-aws-cli`, `-terraform` leave those out. CLI: `-w tool=` |
| `agent_cli` | `false` | Also install the agents' CLI (`claude`, `codex`) in the tools image |

**`models`**: the model and the reasoning effort each agent starts with, by agent (`claude-code`, `codex`, `kiro`, `cursor`), each optional:

```yaml
models:
  claude-code: {model: claude-opus-5-5, effort: high}
  codex: {effort: medium}
```

- **Claude Code and Codex** take them in every session, through their managed settings. You can still change them in a session.
- **Kiro's and Cursor's CLI** take them in [remote sessions](remote.md). Cursor picks the effort with the model's variant.
- **Effort**: `low`, `medium`, `high`, `xhigh` or `max`, as the model supports.

## 5. Network and git

[Network access](egress.md), [Git security](git.md).

| Key | Default | What it does |
|---|---|---|
| `egress.mode` | `open` | `open` or `allowlist`. CLI: `--egress` |
| `egress.allow` | `[]` | Extra hosts for allowlist sessions: `example.com` or `*.example.com`. CLI: `--egress allow=` |
| `egress.deny` | `[]` | Hosts never reachable, even if a built-in group or `allow` covers them. CLI: `--egress deny=` |
| `egress.undeny` | `[]` | Built-in deny entries to lift, written as [Network access](egress.md) lists them; anything else is an error. Read the warning there first. CLI: `--egress undeny=` |
| `egress.packages` | `true` | Allowlist sessions also reach PyPI, npm and the Terraform registry. CLI: `--egress packages=` |
| `egress.analysis` | `false` | Limit the analysis sandbox to the model's API; always on with `auth: bedrock` |
| `egress.upstream` | none | Your network's own proxy, `http://HOST:PORT`, which allowlist sessions go through ([Network access](egress.md)). CLI: `--egress upstream=` |
| `git.identity` | `host` | `host`, `none`, or `{name, email}`. CLI: `--git identity=` |
| `git.credentials[]` | `[]` | `host`, `token_file`, optional `username` and `remotes` (owner/repo globs). CLI: `--git token=` |
| `git.ssh_key` | none | A private key for SSH remotes. Anything in the container can read it: use a deploy key ([Git security](git.md)). CLI: `--git ssh_key=false` |
| `git.clone` | `false` | Clone mode: the container works on a copy of the repository. Branches come back to yours only when you approve them. CLI: `--git clone=true` |
| `git.push_branches` | `["agent/*"]` | In clone mode, the branches (globs) the agent may have pushed back. CLI: `--git push_branches=GLOB` |
| `git.host_config` | `[]` | Keys of your global git config to carry over (`pull.rebase`, `core.autocrlf`). Keys that run commands or give credentials are refused. CLI: `--git host_config=` |

## 6. Reports and monitoring

| Key | Default | What it does |
|---|---|---|
| `analysis.auto_minutes` | `0` (off) | A [report](reports.md) that long after each session (time for CloudTrail), and the checks on requests. CLI: `--scan after=` |
| `analysis.level` | `critical` | `critical`, `medium` or `low` (also read events). CLI: `cactus scan --level` |
| `analysis.notify` | `true` | Notify the Web UI and VS Code of findings |
| `analysis.monitor_minutes` | `0` (off) | Live monitoring every 5 to 240 minutes. CLI: `--scan every=` |
| `analysis.engine` | the session's agents; `bedrock` when `analysis.profile` is set | Where analyses run (below). CLI: `cactus scan --engine` |
| `analysis.profile` | none | The host profile Nova runs on; setting it chooses `bedrock`. Never copied into a container |
| `analysis.region` | `region`, then the profile's | `bedrock`: Nova's region |
| `budget.agent_tokens` | none | The agents' [token budget](reports.md#session-budget) per session. CLI: `-b tokens=` |
| `budget.aws_usd` | none | The estimated AWS spend per session, in US dollars; needs `analysis.monitor_minutes`. CLI: `-b aws=` |
| `budget.pricing_profile` | the session's profiles | A host profile that may call `pricing:GetProducts`, for the resource prices of the [AWS budget](reports.md#session-budget) |
| `budget.enforce` | `false` | Over the budget, stop the session (tokens) or revoke its AWS credentials (AWS). `false`: notify you and offer it. CLI: `-b enforce=` |
| `logging_account.profile` | none | Host profile of the organization's log archive account |
| `logging_account.region` | the profile's | |
| `logging_account.athena.enabled` | `false` | Query the organization trail with Athena. CLI: `cactus scan --athena` |
| `logging_account.athena.database`, `.table`, `.workgroup` | `cactus_cloudtrail_db`, `cloudtrail_logs`, `cactus-audit` | Written by `cactus setup` |
| `logging_account.athena.output_location` | the workgroup's | An `s3://` URI for the results |
| `logging_account.athena.timeout_seconds` | `300` | 10 to 3,600 |
| `logging_account.athena.organization_id`, `.cloudtrail_bucket`, `.cloudtrail_prefix` | none | Used by `cactus setup` |

**`analysis.engine`**: `bedrock` is Amazon Nova on `analysis.profile`; `claude` or `codex` is that agent's CLI in the analysis sandbox, signed in as the agents are, and only chooses when a session has both agents or none. [Reports and monitoring](reports.md) explains the choice.

**`logging_account`**: where reports read CloudTrail. With Athena, one query covers every account and region instead of LookupEvents in each; `cactus setup --org` writes it ([The Athena table](aws-setup.md#the-athena-table)).

## 7. Remote

[Remote sessions](remote.md). Off until `remote.profile` is set.

| Key | Default | What it does |
|---|---|---|
| `remote.profile` | none | The account that runs the instances |
| `remote.subnet` | none | A subnet with a way out to the internet: best behind a NAT gateway, where the instance gets a private address only (a public subnet needs `remote.public_subnet`). *Set up* can make a network and write its subnet here |
| `remote.credentials` | `user` | `user`: your temporary credentials. `role`: the instances' role, trusted by the cactus role of each account ([Remote sessions](remote.md)) |
| `remote.mobile_signin` | `false` | With `user`: before your credentials end, a sign-in on your mobile device renews them ([Telegram](telegram.md)) |
| `remote.instance_profile` | `cactus setup remote`'s | With `role` only: the instances' role |
| `remote.security_group` | made at the first start | One that lets in only SSH from the VPC's EC2 Instance Connect Endpoint |
| `remote.public_subnet` | `false` | Accept a public subnet (an internet gateway, no NAT). The instance gets a public address, closed to the internet ([Remote sessions](remote.md)) |
| `remote.disk_key` | `cactus` | What encrypts the instance's disk. `cactus`: a KMS key that only you may use, one per session unless *Set up* keeps one. `account`: the account's default EBS key. Or a KMS key's ARN or alias |
| `remote.region` | the profile's | The instances' region |
| `remote.instance_type` | `t3.large` | The instance type |
| `remote.spot` | `true` | Spot capacity; an interruption stops the instance |
| `remote.volume_gb` | `40` | The encrypted disk, 20 to 500 |
| `remote.idle_minutes` | `15` | End this long after the agent's last unanswered turn |
| `remote.max_hours` | `8` | The instance stops after this, whatever happens (1 to 36) |
| `remote.agent_permissions` | `ask` with Telegram (not Cursor's or Kiro's CLI), else `edits` | With nobody at a terminal: `ask` (edits, except outside the folder or into agent and editor settings; other tool calls asked on your phone), `edits` (edits only; not with Codex) or `all` (every tool, in the container) |
| `remote.end_with_credentials` | `false` | End the session with its AWS credentials (else the agent goes on without AWS) |
| `remote.templates` | `{}` | Named ways to start: repositories, image, tools, setup ([below](#remote-templates)) |
| `remote.template` | none | The template a start uses when it names none. CLI: `--template` |
| `remote.folders` | `~/cactus-remote` | Where sessions on a [new folder](remote.md#on-a-new-folder) come back, each in a folder of its name. CLI: `--new-folder` |

### Remote templates

**`remote.templates.<name>`** (lowercase letters, digits and `-`; up to 20), each key optional ([Templates](remote.md#templates)):

| Key | Default | What it does |
|---|---|---|
| `description` | none | Shown in the form and the plan |
| `repos` | `[]` | Up to 10 repositories cloned on the instance into a new folder: an `https://` URL without credentials (a private one's token comes from `git.credentials`), or `{url, branch, path}`. `path`: a folder name, or `.` for a single repository in the folder itself |
| `base` | `debian-13` | `debian-13`, `debian-12`, or the id of an image the instances' account owns (`ami-…`) |
| `tools` | `[]` | Packages added to `tools` |
| `instance_type`, `volume_gb`, `spot` | `remote.`'s | The instance |
| `setup` | none | A command run in the container before the first turn |
| `task` | none | The first instruction when none is given |
| `instructions` | none | Added to the agent's instructions |

## 8. Mobile

[Telegram](telegram.md). Off until `channel.type` is set.

| Key | Default | What it does |
|---|---|---|
| `channel.type` | none | `telegram`. The bot token and the pairing are kept in `~/.cactus/channel/`, not here (*Mobile › Status*, or `cactus channel setup`) |
| `channel.notify` | `true` | Local sessions' notifications too (answered on the computer); waiting requests in one message, with their number |
| `channel.agent_replies` | `true` | Remote sessions: the agent's reply at each turn's end. `false`: only that the turn ended |
| `channel.totp` | on once an authenticator app is set up | High-risk requests approved only with an authenticator code. `false` does not relax that: high-risk requests then cannot be approved from the phone at all |
| `channel.voice` | `false` | Voice messages to remote sessions, transcribed on the instance, sent after `/y` |
| `channel.commands` | `false` | Your cactus chat takes [commands](telegram.md#commands-in-your-cactus-chat): resume a local session at its usage limit, continue a remote one, start one on a new folder (an authenticator code to start an instance). Read while `cactus-ui` or `cactus schedule run` runs |

The companion's page (for `remote.mobile_signin`) has no setting: cactus hosts it in the account of `remote.profile` ([Telegram](telegram.md)).

## 9. Advanced

| Key | Default | What it does |
|---|---|---|
| `orgs_dir` | `~/.cactus/orgs` | Where organization files live (main file only) |
| `assistant` | `true` | The Web UI's [help assistant](ui.md), on the analyses' engine. It sends no session data |
| `update_check` | `true` | Ask GitHub once a day for a newer release, shown as a banner. It sends nothing about you ([Updating](updating.md)) |
| `allowed_tools` | none (every tool) | The only tools the agent may call, by name or glob (`Read`, `Bash`, `mcp__github__*`). Any other call is refused before it runs ([Agents and editors](agents-and-editors.md)) |
| `debug_renewal_seconds` | none | Renew when fewer than N seconds remain. For testing only |

## 10. Usage limits

When Claude Code or Codex reaches its plan's usage limit, you are told and asked whether to resume it when the limit resets ([Agents and editors](agents-and-editors.md#when-the-agent-reaches-its-usage-limit)).

| Key | Default | What it does |
|---|---|---|
| `resume.local` | `false` | Local sessions resume by themselves when the limit resets; you can still move or cancel it |
| `resume.remote` | `true` | Remote sessions wait on their instance and resume, within `remote.max_hours` ([Remote sessions](remote.md#when-the-agent-reaches-its-usage-limit)) |
| `resume.message` | *Your usage limit has reset. Carry on with the task where you left off…* | The instruction the agent resumes with (up to 2,000 characters) |
| `resume.permissions` | `edits` | What a local session's agent may do when it resumes with nobody at the editor: `edits` (file edits and `cactus-perm`) or `all` (every tool). Codex runs as it always does in the container |

## Files on your machine

Everything lives under `~/.cactus/` (mode `0700`).

| Path | Content | In the container |
|---|---|---|
| `cactus.yaml`, `orgs/` | Configuration | Never |
| `sessions/<id>/meta.json` | The record: times, accounts, roles, policies, credentials issued, git review | Never |
| `sessions/<id>/permission-requests.jsonl`, `journal/` (the [chat journal](reports.md)), `report.md`, `evidence.json`, `observed-policy.json`, `monitor.jsonl`, `budget.json` | Requests and answers, the recorded chat, reports, monitoring, budget use | Never |
| `sessions/<id>/resume.json`, `resume-request.json` | The agent's usage limit and its resume; an answer from the Web UI, `cactus resume` or the phone | Never |
| `sessions/<id>/aws/` | Credentials, deleted at stop | Read-only, as `~/.aws` |
| `sessions/<id>/git/` | Git configuration and tokens (deleted at stop) | Read-only |
| `sessions/<id>/egress/` | The network allowlist and its log | Never (only the proxy) |
| `sessions/<id>/record/`, `record-ack/` | The agent's hook records, and the host's answers | Read-write, and read-only |
| `sessions/<id>/context/` | Managed instructions and settings | Read-only, as `/etc/claude-code` and/or `/etc/codex` |
| `workspaces/<hash>/claude-data/`, `codex-data/` | Agent state (history, settings) | Read-write, as `~/.claude` or `~/.codex` |
| `workspaces/<hash>/kiro-data/` | Kiro's login for its own AI (`ide: kiro`) | Read-write, as `~/.aws/sso/cache` |
| `workspaces/<hash>/policies/` | Permissions saved with *Always* | Never |
| `claude-auth/`, `codex-auth/`, `kiro-auth/` | The shared logins | Copied into each workspace |
| `ssh/` | Cactus's own SSH key, for Kiro sessions | The public half, read-only |
| `remote/<id>/` | A [remote session](remote.md): its state and its SSH key (deleted with its instance) | Never |
| `remote/shadow/` | Shadow repositories: remote sessions' snapshots and results | Never |
| `schedule.json`, `schedule.lock`, `schedule-logs/` | Remote sessions scheduled to continue, the lock of the process that runs them, each run's output | Never |
| `channel/` | The cactus bot's token and pairing, its session bots (`session-bots.json`), the authenticator seed, the companion's key and page (`companion-page.json`) | Never (a remote instance gets its session bot's token and the seed, in memory) |
| `api-token`, `analyzer-token`, `notifications.jsonl`, `update-check.json` | The Web UI's token; an optional analysis token; notifications; the last release check | Never |
| `locks/` | Locks that make this computer's sessions update a role's revocation policy one at a time | Never |
