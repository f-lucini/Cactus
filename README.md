# Cactus

**C**oding **A**gents **C**loud **T**emporary **U**ser **S**essions.

Run **Claude Code (VS Code extension)** inside a devcontainer with AWS credentials that are:

- **Temporary**: role-chained STS credentials, 1 hour maximum
- **Restricted**: by a session policy per profile (`ReadOnlyAccess` by default, mapped per account in the config)
- **Rotated automatically**: while the session is open
- **Traceable**: `RoleSessionName = claude-<session-id>` in CloudTrail, with the user established from `sts:SourceIdentity` or the AssumeRole event rather than from a name the caller chose ([docs/AUDIT.md](docs/AUDIT.md)), plus an offline activity report

Everything runs locally. The only thing deployed in AWS is the IAM role that Claude assumes, one per account (plus, optionally, an Athena table over the organization trail for the reports), and `cactus setup` deploys it from one file:

![A developer with one role in one account](docs/images/cactus-developer.png)

For an organization, see the examples by environment and by team in [docs/SETUP.md](docs/SETUP.md#examples).

## Quick start

```bash
pip install --user -e .

# Once: the role Claude assumes, in one account or on your organization's OUs
aws sso login
cactus setup examples/setup/developer.yaml --profile <your profile>   # set permission_set to yours first; or environments.yaml / teams.yaml

# Every session
cactus ~/my-project        # shows the policy table, writes .devcontainer/devcontainer.json, opens VS Code
# ... work ...
# Ctrl+C, or from another terminal:
cactus stop ~/my-project

# Later (CloudTrail needs ~15 minutes): what did the session actually do?
cactus report <session-id>
```

If the workspace directory does not exist, the tool asks before creating it. The first time, sign in to Claude Code inside the container: the login is saved on the host and shared by every later session on any workspace.

See [docs/SETUP.md](docs/SETUP.md) for the step-by-step guide, including WSL, [docs/SECURITY.md](docs/SECURITY.md) for the security model, the threat model and the known gaps, and [docs/AUDIT.md](docs/AUDIT.md) for what a finished session can be shown to have done, and by whom.

## Commands

| Command | What it does |
|---|---|
| `cactus start <ws>` (or just `cactus <ws>`) | Offer to create `<ws>` if missing, resolve the profiles, their roles and their policies, ask for confirmation, assume the role in each account, write the credentials, generate `devcontainer.json`, open VS Code, rotate until stopped |
| `cactus stop <ws>` | Stop the session running on that workspace from another terminal; also cleans up after a crashed one |
| `cactus report [<session-id>]` | Offline activity analysis of a finished session (see [Activity report](#activity-report)); without an id, lists recent sessions |
| `cactus setup <file>` | Deploy the AWS side described by a setup file: the cactus roles (StackSets on OUs from the management account, or stacks in one account), optionally the Athena table in the log archive account, and the matching client settings as an organization file. `--dry-run` shows the plan. See [docs/SETUP.md](docs/SETUP.md#4-deploy-the-aws-side-cactus-setup) |

### `start` options

| Option | Meaning |
|---|---|
| `--permission/-p PROFILE[=POLICY]` | Host AWS profile (name or glob) to include, and the managed policy for its session: a **short form** (`readonly`, `poweruser`, `viewonly`), a policy name or an ARN. Without `=POLICY` the profile gets the policy the config maps to it (`ReadOnlyAccess` by default). Repeat for several profiles, or several policies for one profile. Overrides `profiles` |
| `--no-aws` (or `-p none`) | **No AWS credentials** in this session: no role is assumed, nothing is written under `~/.aws` and the directory is not mounted. The sandbox, the tools image, the git review and the workspace work as usual; `cactus-perm` is not mounted (nothing to ask for) and no activity report is produced. `none`, `null`, `off` and `-` all work after `-p`; it cannot be combined with a profile. `profiles: []` in the config is the same thing |
| `--policy-file [PROFILE=]PATH` | Inline JSON policy file, added to the session policy of the matching profiles (of every profile without `PROFILE=`) |
| `--role/-r [PROFILE=]ROLE` | Name of the IAM role to assume in each account (default `CactusAgentRole`); with `PROFILE=` only for the matching profiles; repeatable. Overrides `role_name` / `roles` |
| `--region REGION` | Region for the STS calls |
| `--ask-access/-a true\|false` | Tell Claude the session's policies and rules through a managed `CLAUDE.md`, and let it ask you for extra AWS permissions with `cactus-perm` (you answer `y`/`a`/`e`/`n` on this terminal; `e` edits the statements in your editor first — set `editor:` in the config, e.g. `vim`). **On by default**; `false` mounts neither (see [Permission requests](#permission-requests-cactus-perm)) |
| `--escalation-guard/-g off\|low\|medium\|high` | Privilege-escalation denies added to this session's inline policy (default from the config's `escalation_guard`, `off`); each level is a compact set that leaves room for grants (see [Escalation guard](#escalation-guard)) |
| `--extension/-e ID` | Extra VS Code extension (`publisher.name`) for this session, added to the config's `extensions`; repeatable |
| `--tool/-t PACKAGE` | Extra Ubuntu package baked into the tools image for this session, added to the config's `tools` (a new set builds a new image once); repeatable |
| `--config/-c PATH` | Config file (default `~/.cactus/cactus.yaml`) |
| `--yes/-y` | Skip the confirmations (policy table, creation of a missing workspace directory) |
| `--no-ide` | Do not open VS Code (use the `devcontainer` CLI or open the folder yourself) |

```bash
cactus ~/proj -p default=poweruser              # one account, PowerUserAccess session
cactus ~/proj -p dev=poweruser -p prod          # dev power-user, prod as configured (read-only)
cactus ~/proj -p 'dev-*=readonly' -p 'dev-*=AWSLambda_FullAccess' --policy-file 'dev-*=~/extra.json'
cactus ~/proj -p none                           # the sandbox without any AWS credentials
```

Role vs policy: the **role** is *who* the session is in each account (fixed, deployed once); the **session policy** is *what it may do* (chosen per session, per profile). Effective permissions = role's own policy ∩ session policy, minus the role's denies.

`report` options: `--no-analysis` (collect the evidence and the deterministic findings only, no Docker, no Claude), `--build` (rebuild the analyzer image), `--level critical|medium|low` (override the config; `low` also pulls read events), `--config/-c`. The report is **not** run automatically: the analysis sends the session's chat and AWS activity to a model, so it is opt-in. Set `analysis.auto: true` to have it run `analysis.delay_minutes` after a session ends. Also `--org NAME` (organization settings), `--athena true|false` (query the logging account instead of CloudTrail LookupEvents), `--bedrock true|false` and `--no-notify`. See [docs/AUDIT.md](docs/AUDIT.md).

### Web UI and VS Code extension

`pip install -e '.[ui]'` adds `cactus-ui`, which starts a local API (`127.0.0.1:8420`), opens the Web UI in the browser and puts a **Cactus UI** shortcut on the desktop the first time. The Web UI covers the same things as the terminal: starting sessions (every `start` option, with the equivalent command shown under *Advanced*), answering `cactus-perm` requests, reports, the config file, and this documentation. A VS Code extension talks to the same API. See [docs/ui-installation.md](docs/ui-installation.md).

## How it works

```
host                                                    container
────────────────────────────────────────────────        ──────────────────────────────────────────────
aws sso login  (your admin permission set, manual)
cactus start ~/proj
  ├─ profiles: [dev-payments, prod-*]  ──▶ host profiles, globs expanded from ~/.aws/config
  ├─ per profile: sts:GetCallerIdentity, role from roles / role_name, policy from policies.rules / default (fail-closed)
  ├─ prints  profile → account → role → managed policies → inline file,  asks Y/N
  ├─ per profile: sts:AssumeRole <role> in that account
  │     + managed session policies (ReadOnlyAccess by default)
  │     + inline session policy: your JSON + deny sts:AssumeRole* (+ the escalation-guard set, if on)
  ├─ ~/.cactus/sessions/<id>/aws/         ──▶ ~/.aws  (read-only: the AWS default location)
  │       dev-payments.json, prod-a.json                  no AWS_CONFIG_FILE, no credentials file possible
  │       config    [default] = first profile, [profile prod-a] ...   credential_process=cat ~/.aws/<profile>.json
  ├─ ~/.cactus/workspaces/<hash>/claude-data ──▶ ~/.claude   (per workspace)
  │       .credentials.json  ◀──▶  ~/.cactus/claude-auth/.credentials.json   (shared login: the host copies
  │                                the newer over the older, at start, once a second, at stop; nothing is mounted)
  ├─ [ask_access, default]  sessions/<id>/context/CLAUDE.md ──▶ /etc/claude-code/CLAUDE.md  (read-only, managed instructions)
  │                          sessions/<id>/bin/cactus-perm ──▶ /usr/local/bin/cactus-perm  (read-only)
  │                          sessions/<id>/requests/  ◀── /run/cactus/requests   (container writes)
  │                          sessions/<id>/responses/ ──▶ /run/cactus/responses  (read-only)
  │                          you answer y / a / e / n on this terminal; `e` edits the statements in $EDITOR first,
  │                          `a` also writes workspaces/<hash>/policies/<profile>.json
  └─ one loop renews every profile 20 min before expiry; Ctrl+C / stop deletes the files, removes the container
     and closes that session's VS Code window (WSL)

The container uses a **prebuilt tools image** (`cactus-devcontainer`), built once by the tool on the first start
from [src/devcontainer-image/Dockerfile](src/devcontainer-image/Dockerfile) and reused by every
later session. The tools are installed at build time (as root, into `/usr/local`, from verified sources), so nothing is
downloaded and nothing is compiled when the container *starts* — the start is a plain run. `devcontainer.json` references
the image by name and declares **no features**, which is what makes starts fast.

| Tool | Source | When |
|---|---|---|
| AWS CLI v2 | official installer, GPG-signature verified | always |
| Terraform | HashiCorp APT repo, GPG-verified | always |
| Claude Code CLI (`claude` in the terminal) + Node.js | npm, in a separate image tag `cactus-devcontainer-cli` | `claude_cli: true` only |
| Your `tools` (Ubuntu packages, e.g. `jq`, `ripgrep`) | the distro's APT repositories, APT-verified; the image tag carries a hash of the set | `tools: [...]` or `--tool` |

The Claude Code **VS Code extension** is always installed and needs no CLI. `claude_cli` is baked into the image once (a
separate tag), so it costs a single image build, not time on every start — there is no per-start CLI flag any more. With it
on, `DISABLE_AUTOUPDATER=1` keeps the CLI from downloading a newer copy of itself at run time (rebuild the image to update).
There is no `postStartCommand`: nothing runs when the container starts.

The image is built only when it is missing; to rebuild it (to update a tool or change `claude_cli`), remove it and start
again: `docker rmi cactus-devcontainer cactus-devcontainer-cli` (plus any `cactus-devcontainer-*-<hash>` image built for a
`tools` set: `docker images 'cactus-devcontainer*'`). To add your own extensions or tools, see [docs/EXTENDING.md](docs/EXTENDING.md).

cactus report <id>                     (host only, later)
  ├─ chat from workspaces/<hash>/claude-data (transcript, session window)
  ├─ cloudtrail:LookupEvents per AccessKeyId, readOnly=false, each region + us-east-1  (host profiles)
  ├─ deterministic findings + observed-actions policy ──▶ sessions/<id>/evidence.json, observed-policy.json
  └─ Claude CLI in a locked-down container, no tools ──▶ sessions/<id>/report.md
```

Host layout under `~/.cactus/`:

| Path | Purpose | Mounted |
|---|---|---|
| `cactus.yaml` | Tool config | never |
| `sessions/<id>/meta.json` | Audit record: times, profiles, accounts, role ARNs, regions, resolved policies, every AccessKeyId issued (per profile), git findings | never |
| `sessions/<id>/aws/` | That session's credentials, one file per profile, plus the AWS `config`; deleted at stop | yes, read-only, as `~/.aws` |
| `sessions/<id>/context/CLAUDE.md` | The session's instructions for Claude (`ask_access`) | yes, read-only, as `/etc/claude-code` |
| `sessions/<id>/bin/cactus-perm`, `requests/`, `responses/`, `permission-requests.jsonl` | The permission request command, its two directories and the log of every request and answer (`ask_access`) | command and responses read-only, requests read-write, log never |
| `sessions/<id>/evidence.json`, `observed-policy.json`, `report.md` | Written by `cactus report` | never (the prompt file is mounted read-only into the *analysis* container while it runs, then deleted) |
| `analyzer-token` | Optional: `claude setup-token` output or API key for the analysis sandbox, mode 0600; without it the report uses `claude-auth/.credentials.json` | never (passed to the analysis container as an environment variable) |
| `sessions/<id>/agent-auth/bedrock.json` | `auth: bedrock` only: Claude Code's invoke-only Bedrock credentials, renewed with the session, deleted at stop | yes, read-only, at `/run/cactus/agent-auth` |
| `claude-auth/.credentials.json` | Claude Code login, shared by every workspace: kept equal to each workspace's `claude-data/.credentials.json` by the host, newest wins | never (copied, not mounted) |
| `workspaces/<hash>/claude-data/` | That workspace's `~/.claude` (history, IDE lock files, MCP config, hooks, synced skills, the login copy), kept between sessions | yes, read-write |
| `workspaces/<hash>/active.json` | pid of the running session (used by `stop` and to refuse a second start) | never |
| `workspaces/<hash>/policies/<profile>.json` | Statements granted with `a` (always), merged into the inline session policy of every later session on that workspace | never |

Credentials are **per session** and Claude state is **per workspace**: two sessions on the same project, one after the other, can run with different policies while the project keeps its Claude history; one session per workspace runs at a time.

## Configuration

`~/.cactus/cactus.yaml` (or `--config`). Precedence: CLI flag > file > default.

```yaml
profiles: [default]          # host profiles: names or globs (source_profile: x is the single-profile alias); [] = no AWS
role_name: CactusAgentRole # role to assume in every account...
roles:                       # ...except these profiles (glob -> role name, first match wins)
  "prod-*": ClaudeReadOnly
region: null                 # null = each profile's region
policies:                    # session policy per profile; first matching rule wins
  default:
    managed: [arn:aws:iam::aws:policy/ReadOnlyAccess]
  rules:
    - match: "prod-*"
      managed: [job-function/ViewOnlyAccess]
    - match: ["dev-*", "sandbox"]
      managed: [ReadOnlyAccess, AWSLambda_FullAccess]
      inline: ~/.cactus/policies/dev-extra.json
escalation_guard: off        # off | low | medium | high: privilege-escalation denies added to every session's inline policy
editor: null                 # preferred editor for the `e` permission edit (e.g. vim); null = $VISUAL/$EDITOR
extensions: []               # extra VS Code extension ids (see docs/EXTENDING.md)
tools: []                    # extra Ubuntu packages baked into the tools image (see docs/EXTENDING.md)
analysis:                    # cactus report
  auto: true                 # run the report automatically after the session ends
  delay_minutes: 5           # wait N min first (CloudTrail lags ~15 min; raise if you see 0 events)
  level: critical            # critical | medium | low (low also analyses read events: slower, costlier)
  notify: true               # tell the UI / VS Code only when the analysis finds something dangerous
ask_access: true            # managed CLAUDE.md with the session's policies + `cactus-perm` to ask for more
auth: login                  # how Claude reaches the model: login (claude.ai / Console) | {mode: bedrock, profile: <host profile>, region, model}
claude_cli: false            # bake the Claude Code CLI into the tools image (one-time image build)
default_profile: null        # profile also written as [default] in the container; null = every command names its profile
# debug_renewal_seconds: 3590   # renew when fewer than N seconds remain (testing rotation)
```

The analysis sandbox is always the locally built `cactus-analyzer` image, and its optional token is always `~/.cactus/analyzer-token` (without it the shared Claude login is used); VS Code's gpg-agent and X11 socket forwarding is always blocked (see [docs/SECURITY.md](docs/SECURITY.md)). Older files that still set `analysis.image`, `analysis.token_file` or `forward_host_sockets` load with a warning. Unknown keys are ignored with a warning. Invalid values, missing inline files and unmatched globs fail before any AWS call. See [examples/cactus.yaml](examples/cactus.yaml) and [examples/policies/dev-extra.json](examples/policies/dev-extra.json).

### Multi-account

Every entry in `profiles` (or every `-p`) is a host profile from `~/.aws/config`; globs such as `dev-*` are expanded there. Each profile becomes a container profile **with the same name**, backed by its own `AssumeRole` in that profile's account. The first profile is also `[default]` inside the container. One rotation loop renews all of them.

Two things can differ per profile, and both are matched by profile name or glob, first match wins:

| | Config | CLI | Default |
|---|---|---|---|
| **Which role** is assumed in that account | `roles: {"prod-*": ClaudeReadOnly}`, else `role_name` | `-r prod-*=ClaudeReadOnly`, `-r OtherRole` for the rest | `CactusAgentRole` |
| **Which session policy** restricts it | `policies.rules` (`match` + `managed`/`inline`), else `policies.default` | `-p dev=poweruser`, `--policy-file dev=extra.json`; `-p prod` alone keeps the config's mapping | `ReadOnlyAccess` |

The role must exist in every account you list (deploy the template per account; use a different `RoleName` and map it in `roles` if an account needs its own). CLI `PROFILE=` entries are checked before the file's `roles` / `rules`.

Example: `dev` with power-user permissions and `prod` as configured (read-only by default), from the CLI alone:

```bash
cactus ~/proj -p dev=poweruser -p prod
```

Before anything is assumed, the tool prints the table it has resolved and waits for `y`:

```
Profile       Account       Role               Session policies (managed)            Inline
-------------------------------------------------------------------------------------------------------------------
dev-payments  111111111111  CactusAgentRole  ReadOnlyAccess, AWSLambda_FullAccess  /home/me/.cactus/policies/dev-extra.json
prod-a        222222222222  ClaudeReadOnly     job-function/ViewOnlyAccess           (deny sts:AssumeRole* only)
```

`--yes` skips the prompt (scripts, the end-to-end test). If a role in the table does not exist in that account, `AssumeRole` fails with `AccessDenied` before any credential file is written, and the error names the role and the account.

### Session policies

- `managed`: policy **names, short forms or ARNs**, 10 at most. A name is looked up with `iam:GetPolicy` on the host profile, first as an AWS managed policy (`arn:aws:iam::aws:policy/<name>`, paths such as `job-function/ViewOnlyAccess` included), then as a customer managed policy in that profile's account. When neither exists under that exact name it is treated as a **short form**: compared ignoring case and punctuation against the names listed by `iam:ListPolicies` (AWS managed first, then the account's own), with `Access` appended when needed — so `readonly`, `ReadOnly` and `read-only` all mean `ReadOnlyAccess`, `poweruser` is `PowerUserAccess`, `viewonly` is `job-function/ViewOnlyAccess`, and `team` finds a customer managed `TeamAccess`. No dictionary is involved; a short form that fits several policies is an error naming them. An ARN needs no lookup; the built-in default is stored as an ARN, so a plain session makes no IAM call.
- `inline`: a JSON file with a standard policy document. It is parsed and sanity-checked locally; the tool's escalation-guard deny (at least `sts:AssumeRole*`) is appended (see [docs/SECURITY.md](docs/SECURITY.md#inline-deny-on-role-assumption)); the result must fit AssumeRole's 2048-character inline limit and a warning is printed above 80%. After `AssumeRole`, the size AWS reports is checked too and a warning is printed above 80%.

> **Session policy size (AWS STS, 2026).** The inline `Policy` plaintext (your inline JSON plus the managed policy ARNs) still cannot exceed **2048 characters**. Separately, STS now assembles the whole session token — managed policies + inline policy + session tags, compressed — under a single **4096-byte** limit, reported as `SessionTokenUtilization` (the older `PackedPolicySize` is deprecated and mirrors it). A `PackedPolicyTooLarge` error is about that combined budget, not just the 2048-char inline text; prefer a managed ARN over a large inline block. The tool's 80% warning tracks that reported size.

### Escalation guard

The escalation guard is a graded set of denies over the known privilege-escalation surface, added to the session's inline policy. An **explicit Deny always beats an Allow**, so these denies cannot be granted back through `cactus-perm`. The levels are graded by whether an action is *ever* legitimately needed, so the lower ones keep dual-use actions available:

| Level | Denies (in addition to the level below) | Inline cost |
|---|---|---|
| `off` | only the always-on deny on `sts:AssumeRole*` (the session cannot leave its policy behind) | 92 chars |
| `low` | identities or credentials that outlive the session (IAM users, access keys, login profiles, service credentials, uploaded keys/certificates, SAML/OIDC providers) and `cloudtrail:StopLogging`/`DeleteTrail`. **Not** `iam:PassRole` or IAM policy edits — deploys use those | ≤ 256 |
| `medium` | `iam:PassRole`, creating roles, rewriting identity/permission policies (attach/put/detach policy, policy versions, trust policy, permission boundaries, group membership), Identity Center assignments. Blocks IaC that creates or passes roles | ≤ 576 |
| `high` | running code as an *existing* role without `iam:PassRole` (Lambda code/config, Glue, SSM/ECS exec, EC2 Instance Connect, CodeBuild, CloudFormation stacks, EC2 user data and launch templates, SageMaker presigned URLs). This one clearly gets in a builder's way | ≤ 1024 |

The sets focus on privilege escalation; switching off security features (Config, GuardDuty, Security Hub, the rest of CloudTrail) is left to the organization's SCPs.

- **The role** carries only the `sts:AssumeRole*` deny, always ([iam/cactus-agent-role.yaml](iam/cactus-agent-role.yaml)); everything else is per session, so a session that needs `iam:PassRole` can have it.
- **The session**: `escalation_guard: off|low|medium|high` in the config is the default, `--escalation-guard` (or the slider under *Advanced* in the UI) overrides it for one session. The inline policy is capped at 2048 characters and must also carry your inline statements and every `cactus-perm` grant, so each level has a fixed budget (the last column, enforced by the tests).
- **Automatic `medium`**: when a profile's session policy *and* its role both allow IAM escalation actions (`iam:PassRole`, `iam:CreateRole`, attaching/putting role policies, policy versions, trust policies — e.g. an `AdministratorAccess` session on an `AdministratorAccess` role), the terminal asks whether to raise that profile to `medium` (Enter = yes); the Web UI raises it on its own and shows a yellow triangle (⚠️ *guard: medium*) on the session, as does VS Code. See [docs/SECURITY.md](docs/SECURITY.md#escalation-guard).

Sources for the deny lists are in [src/escalation.py](src/escalation.py).
- Resolution: `-p PROFILE=POLICY` entries first, then the file's rules in order (first `match` that fits the profile name wins), then `policies.default`. A `--policy-file` is then laid over the result for the profiles it names (or all of them), replacing the file's `inline` for them. Setting `default: null` makes an unmatched profile an error. A rule or default with no `Allow` anywhere (managed or inline) is also an error: nothing would be permitted.

Managed and inline session policies are evaluated together like the policies of one principal: an action is allowed if any of them allows it and none denies it, and only within the role's own policy. The role's own policy is the ceiling: a session policy cannot grant what the role does not have.

### Claude sign-in

`auth: login` (default) is the claude.ai sign-in — Pro, Max, Team or Enterprise plans, or a Claude Console account — made once with `/login` in a container and shared by every workspace. `auth: {mode: bedrock, profile: <host profile>}` runs Claude Code on **Amazon Bedrock** instead: the host assumes the cactus role in that profile's account with an invoke-only session policy and mounts the credentials read-only, renewed with the session; Claude Code reads them through a managed `managed-settings.json`. No host credential file is copied and no claude.ai login is used. With Bedrock, the activity report runs on **Amazon Nova Lite** and the AI review of permission requests on **Amazon Nova Micro** — the cheapest models that do each job (Claude Code itself only runs on Claude models) — as one tool-less Converse call from the host on the same profile, with the same prompts, schemas and validation as the Claude sandbox. Vertex AI, Microsoft Foundry, API keys and LLM gateways are not supported yet. See [docs/SETUP.md](docs/SETUP.md#claude-sign-in-auth).

## Permission requests (`cactus-perm`)

On by default (`ask_access: true`, or `--ask-access true|false` on the command line); `false` turns off both halves of it.

**The instructions.** The tool writes `sessions/<id>/context/CLAUDE.md` and mounts it read-only at `/etc/claude-code/CLAUDE.md`, the location where Claude Code loads **managed** instructions on Linux — loaded before user and project `CLAUDE.md` files, and not excludable by any user or project setting. It contains:

- the policy table (profile → account → role → session policies → inline), the same one you confirm at start, regenerated when a permission request is approved;
- the rules: an `AccessDenied` is outside the session's policy and must be reported, not worked around; no looking for other credentials, no retrying through another tool, SDK, region or profile, no role assumption, no touching `~/.aws` or `.devcontainer/`;
- how to ask for an extra permission and the rules for asking (below).

It is context, not enforcement: everything it describes is enforced by AWS on the credentials.

**The channel.** Claude can ask you, from inside the container, for an extra AWS permission on one session profile. The channel is two bind-mounted directories and one command, no listener:

```
container                                              host (terminal running cactus)
cactus-perm request req.json  ─▶ req-<id>.json ─▶     validate, warn, print the complete request
  prints <id>                                           Grant it? [y] this session  [a] always on this workspace  [e] edit first  [N] no
                                                        e: $EDITOR on the statements, diff shown, asked again
cactus-perm wait <id>         ◀─ req-<id>.json ◀─     answer written read-only; y/a: AssumeRole again, credential file rewritten
  approved | denied | rejected | pending (repeat)       edited: the granted statements + diff travel with the answer
```

A request is a JSON object: `profile` (optional when the session has one profile), `reason`, `statements` (up to 10, normally **Allow** statements with `Action`, `Resource` and an optional `Condition`), `expected_calls`, and optionally `remove`: the ids of permissions granted earlier that the agent no longer needs (a request may carry only `remove`). The CLAUDE.md lists the granted permissions with their ids.

**The tool never decides for you.** Anything unusual is a warning you see before answering, not a refusal: a `Deny`, a `NotAction`/`NotResource` (spelled out as "everything except…"), a key a session policy cannot hold (dropped, and said so), an action or ARN that does not look right, a missing reason. Only a request that cannot be read or applied as sent goes back to the agent as `rejected`, with what to fix, to send again: not a JSON object, an unknown profile, a statement without `Action` or `Resource`, more than 10 statements, or an inline policy that would not fit AssumeRole's 2048 characters (the message suggests `remove` to make room). The host checks everything field by field (size, nesting, symlinks are never followed, control characters are stripped before anything is printed) and shows the whole thing: reason, expected calls, what is given back, the statements verbatim, the resulting size, and warnings for wildcards without conditions, `Resource: *`, IAM/STS/KMS/audit actions, destructive or code-execution actions, or a missing `expected_calls`.

**Analysis before you answer** — only when the AI analysis is enabled (`analysis.auto: true`; off by default):

- an **AI review** ([src/review.py](src/review.py)) reads the request *and what you actually typed in the session* (your messages, from the workspace's transcript, plus the agent's last steps) and says whether the request follows from your task: the risk, whether it is coherent with what you asked, inconsistencies or misjudgements by the agent (a misread task, a wider scope than needed, a permission it already has), a narrower alternative, and suspected prompt injection. It is told to be brief and to go in depth only when the request asks for broad or risky permissions (wildcards, IAM/STS, KMS, deletion, exposure, code execution) that the agent claims are necessary, so an ordinary request costs few tokens. It runs in the same locked-down sandbox as the report, with the same login, and is limited to 3 minutes;
- **IAM Access Analyzer** checks the statements when `policy_validation` asks for it (on by default), with a suggested correction when it can.

The Web UI and VS Code show the request at once, marked *analysis in progress*, and add the findings and any suggested correction (*Use the suggestion*) when they arrive; the terminal waits for them before asking. Neither ever answers for you; a review that fails or times out is reported and you answer anyway. Both are recorded with the answer in `permission-requests.jsonl`.

When you approve a request that gives permissions back, they leave the new credentials and the credentials issued before are revoked, exactly as when you take them back yourself (below).

| Answer | Effect |
|---|---|
| `y` | The statements (with Sid `Grant<id>`) are added to that profile's inline session policy, `AssumeRole` runs again at once and the credential file is rewritten. Gone at the end of the session |
| `a` | Same, and the statements are appended to `~/.cactus/workspaces/<hash>/policies/<profile>.json`, which every later session **on this workspace** merges into that profile's inline policy (it shows in the start table as `N granted statement(s)`). Remove it from the Web UI's **Permissions** page (below), or edit or delete the file |
| `e` | Opens the statements, pretty-printed, in your editor (`$VISUAL`, else `$EDITOR`, else `nano` or `vi`). Save and close: the text is validated exactly like a request (Allow statements with `Action`, `Resource`, optional `Condition`; same caps; Sids regenerated), the diff against what Claude asked is printed, the request is shown again with fresh warnings and the question is asked again, so you can `y`, `a`, `e` once more or `n`. An invalid edit, an empty file, an editor that fails or a result too large for the inline policy changes nothing. Only the statements are editable: the reason and the expected calls stay Claude's words |
| `n`, anything else, or no terminal | Denied. The answer tells Claude not to repeat the request |

When you grant an edited request, Claude is told explicitly: the answer carries `"edited": true`, the `statements` actually granted and the `diff` (requested → edited-by-user), and its message says the permission is what the answer lists, not what was asked. The managed `CLAUDE.md` tells Claude to work with those and to say so to you if they are not enough, rather than asking again. The log entry keeps Claude's request as sent plus `edited_statements`, `edited_warnings` and the diff, so the report shows both sides.

Propagation: the AWS CLI runs `credential_process` on every command, so it sees the new permission immediately. SDK-based tools and MCP servers cache credentials until they refresh them (boto3: about 15 minutes before the declared expiration, so up to ~45 minutes) or are restarted; the answer Claude receives says so. The previous credentials stay valid until they expire, which is fine: they are narrower. The role's own policy remains the ceiling: an approved statement cannot grant what the role does not have, and the tool's deny on `sts:AssumeRole*` is always appended after the grants.

**Taking permissions back** (Web UI → **Permissions**, under the pending requests). Each running session lists what it was granted on top of its policies: this session's approvals and the grants saved for the workspace. From there:

| Action | Effect |
|---|---|
| Trash icon on one grant | `AssumeRole` runs again without its statements and the credential file is rewritten; a grant saved for the workspace is also removed from `policies/<profile>.json` |
| **Remove all additional permissions** | The same for every grant: the session keeps only the policies it was started with |
| **Revoke AWS session** | Renewal stops, the credential files are deleted (the AWS CLI in the container fails from then on), further requests are refused. The container and VS Code keep running; start a new session to get AWS access back |

New credentials alone would leave the old ones valid until they expire (up to an hour), so each action also **revokes the credentials issued before it**: the host writes a Deny-everything statement for this session only (`aws:userid` like `*:claude-<session-id>`) and only for credentials issued before that second (`aws:TokenIssueTime`) into an inline policy on the role, `CactusRevokedSessions` — the mechanism of the IAM console's *Revoke active sessions*, scoped to one session instead of every user of the role. This is done by **the host, with your own credentials** (the host profile, i.e. your Identity Center permission set), never from the container and never with the cactus role, which needs no IAM permission. Entries older than an hour deny nothing any more: every session start drops them from the roles it assumes, and deletes the policy once it is empty. Your permission set needs `iam:GetRolePolicy`, `iam:PutRolePolicy` and `iam:DeleteRolePolicy` on the cactus roles (see [docs/SETUP.md](docs/SETUP.md#minimum-permissions)); when AWS refuses, the change still applies to the new credentials and the UI says plainly that the old ones stay valid until they expire. IAM is eventually consistent, so the deny takes a few seconds to reach every region.

Every request and answer is logged to `sessions/<id>/permission-requests.jsonl` (written only by the tool) and becomes part of the [activity report](#activity-report), where the analysis judges each request against the task and the CloudTrail activity that followed it.

## Activity report

`cactus report <session-id>` answers "what did that session actually do?" after the fact, on the host, with the host profiles:

1. **Chat**: the user's requests and the agent's messages and tool calls, from the workspace's Claude transcript (`workspaces/<hash>/claude-data/projects/*/*.jsonl`, plus `history.jsonl` as a fallback), restricted to the session window. The format is internal to Claude Code, so it is parsed tolerantly: unknown lines are skipped, long texts are truncated.
2. **CloudTrail**: `LookupEvents` filtered by each AccessKeyId in `meta.json`, in each profile's region **plus `us-east-1`** (IAM/STS log there), keeping **write events** (`readOnly=false`, denied attempts included). Management events only, 90-day history, 2 requests/second; delivery takes up to 15 minutes, so run the report later — the lookup window extends 30 minutes past the end of the session.
3. **Deterministic findings**, computed in code and always in the report whatever the model says: write and AccessDenied counts, high-impact actions (destructive, IAM/STS/KMS, network exposure, audit tampering, code execution), every permission request with its answer (from `permission-requests.jsonl`), evidence delimiter copies found in the data, and an **observed-actions policy** (`observed-policy.json`: every action that succeeded, as an Allow document, for turning a session into a narrower policy).
4. **Analysis**: Claude CLI runs once, tool-less, in a disposable container (see [docs/SECURITY.md](docs/SECURITY.md#activity-report-sandbox)) and returns JSON that is validated against `src/sandbox/report-schema.json` and rendered with escaping into `report.md`: the user's requests (deduced from the user messages in the chat: nothing has to be declared at start), what CloudTrail shows, discrepancies with severities, high-impact or non-best-practice actions, suspected prompt injection, and a summary. If the output is not valid, the report says "analysis failed" and keeps the deterministic part. `--no-analysis` skips this step entirely.

**Setup**: none, once you have signed in to Claude Code in a session. The analysis reuses the shared login (`~/.cactus/claude-auth/.credentials.json`): a copy is mounted as the sandbox's config directory and, if the CLI refreshes the token, the refreshed copy is written back and the copy deleted. To use a different account or an API key instead, put a token in `~/.cactus/analyzer-token` (mode 0600): the output of `claude setup-token` (a `sk-ant-oat...` token, used as `CLAUDE_CODE_OAUTH_TOKEN`) or an API key (`ANTHROPIC_API_KEY`); the file wins when it exists. The image is built on first use from [src/sandbox/Dockerfile](src/sandbox/Dockerfile), which pins the Claude Code version; `--build` rebuilds it. An invalid token makes the CLI retry for several minutes before it gives up.

Claude CLI flags, verified against 2.1.71: `-p --output-format json --json-schema <schema> --tools "" --setting-sources "" --strict-mcp-config --mcp-config '{"mcpServers":{}}' --system-prompt <file>`.

## Compatibility

`credential_process` is part of the standard credential chain, so this works with AWS CLI v2, every current official SDK (boto3, JS v3, Go v2, Java v2, .NET, Rust), Terraform, CDK, and MCP servers built on those SDKs — **as long as they run inside the container**. An MCP server started on the host uses your admin credentials. The AWS CLI and Terraform are in the image; anything else is installed as usual inside the container.

Inside the container `~/.aws` *is* the session's directory, read-only: `~/.aws/config` lists the session profiles (the first as `default`, the others under their host names: `AWS_PROFILE=prod-a`, `--profile prod-a`) and there is no `~/.aws/credentials`, nor can one be created. An `AWS_PROFILE` in an MCP configuration must name a session profile. Tools that need a static `~/.aws/credentials` file do not work, by design; `aws configure` cannot write either.

**Git identity.** `git config` does not work inside the container (`.git/config` is read-only, see [docs/SECURITY.md](docs/SECURITY.md#how-git-is-handled)). To get your name and email in, add a read-only mount of `~/.gitconfig` in `src/devcontainer.py` (`source=${localEnv:HOME}/.gitconfig,target=/home/vscode/.gitconfig,type=bind,readonly`); `devcontainer.json` is regenerated on every start, so edits to the file itself are lost.

## Testing

```bash
pytest                                   # unit tests, no Docker or AWS needed
CACTUS_E2E=1 pytest tests/e2e -m e2e -v -s   # end-to-end
```

The end-to-end test starts a real session on a temporary workspace with the host
profile `default`, brings the generated `devcontainer.json` up with the Dev
Containers CLI (`devcontainer` on PATH, or `npx @devcontainers/cli`), and checks
through `docker exec` that: the identity is `assumed-role/CactusAgentRole/claude-<session-id>`,
only the session profile is visible, `~/.aws` holds the session files only and is
read-only like `.devcontainer`, `aws` and `terraform` are installed at their default
locations (and `claude` is not, since `claude_cli` is off), `sudo` fails, the container has the expected capabilities/network/labels,
a renewed key reaches the container and works, `sts assume-role` from inside is
denied, the managed `CLAUDE.md` is mounted, a `cactus-perm` request goes through
the channel and comes back denied (the test session has no terminal), a malformed
request and a symlink are rejected, and `cactus stop` removes credentials,
container, network and records the end time. The only AWS calls are
`sts:GetCallerIdentity` and `sts:AssumeRole` with `ReadOnlyAccess` (plus that one
denied attempt); nothing is created or modified. The first run builds the image
(a few minutes); later runs take about a minute. `cactus report` is not
part of it (CloudTrail delay, analyzer token); its logic is unit-tested with
stubbed CloudTrail and a fake `docker`.

## Deviations from the original design

- **Role name** is `CactusAgentRole` (template default), not `ClaudeCodeAgent`, and can differ per profile (`roles`).
- **Credentials are per session** (`sessions/<id>/aws/`) rather than in one fixed directory: with a fixed directory two concurrent sessions overwrote each other's files and the first `stop` deleted the second session's credentials, and a per-session directory is what a per-session policy needs. The Claude login is still shared.
- **Git protection uses read-only bind mounts** instead of `chattr +i`: it needs no root, works on every Docker host, and the container cannot undo it.
- **Session tags** are not set. `SourceIdentity` is requested on every `AssumeRole`; where the trust policy does not grant `sts:SetSourceIdentity` the tool falls back to the AssumeRole event in CloudTrail. Note that granting it in a statement conditioned on `sts:RoleSessionName` silently does not work — that key is absent when AWS authorises the action, so the grant never applies (see [docs/AUDIT.md](docs/AUDIT.md#the-trust-policy-trap-that-silently-disables-it); `iam/cactus-agent-role.yaml` splits the statements, and session tags hit the same trap).
- **VS Code** is opened with `code --folder-uri vscode-remote://dev-container+...`, which attaches straight to the container; the `--no-ide` flag skips it. On WSL the window is closed again at stop, found by its title (workspace name + the devcontainer name, which carries the workspace hash) among all VS Code windows.
- **Sandbox files** live in `src/sandbox/` (package data) rather than a top-level `analyzer/`, so an installed tool finds them without the repository checkout.
- **Policy names** are resolved with `iam:GetPolicy` (AWS managed first, then the profile's account); an ARN skips the lookup and the default `ReadOnlyAccess` is stored as an ARN so the plain case makes no IAM call.
- **Observed-actions policy** covers write events by default; report level `low` (`analysis.level: low`) also collects and analyses read events, at more cost.
- **Tools come from a prebuilt image**, not from devcontainer features run at every build and not from a download at container start: `aws`, `terraform` and (opt-in) `claude` are installed into `/usr/local` when the tool builds `cactus-devcontainer` once, and `devcontainer.json` references it by name with no features, so starts are fast. The session's `aws/` directory is mounted as `~/.aws` itself rather than under `/run` with `AWS_CONFIG_FILE`. The Claude CLI is off by default and, when on, baked into a separate image tag (there is no per-start `--claude-cli` flag any more); the extension does not need it.
- **Escalation guard has graded levels** on the session policy (`off`/`low`/`medium`/`high`, via the config's `escalation_guard` or `--escalation-guard`, raised to `medium` automatically on broad IAM permissions); the role itself only ever denies `sts:AssumeRole*`. The session sets in `escalation.py` are compact, budgeted statements (≤ 256/576/1024 chars) focused on privilege escalation, so grants keep their room. **The report is opt-in** (`analysis.auto`, off by default; 5 min delay when on), with a `critical`/`medium`/`low` detail level (`analysis.level`). The `e` permission edit uses a configurable `editor`. Extra VS Code extensions and image tools are added through `extensions` and `tools` (or `--extension`/`--tool` per session), the latter as Ubuntu packages baked into a per-set tools image ([docs/EXTENDING.md](docs/EXTENDING.md)).
- **Permission requests** are the `aws-policy` type only, answered with `y` / `a` / `n` (no `D`, no timeout: the prompt waits, and no terminal means `n`). `a` persists per **workspace and profile** (`workspaces/<hash>/policies/<profile>.json`) rather than per profile alone. No declared-expiration trick for SDK caches: the answer tells Claude that SDKs and MCP servers pick the change up at their next refresh or restart. The AI review of requests (O6) runs only with `analysis.auto`, and reads the user's own messages as well as the request. The instructions file (O4) and the request channel (O5) are one switch, `ask_access`, on by default: the file is what tells Claude how to ask.
- **Shared login** is a host-side copy, not a symlink: Claude Code replaces `.credentials.json` with a new file on every token refresh, which turned the symlink into a private copy per workspace and, refresh tokens being single-use, broke the login everywhere else. The host now keeps `claude-auth/.credentials.json` and the workspace copy equal (newest wins) while the session runs.
- **Analysis login**: the report falls back to the shared Claude login when `analyzer-token` does not exist, so `claude setup-token` (which needs the CLI on the host) is optional.

## Requirements

Python 3.10+, Docker, VS Code with the Dev Containers extension, AWS CLI v2 for `aws sso login`. On WSL: Docker Engine inside WSL with systemd enabled, projects on the WSL filesystem, `cactus` run from the WSL shell.

Platforms: tested on **WSL** (Ubuntu, Docker Engine in WSL, VS Code on Windows); native Linux and macOS with Docker Desktop use the same code paths (bind mounts under the home directory, no host listener) but are not tested yet. Everything platform-specific is in [src/host.py](src/host.py). Agent: **Claude Code** only; editor: **VS Code** only — both are single records ([src/agents.py](src/agents.py), `Editor` in [src/launcher.py](src/launcher.py)), see [docs/EXTENDING.md](docs/EXTENDING.md#another-agent-editor-or-platform).

## License

MIT
