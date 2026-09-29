# Configuration reference

Cactus reads `~/.cactus/cactus.yaml`, or the file given with `--config`, with an organization's file laid over it when one is selected. Every key is optional. Command-line options win over the organization file, which wins over the main file, which wins over the defaults. [examples/cactus.yaml](../examples/cactus.yaml) is an annotated example; the Web UI's **Settings** page edits the same file.

The keys are grouped in the same seven sections here, in the example file and on the **Settings** page. Most people only ever set the first two.

**Topics**

1. [AWS access](#1-aws-access)
2. [Session policies](#2-session-policies)
3. [Permission requests](#3-permission-requests)
4. [Agent, editor and the container](#4-agent-editor-and-the-container)
5. [Network and git](#5-network-and-git)
6. [Reports and monitoring](#6-reports-and-monitoring)
7. [Advanced](#7-advanced)
- [Files on your machine](#files-on-your-machine)

## 1. AWS access

| Key | Default | Meaning |
|---|---|---|
| `profiles` | `[default]` | Host profiles, names or globs from `~/.aws/config`; each becomes a container profile. `[]` means no AWS access. `source_profile: <name>` is a one-profile alias. CLI: `-p` |
| `default_profile` | none | A profile also written as the container's `[default]`; without it every command names its profile |
| `role_name` | `CactusAgentRole` | The IAM role assumed in every account. CLI: `-r ROLE` |
| `roles` | `{}` | Profile glob → role name, first match wins, for accounts whose role has another name. CLI: `-r PROFILE=ROLE` |
| `region` | each profile's | Region for the STS calls. CLI: `--region` |

## 2. Session policies

| Key | Default | Meaning |
|---|---|---|
| `policies.default` | `managed: [ReadOnlyAccess]` | The session policy of a profile no rule matches; `null` makes an unmatched profile an error |
| `policies.rules[]` | `[]` | `match` (glob or list), `managed` (up to 10 names, short forms or ARNs), `inline` (a JSON policy file). CLI: `-p PROFILE=POLICY`, `--policy-file` |
| `escalation_guard` | `off` | `off`, `low`, `medium` or `high`. CLI: `-g`. See [Session policies](session-policies.md#escalation-guard) |

## 3. Permission requests

| Key | Default | Meaning |
|---|---|---|
| `ask_access` | `true` | Managed instructions and `cactus-perm` for permission requests. CLI: `-a` |
| `editor` | `$VISUAL`, `$EDITOR`, `nano`, `vi` | The text editor for the `e` answer to a permission request, e.g. `vim` or `code --wait` (the editor that opens on the container is `ide`) |
| `policy_validation.validate` | `true` | IAM Access Analyzer `ValidatePolicy` on requests (when `analysis.auto_minutes` is set) |
| `policy_validation.auto_fix` | `true` | Offer Access Analyzer's corrected statements first |
| `policy_validation.check_access_not_granted` | `false` | Also check requests against `critical_actions` (billed per call) |
| `policy_validation.critical_actions` | IAM, STS, audit and KMS actions | What `check_access_not_granted` asks about |

## 4. Agent, editor and the container

| Key | Default | Meaning |
|---|---|---|
| `agent` | `claude-code`; `none` with `ide: cursor` or `kiro` | The coding agent in the container: `claude-code` or `codex`, a list for both side by side (`[claude-code, codex]`, the first being the primary one), or `none` for the editor's own AI only. CLI: `--agent`. See [Agents and editors](agents-and-editors.md#the-editors-own-ai) |
| `ide` | `vscode` | The editor that opens on the container: `vscode`, `cursor` or `kiro`. CLI: `--ide` |
| `auth` | `login` | `login`, or `{mode: bedrock, agent_profile, region, model}`: `agent_profile` (formerly `claude_profile`, still read) is the host profile prepared for the agent and copied into the container; the analyses then run on Nova with `analysis.profile`. See [Agent sign-in](sign-in.md) |
| `extensions` | `[]` | Extra editor extensions, besides the agents' own (and Live Preview in VS Code). CLI: `-e` |
| `tools` | `[]` | Extra Ubuntu packages in the tools image. CLI: `-t` |
| `agent_cli` | `false` | Also install the agents' CLI (`claude`, `codex`, or both) in the tools image; `claude_cli`, its former name, is still read |

## 5. Network and git

| Key | Default | Meaning |
|---|---|---|
| `egress.mode` | `open` | `open` or `allowlist`. CLI: `--egress`. See [Network access](egress.md) |
| `egress.allow` | `[]` | Extra hosts for allowlist sessions: `example.com` or `*.example.com` |
| `egress.deny` | `[]` | Hosts never reachable, even when a built-in group or `allow` covers them |
| `egress.packages` | `true` | Allowlist sessions also reach PyPI, npm and the Terraform registry |
| `egress.analysis` | `false` | Confine the analysis sandbox to the model's API |
| `git.identity` | `host` | `host`, `none`, or `{name, email}`. See [Git security](git.md) |
| `git.credentials[]` | `[]` | `host`, `token_file`, optional `username` and `remotes` (owner/repo globs) |
| `git.ssh_key` | none | A private key copied into the session for SSH remotes; whatever runs in the container can read it. See [SSH keys](git.md#ssh-keys) |
| `git.host_config` | `[]` | Keys of your global git config to carry into the session (`pull.rebase`, `core.autocrlf`). Keys that run commands or hand out credentials are refused. See [Settings from your own git config](git.md#settings-from-your-own-git-config) |

## 6. Reports and monitoring

| Key | Default | Meaning |
|---|---|---|
| `analysis.auto_minutes` | `0` (off) | A report that many minutes after each session ends (time for CloudTrail), and the checks on permission requests. CLI: `--report-after` |
| `analysis.level` | `critical` | `critical`, `medium` or `low` (also read events). CLI: `cactus report --level` |
| `analysis.notify` | `true` | Notify the Web UI and VS Code when a report or the monitor finds something |
| `analysis.monitor_minutes` | `0` (off) | Live monitoring every N minutes, 5 to 240. CLI: `--monitor-every`. See [Reports and monitoring](reports.md#live-monitoring) |
| `analysis.engine` | The session's agents: `claude`, or `codex` with Codex alone; `bedrock` with `auth: bedrock` | Where reports, request reviews and monitoring run: `bedrock` (Amazon Nova, no Claude or OpenAI tokens) for every session; `claude` or `codex` only picks between a session's two agents, since each session uses its own agents' CLI in the sandbox. CLI: `cactus report --engine` forces one. See [Which model runs the analyses](reports.md#which-model-runs-the-analyses) |
| `analysis.profile` | none | `bedrock`: the host profile Nova runs on (required); never copied into a container |
| `analysis.region` | `region`, then the profile's | `bedrock`: the region Nova is called in |
| `logging_account.profile` | none | Host profile of the organization's log archive account |
| `logging_account.region` | the profile's | Its region |
| `logging_account.athena.enabled` | `false` | Query the organization trail with Athena instead of LookupEvents. CLI: `cactus report --athena` |
| `logging_account.athena.database`, `.table`, `.workgroup` | `cactus_cloudtrail_db`, `cloudtrail_logs`, `cactus-audit` | Written by `cactus setup` |
| `logging_account.athena.output_location` | the workgroup's | An `s3://` URI for the results |
| `logging_account.athena.timeout_seconds` | `300` | Query timeout, 10 to 3,600 |
| `logging_account.athena.organization_id`, `.cloudtrail_bucket`, `.cloudtrail_prefix` | none | Descriptive; used by `cactus setup` |

## 7. Advanced

| Key | Default | Meaning |
|---|---|---|
| `orgs_dir` | `~/.cactus/orgs` | Where organization files live (main file only); point it at a shared folder to share them |
| `debug_renewal_seconds` | none | Renew when fewer than N seconds remain; for testing renewal only |

Unknown keys produce a warning. Invalid values stop the command before any AWS call.

## Files on your machine

Everything lives under `~/.cactus/` (mode `0700`) and stays on your machine unless the table says otherwise.

| Path | Content | In the container |
|---|---|---|
| `cactus.yaml`, `orgs/` | Configuration | Never |
| `sessions/<id>/meta.json` | The session record: times, profiles, accounts, roles, policies, every credential issued, git review | Never |
| `sessions/<id>/aws/` | The session's credentials; deleted at stop | Read-only, as `~/.aws` |
| `sessions/<id>/git/` | The session's git configuration and tokens; tokens deleted at stop | Read-only |
| `sessions/<id>/egress/` | The network allowlist and its log | Never (the proxy only) |
| `sessions/<id>/permission-requests.jsonl` | Every request and answer | Never |
| `sessions/<id>/journal/` | The chat as the host recorded it ([Chat journal](chat-journal.md)) | Never |
| `sessions/<id>/record/`, `record-ack/` | The agent's hooks' records, and the host's answers | Read-write, and read-only |
| `sessions/<id>/context/` | The agents' managed instructions and settings | Read-only, as `/etc/claude-code` and/or `/etc/codex` |
| `sessions/<id>/report.md`, `evidence.json`, `observed-policy.json`, `monitor.jsonl` | Reports and monitoring | Never |
| `workspaces/<hash>/claude-data/`, `codex-data/` | The workspace's agent state (history, settings) | Read-write, as `~/.claude` or `~/.codex` |
| `workspaces/<hash>/kiro-data/` | Kiro's login for its own AI (`ide: kiro`) | Read-write, as `~/.aws/sso/cache` |
| `workspaces/<hash>/policies/` | Permissions saved with *Always* | Never |
| `claude-auth/`, `codex-auth/`, `kiro-auth/` | The shared logins | Copied into each workspace |
| `ssh/` | Cactus's own SSH key, for Kiro sessions | The public half, read-only |
| `analyzer-token` | Optional token for the analysis | Never |
| `notifications.jsonl` | Notifications for the Web UI and VS Code | Never |
