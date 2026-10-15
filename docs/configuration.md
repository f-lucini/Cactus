# Configuration reference

Cactus reads `~/.cactus/cactus.yaml` (or `--config`), with the selected [organization's file](cli.md#settings-per-organization) laid over it. Every key is optional.

Precedence, highest first: command-line options (including [`--set KEY=VALUE`](cli.md#changing-a-setting-for-one-session), which sets any key), the organization file, the main file, the defaults. Unknown keys give a warning. Invalid values stop the command before any AWS call.

The sections follow the annotated [examples/cactus.yaml](../examples/cactus.yaml) and the Web UI's **Settings** page. Most people set only the first two.

**Topics**

1. [AWS access](#1-aws-access)
2. [Session policies](#2-session-policies)
3. [Permission requests](#3-permission-requests)
4. [Agent, editor and the container](#4-agent-editor-and-the-container)
5. [Network and git](#5-network-and-git)
6. [Reports and monitoring](#6-reports-and-monitoring)
7. [Remote](#7-remote)
8. [Mobile](#8-mobile)
9. [Advanced](#9-advanced)
- [Files on your machine](#files-on-your-machine)

## 1. AWS access

| Key | Default | Meaning |
|---|---|---|
| `profiles` | `[default]` | Host profiles from `~/.aws/config` (names or globs), each a container profile ([several accounts](cli.md#working-with-several-accounts)). `[]`: no AWS. `source_profile: <name>`: one-profile alias. CLI: `-p` |
| `default_profile` | none | A profile also written as the container's `[default]`; without it, commands name their profile |
| `role_name` | `CactusAgentRole` | The IAM role assumed in every account. CLI: `-r` |
| `roles` | `{}` | Profile glob → role name, first match wins. CLI: `-p PROFILE:ROLE` |
| `no_role` | `false` | `true`, or a list of profile globs: assume the profile's own role (`role_arn`, from its `source_profile`) instead of the cactus role. An entry `{profile: GLOB, role: ROLE, source: PROFILE}` names the role of the profile's account and the profile that assumes it ([from a management profile](cli.md#from-a-management-profile)). First match wins. [Not recommended](cli.md#without-the-cactus-role): no ceiling but that role. CLI: `-n`, `-p PROFILE/n`, `-p PROFILE:ROLE/n@SOURCE` |
| `region` | each profile's | STS region, and the region of the profiles in the container. CLI: `--region` |

## 2. Session policies

| Key | Default | Meaning |
|---|---|---|
| `policies.default` | `managed: [ReadOnlyAccess]` | The [session policy](session-policies.md) when no rule matches; `null`: an error |
| `policies.rules[]` | `[]` | `match` (glob or list), `managed` (up to 10 names, short forms or ARNs), `inline` (a JSON policy file). CLI: `-p`, `--policy-file` |
| `escalation_guard` | `off` | [`off`, `low`, `medium` or `high`](session-policies.md#escalation-guard). CLI: `-g` |

## 3. Permission requests

See [Permission requests](permission-requests.md).

| Key | Default | Meaning |
|---|---|---|
| `ask_access` | `true` | Gives the agent `cactus-perm`. CLI: `-a` |
| `editor` | `$VISUAL`, `$EDITOR`, `nano`, `vi` | The text editor for the `e` answer, such as `vim` or `code --wait` |
| `policy_validation.validate` | `true` | Check requests with IAM Access Analyzer `ValidatePolicy` (when `analysis.auto_minutes` is set) |
| `policy_validation.auto_fix` | `true` | Offer Access Analyzer's corrected statements first |
| `policy_validation.check_access_not_granted` | `false` | Also check requests against `critical_actions` (billed per call) |
| `policy_validation.critical_actions` | IAM, STS, audit and KMS actions | What `check_access_not_granted` checks |

## 4. Agent, editor and the container

| Key | Default | Meaning |
|---|---|---|
| `agent` | `claude-code`; `none` with `ide: cursor` or `kiro` | `claude-code`, `codex`, both (`[claude-code, codex]`, the first is the primary), or `none`: the [editor's own AI](agents-and-editors.md#the-editors-own-ai). CLI: `--agent` |
| `ide` | `vscode` | `vscode`, `cursor` or `kiro`. CLI: `--ide` |
| `auth` | `login` | `login`, or `{mode: bedrock, agent_profile, region, model}`: `agent_profile` is the host profile copied in for the agent (old name `claude_profile`). See [Agent sign-in](sign-in.md) |
| `extensions` | `[]` | Extra editor extensions, besides the agents' own and Live Preview in VS Code; `-ms-vscode.live-server` leaves Live Preview out ([how](container.md#leaving-out-a-built-in-one)). CLI: `-w ext=` |
| `tools` | `[]` | Extra Ubuntu packages in the [tools image](container.md); `-aws-cli`, `-terraform` leave those out. CLI: `-w tool=` |
| `agent_cli` | `false` | Also install the agents' CLI (`claude`, `codex`) in the tools image (old name `claude_cli`) |

**`models`**: the model and the reasoning effort each agent starts with, by agent (`claude-code`, `codex`, `kiro`, `cursor`), each optional:

```yaml
models:
  claude-code: {model: claude-opus-5-5, effort: high}
  codex: {effort: medium}
```

Claude Code and Codex take them in every session, through their managed settings (the user can still change them in a session). Kiro's and Cursor's CLI take them in [remote sessions](remote.md); Cursor picks the effort with the model's variant. Effort: `low`, `medium`, `high`, `xhigh`, `max`, as the model supports.

## 5. Network and git

See [Network access](egress.md) and [Git security](git.md).

| Key | Default | Meaning |
|---|---|---|
| `egress.mode` | `open` | `open` or `allowlist`. CLI: `--egress` |
| `egress.allow` | `[]` | Extra hosts for allowlist sessions: `example.com` or `*.example.com`. CLI: `--egress allow=` |
| `egress.deny` | `[]` | Hosts never reachable, even if a built-in group or `allow` covers them. CLI: `--egress deny=` |
| `egress.undeny` | `[]` | [Built-in deny entries](egress.md#aws-names-refused-by-default) to lift, written as listed there; anything else is an error. Read the warning there first. CLI: `--egress undeny=` |
| `egress.packages` | `true` | Allowlist sessions also reach PyPI, npm and the Terraform registry. CLI: `--egress packages=` |
| `egress.analysis` | `false` | Limit the analysis sandbox to the model's API; always on with `auth: bedrock` |
| `egress.upstream` | none | Your network's own proxy, `http://HOST:PORT`, which allowlist sessions go through ([Behind a company proxy](egress.md#behind-a-company-proxy)). CLI: `--egress upstream=` |
| `git.identity` | `host` | `host`, `none`, or `{name, email}`. CLI: `--git identity=` |
| `git.credentials[]` | `[]` | `host`, `token_file`, optional `username` and `remotes` (owner/repo globs). CLI: `--git token=` |
| `git.ssh_key` | none | A private key for SSH remotes; anything in the container can read it. See [SSH keys](git.md#ssh-keys). CLI: `--git ssh_key=false` |
| `git.clone` | `false` | [Clone mode](git.md#clone-mode): the container works on a copy of the repository; branches come back to yours only when you approve them. `--git clone=true` for one session |
| `git.push_branches` | `["agent/*"]` | In clone mode, the branches (globs) the agent may have pushed back. CLI: `--git push_branches=GLOB` |
| `git.host_config` | `[]` | Keys of your global git config to [carry over](git.md#settings-from-your-own-git-config) (`pull.rebase`, `core.autocrlf`); keys that run commands or give credentials are refused. CLI: `--git host_config=` |

## 6. Reports and monitoring

| Key | Default | Meaning |
|---|---|---|
| `analysis.auto_minutes` | `0` (off) | A [report](reports.md) that long after each session (time for CloudTrail), and the checks on requests. CLI: `--scan after=` |
| `analysis.level` | `critical` | `critical`, `medium` or `low` (also read events). CLI: `cactus scan --level` |
| `analysis.notify` | `true` | Notify the Web UI and VS Code of findings |
| `analysis.monitor_minutes` | `0` (off) | Live monitoring every 5 to 240 minutes. CLI: `--scan every=` |
| `analysis.engine` | the session's agents; `bedrock` when `analysis.profile` is set | Where analyses run (below). CLI: `cactus scan --engine` |
| `analysis.profile` | none | `bedrock`: the host profile Nova runs on (required, and setting it chooses Nova), never copied into a container |
| `analysis.region` | `region`, then the profile's | `bedrock`: Nova's region |
| `budget.agent_tokens` | none | The agents' [token budget](reports.md#session-budget) per session. CLI: `-b tokens=` |
| `budget.aws_usd` | none | The estimated AWS spend per session, in US dollars; needs `analysis.monitor_minutes`. CLI: `-b aws=` |
| `budget.pricing_profile` | the session's profiles | A host profile that may call `pricing:GetProducts`, for the [resource prices](reports.md#costly-commitments-and-the-aws-budget) |
| `budget.enforce` | `false` | Over the budget, stop the session (tokens) or revoke its AWS credentials (AWS); `false`: notify and offer. CLI: `-b enforce=` |
| `logging_account.profile` | none | Host profile of the organization's log archive account |
| `logging_account.region` | the profile's | Its region |
| `logging_account.athena.enabled` | `false` | Query the organization trail with Athena. CLI: `cactus scan --athena` |
| `logging_account.athena.database`, `.table`, `.workgroup` | `cactus_cloudtrail_db`, `cloudtrail_logs`, `cactus-audit` | Written by `cactus setup` |
| `logging_account.athena.output_location` | the workgroup's | An `s3://` URI for the results |
| `logging_account.athena.timeout_seconds` | `300` | Query timeout, 10 to 3,600 |
| `logging_account.athena.organization_id`, `.cloudtrail_bucket`, `.cloudtrail_prefix` | none | Used by `cactus setup` |

**`analysis.engine`** ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)):

- `bedrock`: Amazon Nova on `analysis.profile`, for every session, with no Claude or OpenAI tokens.
- `claude` or `codex`: that agent's CLI in the analysis sandbox, signed in as the agents are (`auth`: their login, or Bedrock with `agent_profile`). A session with agents uses its own, so this only picks between two. A session with none (Cursor's or Kiro's own AI) uses this one.
- Not set: the session's agents (Claude Code if both), whatever `auth` is; `bedrock` if `analysis.profile` is set. With no agent, the `agent:` of the configuration, else Claude Code.

**`logging_account`** is where the report's CloudTrail events come from. With `athena.enabled`, one query covers every account and region, instead of LookupEvents in each. `cactus setup --org` writes it in the organization's file ([The Athena table](aws-setup.md#the-athena-table)).

## 7. Remote

[Remote sessions](remote.md). Off until `remote.profile` is set.

| Key | Default | Meaning |
|---|---|---|
| `remote.profile` | none | The account that runs the instances |
| `remote.subnet` | none (required) | A subnet with a way out to the internet (its NAT gateway); the instance gets a private address only |
| `remote.credentials` | `user` | `user`: your temporary credentials; `role`: the instances' role, trusted by the cactus role of each account ([the two ways](remote.md#the-sessions-aws-credentials)) |
| `remote.mobile_signin` | `false` | With `user`: before your credentials end, a sign-in on your mobile device renews them ([the companion](telegram.md#the-companion-signing-in-on-your-mobile-device)) |
| `remote.instance_profile` | `cactus setup remote`'s | With `role` only: the instances' role |
| `remote.security_group` | made at the first start | One that lets in only SSH from the VPC's EC2 Instance Connect Endpoint |
| `remote.public_subnet` | `false` | Accept a public subnet (an internet gateway, no NAT): the instance gets a public address, closed to the internet ([the subnet](remote.md#a-public-subnet)) |
| `remote.disk_key` | `cactus` | What encrypts the instance's disk: `cactus` (a KMS key of yours that only you may use, made once), `account` (the account's default EBS key), or a KMS key's ARN or alias |
| `remote.region` | the profile's | |
| `remote.instance_type` | `t3.large` | |
| `remote.spot` | `true` | Spot capacity; an interruption stops the instance |
| `remote.volume_gb` | `40` | The encrypted disk, 20 to 500 |
| `remote.idle_minutes` | `15` | The session ends this long after the agent's last turn without a reply |
| `remote.max_hours` | `8` | The instance stops after this, whatever happens (1 to 36) |
| `remote.agent_permissions` | `ask` with Telegram set up (not with Cursor's or Kiro's own CLI), else `edits` | What the agent may do, since nobody is at a terminal to answer its prompts: `ask` (file edits; any other tool call asked on your mobile device), `edits` (file edits; the rest refused) or `all` (every tool), in the container |
| `remote.end_with_credentials` | `false` | End the session when its AWS credentials end (otherwise the agent goes on without AWS) |

## 8. Mobile

[Telegram](telegram.md). Off until `channel.type` is set.

| Key | Default | Meaning |
|---|---|---|
| `channel.type` | none | `telegram`. The bot token and the pairing are kept in `~/.cactus/channel/` (Settings, or `cactus channel setup`) |
| `channel.notify` | `true` | Local sessions' notifications too (answers stay on the computer) |
| `channel.agent_replies` | `true` | Remote sessions: the agent's reply at each turn's end. `false`: only that the turn ended |
| `channel.totp` | on once an authenticator app is set up | High-risk requests approved only with an authenticator code; `false` turns it off |
| `channel.voice` | `false` | Voice messages to remote sessions, transcribed on the instance, sent after `/y` |
| `channel.companion` | none | The address of the companion's page on Telegram Serverless (`https://app<id>.tgcloud.ai/`, from BotFather): what your cactus bot opens for the AWS sign-in remote sessions ask for (`remote.mobile_signin`) |

## 9. Advanced

| Key | Default | Meaning |
|---|---|---|
| `orgs_dir` | `~/.cactus/orgs` | Where organization files live (main file only) |
| `assistant` | `true` | The Web UI's [help assistant](ui.md#the-help-assistant), on the analyses' engine; sends no session data |
| `update_check` | `true` | Ask GitHub once a day for a newer release, shown as a banner; sends nothing about you ([Updating](updating.md)) |
| `allowed_tools` | none (every tool) | The only tools the agent may call, by name or glob (`Read`, `Bash`, `mcp__github__*`); any other call is refused before it runs ([Limiting the agent's tools](agents-and-editors.md#limiting-the-agents-tools)) |
| `debug_renewal_seconds` | none | Renew when fewer than N seconds remain; for testing only |

## Files on your machine

Everything lives under `~/.cactus/` (mode `0700`).

| Path | Content | In the container |
|---|---|---|
| `cactus.yaml`, `orgs/` | Configuration | Never |
| `sessions/<id>/meta.json` | The session record: times, accounts, roles, policies, credentials issued, git review | Never |
| `sessions/<id>/permission-requests.jsonl`, `journal/` ([Chat journal](reports.md#the-chat-journal)), `report.md`, `evidence.json`, `observed-policy.json`, `monitor.jsonl`, `budget.json` | Requests and answers, the recorded chat, reports, monitoring, [budget](reports.md#session-budget) use | Never |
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
| `remote/shadow/` | The folders' shadow repositories (remote sessions' snapshots and results) | Never |
| `channel/` | Your cactus bot's token and pairing, the session bots it made (`session-bots.json`), the authenticator seed; the companion's pairing key | Never (a remote session's instance gets its own bot's token and the seed, in memory) |
| `companion.html` | The companion's page, to upload on Telegram Serverless (`cactus channel companion --page`) | Never |
| `analyzer-token`, `notifications.jsonl`, `update-check.json` | Optional analysis token; notifications; the last check for a new release | Never |
