# Configuration reference

Every setting, with its default. All are optional; most people set only the first two sections.

## Where settings come from

Cactus reads `~/.cactus/cactus.yaml` (or `--config`), with the selected [organization's file](cli.md#settings-per-organization) laid over it. The Web UI edits the same file on each area's page, in its bar and *Configure* tab ([Each page's settings](ui.md#each-pages-settings)); *Settings › Find a setting* finds any key. Annotated example: [examples/cactus.yaml](../examples/cactus.yaml).

Precedence, highest first: command-line options (including [`--set KEY=VALUE`](cli.md#changing-a-setting-for-one-session), for any key), the organization file, the main file, the defaults. An unknown top-level key is ignored with a warning; an unknown key inside a section (`remote`, `git`, `egress`, …) or an invalid value stops the command before any AWS call.

## 1. AWS access

| Key | Default | What it does |
|---|---|---|
| `profiles` | `[default]` | Host profiles from `~/.aws/config` (names or globs) with temporary credentials, each a container profile with those credentials scoped down ([several accounts](cli.md#working-with-several-accounts)). `[]`: no AWS. CLI: `-p` |
| `source_profile` | none | One profile's name: the same as `profiles: [<name>]`; `profiles` wins |
| `default_profile` | none | Also written as the container's `[default]`; without it, commands name their profile |
| `role_name` | none | A [cactus role](aws-setup.md#a-cactus-role) assumed in every profile's account instead of scoping your credentials. CLI: `-s role_name=ROLE` |
| `roles` | `{}` | Per profile glob, first match wins: a cactus role, or `null` for scoped credentials ([other values](aws-setup.md#other-roles-not-recommended)) |
| `region` | each profile's | STS region (a regional endpoint), and the container profiles' region. A profile that names none uses its SSO sign-in's region (`sso_region`), else `us-east-1`. CLI: `--region` |

## 2. Session policies

| Key | Default | What it does |
|---|---|---|
| `policies.default` | `managed: [readonly]` | The [session policy](session-policies.md) when no rule matches. `null`: an unmatched profile is an error |
| `policies.rules[]` | `[]` | `match` (glob or list), `managed` (up to 10 names, short forms or ARNs, copied in), `inline` (a JSON policy file); together within 2,048 characters. CLI: `-p`, `--policy-file` |
| `escalation_guard` | `off` | `off`, `low`, `medium` or `high`: denies against privilege escalation ([Escalation guard](session-policies.md#escalation-guard)). CLI: `-g` |
| `mcp_only` | `false` | AWS only through the AWS MCP Server: a deny on every other request in each session's guard layer, the server given to the agents ([AWS through MCP only](session-policies.md#aws-through-mcp-only)). CLI: `-s mcp_only=true` |
| `destructive_guard` | `off` | `off`, `on` (no delete, terminate or purge) or `own` (only what the agent creates: named with the workspace's marker, EC2, ELB, EFS and VPC Lattice tagged at creation, and its stacks) ([Deletion guard](session-policies.md#deletion-guard)). CLI: `-s destructive_guard=own` |
| `destructive_tag` | `workspace=<marker>` | With `own`: the tag (`key=value`) the agent's EC2, ELB, EFS and VPC Lattice resources get at creation. CLI: `-s destructive_tag=owner=agent` |
| `profile_guards` | none | Profile globs mapped to their own `escalation_guard`, `destructive_guard` and `exfiltration_guard` levels, first match wins; a level left out is the session's ([Guards for one profile](session-policies.md#guards-for-one-profile)). CLI: `-s profile_guards='{"prod":{"destructive_guard":"on"}}'` |
| `ceiling` | none | A policy name or a JSON file under your own permissions that no session policy or grant goes past (scoped credentials; [The ceiling](session-policies.md#the-ceiling)); or a mapping of profile globs to one (or `null`), first match wins |

## 3. Permission requests

[Permission requests](permission-requests.md).

| Key | Default | What it does |
|---|---|---|
| `ask_access` | `true` | Gives the agent `cactus-perm`. CLI: `-a` |
| `editor` | `$VISUAL`, `$EDITOR`, `nano`, `vi` | The text editor for the `e` (edit) answer, such as `vim` or `code --wait` |
| `policy_validation.validate` | `true` | Check requests with IAM Access Analyzer `ValidatePolicy` (when `analysis.auto_minutes` is set) |
| `policy_validation.auto_fix` | `true` | Offer Access Analyzer's corrected statements first |
| `policy_validation.check_access_not_granted` | `false` | Also check requests against `critical_actions` (billed per call) |
| `policy_validation.critical_actions` | IAM, STS, audit, KMS actions, and those that make tokens, API keys or delegations | Checked by the above |

## 4. Agent, editor and the container

| Key | Default | What it does |
|---|---|---|
| `agent` | `claude-code`; `none` with `ide: cursor` or `kiro` | `claude-code`, `codex`, both (`[claude-code, codex]`, the first is primary), or `none`: the [editor's own AI](agents-and-editors.md#the-editors-own-ai). CLI: `--agent` |
| `ide` | `vscode` | `vscode`, `cursor` or `kiro`. CLI: `--ide` |
| `attach` | `ssh` | `ssh`, or `dev-container` (VS Code and Cursor; forwards your SSH agent and credentials). Kiro always attaches over SSH ([how](agents-and-editors.md#how-the-editor-attaches)). CLI: `--ide NAME,attach=WAY` |
| `auth` | `login` | `login`, or `{mode: bedrock, agent_profile, region, model}`: `agent_profile` is the host profile copied in for the agent ([Agent sign-in](sign-in.md)) |
| `auth.host_login` | `separate` | With `login`: `separate` leaves your computer's login alone (sign in once in a session); `share` starts the sessions with the login made on your computer and keeps your Claude Code and Codex signed in (a newer login written back, its access token's account checked), with a risk: a session could switch your computer's agent to another account ([Agent sign-in](sign-in.md#signing-in-with-a-login)) |
| `extensions` | `[]` | Extra editor extensions, besides the agents' own and Live Preview (VS Code). `-ms-vscode.live-server` leaves Live Preview out ([Agent tools](container.md)). CLI: `-w ext=` |
| `tools` | `[]` | Extra Ubuntu packages in the [tools image](container.md). `-aws-cli`, `-terraform` leave those out. CLI: `-w tool=` |
| `dockerfile` | none | [Your own Dockerfile](container.md#your-own-dockerfile) on the tools image: the name of `~/.cactus/dockerfiles/<name>.Dockerfile`, without `FROM`. CLI: `-s dockerfile=NAME` |
| `agent_cli` | `false` | Also install the agents' CLI (`claude`, `codex`) in the tools image; always on without an editor (`--ide none`) |
| `lock_installs` | `false` | No MCP server, hook, plugin or editor extension added inside the session: only this config's ([Locking installs](container.md#locking-installs)). CLI: `-s lock_installs=true` |
| `read_only_folders` | `[]` | Other folders the agent may read (repositories, documentation), mounted read-only at `/read-only/<name>`; a remote session gets a copy of each, never brought back. Your home, its parents and `~/.aws`, `~/.ssh`, `~/.cactus`… are refused ([Read-only folders](container.md#read-only-folders)). CLI: `-s read_only_folders=[~/work/lib]` |
| `mcp_servers` | none | The MCP servers cactus gives the agents: `name: {command, args, env}` or `name: {url}`. Claude Code then runs only these. No secrets: the agent can read them ([Locking installs](container.md#locking-installs)) |

**`models`**: the model and reasoning effort each agent starts with, by agent (`claude-code`, `codex`, `kiro`, `cursor`), each optional:

```yaml
models:
  claude-code: {model: claude-opus-5-5, effort: high}
  codex: {effort: medium}
```

- **Claude Code and Codex** take them in every session, through their managed settings; you can still change them in a session. With `auth: bedrock`, a local Claude Code session runs `auth.model` instead.
- **Kiro's and Cursor's CLI** take them in [remote sessions](remote.md), where a session with Kiro or Cursor and no agent runs their CLI.
- **Model**: any model name or alias the agent takes. The Web UI suggests common ones (Claude Code's aliases `opus`, `sonnet`, `haiku`, `opusplan`, `fable`, `opus[1m]`, `sonnet[1m]`, which follow the latest models; for the others, models their documentation names). What your account may use: `/model` in Codex, `kiro-cli chat --list-models`, Cursor's `agent models`.
- **Effort**, as the model supports: Claude Code `low`, `medium`, `high`, `xhigh`, `max` (`max` is set through `CLAUDE_CODE_EFFORT_LEVEL`, since its settings keep it for one session only), Codex `minimal` to `xhigh`, Kiro's CLI `none` to `max`; Cursor takes none (the model's variant carries it). A level an agent does not take is not passed to it.
- **Web UI**: the start panel shows a model and an effort for each agent of a remote session (with no agent, for Kiro's or Cursor's CLI) and of a scheduled local one, under its first instruction (a local session started now takes them in the editor). *Local › Configure* shows them for each agent the configuration picks and for the editor's own AI; the others are set in *Raw YAML*.

## 5. Network and git

[Network access](egress.md), [Git security](git.md).

| Key | Default | What it does |
|---|---|---|
| `egress.mode` | `open` | `open` or `allowlist`. CLI: `--egress` |
| `egress.allow` | `[]` | Extra hosts for allowlist sessions: `example.com` or `*.example.com`. CLI: `--egress allow=` |
| `egress.deny` | `[]` | Hosts never reachable, even if a built-in group or `allow` covers them. CLI: `--egress deny=` |
| `egress.undeny` | `[]` | Built-in deny entries to lift, exactly as [AWS names refused by default](egress.md#aws-names-refused-by-default) and [AWS sign-in blocked by default](egress.md#aws-sign-in-blocked-by-default) list them (the sign-in ones with `open` too); anything else is an error. CLI: `--egress undeny=` |
| `egress.packages` | `true` | Allowlist sessions also reach PyPI, npm and the Terraform registry. CLI: `--egress packages=` |
| `egress.analysis` | `false` | Limit the analysis sandbox to the model's API; always on with `auth: bedrock` |
| `egress.upstream` | none | Your network's proxy, `http://HOST:PORT`, for allowlist sessions ([Behind a company proxy](egress.md#behind-a-company-proxy)). CLI: `--egress upstream=` |
| `egress.upstream_credentials` | none | A file with `USER:PASSWORD` (`chmod 600`) for that proxy's Basic sign-in; needs `egress.upstream` |
| `egress.exfiltration_guard` | `account` with `allowlist`, else `off` | Denies against moving data out through AWS: `off`, `org` (writes allowed in your AWS Organization) or `account` ([Exfiltration guard](egress.md#exfiltration-guard)). CLI: `--egress exfiltration=` |
| `git.identity` | `host` | `host`, `none`, or `{name, email}`. CLI: `--git identity=` |
| `git.credentials[]` | `[]` | `host`, `token_file` (or `from_host: true`: [your own git's credential](git.md#your-own-gits-credential-off-by-default)), optional `username` and `remotes` (owner/repo globs). CLI: `--git token=` |
| `git.ssh_key` | none | A private key for SSH remotes, readable by anything in the container: use a deploy key. CLI: `--git ssh_key=false` |
| `git.clone` | `false` | [Clone mode](git.md#clone-mode): the container works on a copy; branches come back only when you approve. CLI: `--git clone=true` |
| `git.push_branches` | `["agent/*"]` | In clone mode, the branches (globs) the agent may push back. CLI: `--git push_branches=GLOB` |
| `git.host_config` | `[]` | Keys of your global git config to carry over (`pull.rebase`, `core.autocrlf`); keys that run commands or give credentials are refused. CLI: `--git host_config=` |

## 6. Reports and monitoring

[Reports and monitoring](reports.md), [Session budget](budget.md).

| Key | Default | What it does |
|---|---|---|
| `analysis.auto_minutes` | `0` (off) | A report that long after each session (time for CloudTrail), and the checks on requests. CLI: `--scan after=` |
| `analysis.level` | `critical` | `critical`, `medium` or `low` (also read events). CLI: `cactus scan --level` |
| `analysis.notify` | `true` | Notify the Web UI and VS Code of findings |
| `analysis.monitor_minutes` | `0` (off) | Live monitoring every 5 to 240 minutes. CLI: `--scan every=` |
| `analysis.engine` | the session's agents; `bedrock` when `analysis.profile` is set | Where analyses run: `bedrock` (Amazon Nova on `analysis.profile`), or `claude`/`codex` (that agent's CLI in the analysis sandbox, chosen only when a session has both agents or none) ([Which model](reports.md#which-model-runs-the-analyses)). CLI: `cactus scan --engine` |
| `analysis.profile` | none | The host profile Nova runs on; setting it chooses `bedrock`. Never copied into a container |
| `analysis.region` | `region`, then the profile's | Nova's region |
| `budget.agent_tokens` | none | The agents' [token budget](budget.md) per session. CLI: `-b tokens=` |
| `budget.aws_usd` | none | The estimated [AWS spend](budget.md) per session, in US dollars; needs `analysis.monitor_minutes`. CLI: `-b aws=` |
| `budget.pricing_profile` | the session's profiles | A host profile allowed `pricing:GetProducts`, for the AWS budget's prices |
| `budget.enforce` | `false` | Over budget, stop the session (tokens) or revoke its AWS credentials (AWS); `false`: notify and offer it. CLI: `-b enforce=` |
| `logging_account.profile` | none | Host profile of the organization's log archive account |
| `logging_account.region` | the profile's | |
| `logging_account.athena.enabled` | `false` | Query the organization trail with Athena: one query for every account and region ([The Athena table](aws-setup.md#the-athena-table)). CLI: `cactus scan --athena` |
| `logging_account.athena.database`, `.table`, `.workgroup` | `cactus_cloudtrail_db`, `cloudtrail_logs`, `cactus-audit` | Written by `cactus setup --org` |
| `logging_account.athena.output_location` | the workgroup's | An `s3://` URI for the results |
| `logging_account.athena.timeout_seconds` | `300` | 10 to 3,600 |
| `logging_account.athena.organization_id`, `.cloudtrail_bucket`, `.cloudtrail_prefix` | none | Used by `cactus setup` |

## 7. Remote

[Remote sessions](remote.md). Off until `remote.profile` is set.

| Key | Default | What it does |
|---|---|---|
| `remote.profile` | none | The account that runs the instances |
| `remote.subnet` | none | A subnet with a way out: best behind a NAT gateway, with a private address only (a public subnet needs `remote.public_subnet`). *Set up* can make one and write it here |
| `remote.mobile_signin` | `false` | Before your credentials end, a sign-in on your phone renews them ([Telegram](telegram.md)) |
| `remote.security_group` | made at the first start | One that lets in only SSH from the VPC's EC2 Instance Connect Endpoint |
| `remote.public_subnet` | `false` | Accept a public subnet (internet gateway, no NAT); the instance gets a public address, closed to the internet |
| `remote.disk_key` | `cactus` | What encrypts the disk. `cactus`: a KMS key only you may use, one per session unless *Set up* keeps one. `account`: the default EBS key. Or a KMS key ARN or alias |
| `remote.region` | the profile's | The instances' region |
| `remote.instance_type` | `t3.large` | The instance type |
| `remote.spot` | `true` | Spot capacity; an interruption stops the instance |
| `remote.volume_gb` | `40` | The encrypted disk, 20 to 500 |
| `remote.idle_minutes` | `15` | End this long after a turn you did not answer |
| `remote.done_minutes` | `5` | End this long after the agent said the task is done, unless you reply |
| `remote.max_hours` | `8` | The instance stops after this, whatever happens (1 to 36) |
| `remote.agent_permissions` | `ask` with Telegram (not Cursor's or Kiro's CLI), else `edits` | With nobody at a terminal: `ask` (edits allowed except outside the folder or into agent and editor settings; other tool calls asked on your phone), `edits` (edits only; not with Codex) or `all` (every tool, in the container) |
| `remote.end_with_credentials` | `false` | End the session with its AWS credentials (else the agent goes on without AWS) |
| `remote.git_history` | `true` | A folder that is a git repository: its current branch goes with its history and the agent's commits come back onto it ([With the git history](remote.md#with-the-git-history)); `false`: files only |
| `remote.templates` | `{}` | Named ways to start ([below](#remote-templates)) |
| `remote.template` | none | The template a start uses when it names none. CLI: `--template` |
| `remote.folders` | `~/cactus-remote` | Where sessions on a [new folder](remote.md#on-a-new-folder) come back, each in a folder of its name. CLI: `--new-folder` |

### Remote templates

**`remote.templates.<name>`** (lowercase letters, digits and `-`; up to 20), each key optional ([Templates](remote.md#templates)):

| Key | Default | What it does |
|---|---|---|
| `description` | none | Shown in the form and the plan |
| `repos` | `[]` | Up to 10 repositories cloned on the instance into a new folder: an `https://` URL without credentials (a private one's token comes from `git.credentials`), or `{url, branch, path}`; `path`: a folder name, or `.` for a single repository in the folder itself |
| `base` | `debian-13` | `debian-13`, `debian-12`, or an image the instances' account owns (`ami-…`) |
| `tools` | `[]` | Packages added to `tools` |
| `instance_type`, `volume_gb`, `spot` | `remote.`'s | The instance |
| `setup` | none | A command run in the container before the first turn |
| `task` | none | The first instruction when none is given |
| `instructions` | none | Added to the agent's instructions |

## 8. Mobile

[Telegram](telegram.md). Off until `channel.type` is set.

| Key | Default | What it does |
|---|---|---|
| `channel.type` | none | `telegram`. The bot token and pairing live in `~/.cactus/channel/`, not here (*Mobile › Status*, or `cactus setup channel`) |
| `channel.notify` | `false` | A local session started from the Web UI or VS Code gets a chat of its own: its requests to answer there too, its alerts ([Telegram](telegram.md#a-local-sessions-chat)) |
| `channel.agent_replies` | `true` | Remote sessions: the agent's reply at each turn's end, and its last message when the session ends during a turn. `false`: only that the turn or session ended |
| `channel.totp` | on once an authenticator app is set up | High-risk requests need an authenticator code. `false` does not relax that: they then cannot be approved from the phone |
| `channel.voice` | `false` | Voice messages to remote sessions, transcribed on the instance, sent after `/y` |
| `channel.voice_languages` | any | The languages you speak in voice messages (`[it, en]`): the transcription chooses among them |
| `channel.commands` | `false` | Your cactus chat takes [commands](telegram.md#commands-in-your-cactus-chat): resume, continue, start on a new folder (starting an instance needs a code from the authenticator's entry for starts, `cactus setup channel --totp-starts`). Read only while `cactus-ui` or `cactus schedule run` runs |

The companion's page (for `remote.mobile_signin`) has no setting: cactus hosts it in the account of `remote.profile`.

## 9. Advanced

| Key | Default | What it does |
|---|---|---|
| `orgs_dir` | `~/.cactus/orgs` | Where organization files live (main file only) |
| `assistant` | `true` | The Web UI's [help assistant](ui.md#the-help-assistant), on the analyses' engine. It sends no session data |
| `assistant_model` | `haiku` | The Claude model the help assistant asks in the analysis sandbox (a name or alias, as `models` takes) |
| `assistant_code` | `true` | The help assistant also reads the excerpts of Cactus's own source (your checkout's tracked files) that match the question; never your workspaces |
| `update_check` | `true` | Ask GitHub once a day for a newer release, shown as a banner; sends nothing about you ([Updating](updating.md)) |
| `cleanup.auto` | `true` | When a session ends and no other runs, remove the work images no session can use any more or used in `cleanup.images_days` days ([Disk space](container.md#disk-space)); records and folders stay |
| `cleanup.images_days` | `30` | How long an unused work image is kept, for the automatic cleanup and `cactus sweep`; `0` keeps them (only images no session can use go) |
| `canaries.container.aws` | `false` | [Canaries](canaries.md) (experimental): decoy AWS names in each session's container, alerted on when a call uses one |
| `canaries.container.network` | `false` | A decoy host and token in each container; allowlist sessions only |
| `canaries.host.cactus_files` | `false` | This computer's canary line in `cactus.yaml`, written once you confirm it (`cactus settings canaries`, main file only) |
| `canaries.host.user_files` | `[]` | The same line in `~/.aws/config`, `~/.aws/credentials`, `~/.ssh/config`, each once you confirm it |
| `allowed_tools` | none (every tool) | The only tools the agent may call, by name or glob (`Read`, `Bash`, `mcp__github__*`); any other call is refused before it runs ([Limiting the agent's tools](container.md#limiting-the-agents-tools)) |
| `debug_renewal_seconds` | none | Renew when fewer than N seconds remain. For testing only |

## 10. Usage limits

When Claude Code or Codex reaches its plan's usage limit, you are told and asked whether to resume it when the limit resets ([Limits and scheduling](usage-limits.md)).

| Key | Default | What it does |
|---|---|---|
| `resume.local` | `false` | Local sessions resume by themselves when the limit resets; you can still move or cancel it |
| `resume.remote` | `true` | Remote sessions wait on their instance and resume, within `remote.max_hours` |
| `resume.message` | *Your usage limit has reset. Carry on with the task where you left off…* | The instruction the agent resumes with (up to 2,000 characters) |
| `resume.permissions` | `edits` | What a resumed local agent may do with nobody at the editor: `edits` (file edits and `cactus-perm`) or `all` (every tool). Codex runs as it always does in the container |

## Files on your machine

Everything lives under `~/.cactus/` (mode `0700`).

| Path | Content | In the container |
|---|---|---|
| `cactus.yaml`, `orgs/` | Configuration | Never |
| `sessions/<id>/meta.json` | The record: times, accounts, your identity in each, policies, credentials issued (their access keys), git review | Never |
| `sessions/<id>/permission-requests.jsonl`, `journal/` (the [chat journal](reports.md#the-chat-journal)), `report.md`, `evidence.json`, `observed-policy.json`, `monitor.jsonl`, `budget.json` | Requests and answers, the recorded chat, reports, monitoring, budget use | Never |
| `sessions/<id>/resume.json`, `resume-request.json` | The usage limit and its resume; an answer from the Web UI, `cactus start --continue` or the phone | Never |
| `sessions/<id>/aws/` | Credentials, deleted at stop | Read-only, as `~/.aws` |
| `sessions/<id>/git/` | Git configuration and tokens, deleted at stop | Read-only |
| `sessions/<id>/egress/` | The network allowlist and its log | Never (only the proxy) |
| `sessions/<id>/record/`, `record-ack/` | The agent's hook records, and the host's answers | Read-write, and read-only |
| `sessions/<id>/context/` | Managed instructions and settings | Read-only, as `/etc/claude-code` and/or `/etc/codex` |
| `workspaces/<hash>/claude-data/`, `codex-data/` | Agent state (history, settings) | Read-write, as `~/.claude` or `~/.codex` |
| `dockerfiles/<name>.Dockerfile` | [Your own layer](container.md#your-own-dockerfile) on the tools image | Never (built on your machine) |
| `workspaces/<hash>/kiro-data/` | Kiro's login for its own AI (`ide: kiro`) | Read-write, as `~/.aws/sso/cache` |
| `workspaces/<hash>/policies/` | Permissions saved with *Always* | Never |
| `claude-auth/`, `codex-auth/`, `kiro-auth/` | The shared logins | Copied into each workspace |
| `ssh/` | Cactus's own SSH key, for the editor's SSH attach | The public half, read-only |
| `remote/<id>/` | A [remote session](remote.md): its state and SSH key (deleted with its instance) | Never |
| `remote/shadow/` | Shadow repositories: remote sessions' snapshots and results | Never |
| `schedule.json`, `schedule.lock`, `schedule-logs/` | Scheduled continuations, the lock of the process that runs them, each run's output | Never |
| `channel/` | The cactus bot's token and pairing, its session bots (`session-bots.json`), the authenticator seeds (the sessions', and the starts' that never leaves), the companion's key and page (`companion-page.json`) | Never (a remote instance gets its session bot's token and the sessions' seed, in memory) |
| `ca-certificates.pem` | Optional: CAs of a company proxy that inspects TLS, built into the images ([how](troubleshooting.md#starting-a-session)) | In the images' certificate store |
| `api-token`, `analyzer-token`, `notifications.jsonl`, `update-check.json` | The Web UI's token; an optional analysis token; notifications; the last release check | Never |
| `host-canaries.json`, `canaries/` | The [canaries](canaries.md)' host token and the lines written; your own decoy templates | Never |
| `sessions/<id>/canaries.json` | What the session's canaries planted, and where | Never |
