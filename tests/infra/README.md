# Platform tests on AWS Spot

Throwaway machines that run every Cactus test on every platform: native Ubuntu, Windows with Cactus in WSL (Docker Engine in WSL, the editors on Windows) and, on request, macOS. On each one:

- the unit tests;
- the end-to-end scenarios, real Docker included (the AWS scenarios too, with `--aws`: [below](#the-aws-scenarios));
- the Web UI in a real browser (Playwright);
- the VS Code extension in a real extension host: VS Code, then Cursor and Kiro (`ext-editors`);
- the desktop checks: every agent in every editor (VS Code, Cursor, Kiro) attaches over SSH, and closes at stop, with the machine's SSH agent holding a key that must not reach the container; VS Code and Cursor once more with their Dev Containers, where whether it does is reported; also no agent in Cursor and Kiro (the session's hooks for their own AI are in the container), and both agents together in VS Code.

**Not needed for a contribution.** A change needs its tests on your own platform ([Tests for a change](../../docs/contributing.md#tests-for-a-change)) and the checks GitHub's Linux runner makes on every pull request ([GitHub's runner](#githubs-runner)). These machines are worth their cost only for a change to what differs from one platform or device to another: the container engine, how an editor attaches and closes, the host's paths, processes and desktop. The traps found so far, and why things are as they are: [tests/README.md](../README.md).

**These tests are never run unless the user asks for them.** They create billable resources in an AWS account. Before creating anything, whoever runs them (a person or a coding agent) must:

1. have the user name the **AWS profile** (and so the account) for the machines: there is no default;
2. agree with the user on **which platforms**, the **region** and the **network**, and whether the run includes the [AWS scenarios](#the-aws-scenarios) and the model scenarios;
3. give the user the **expected cost** of that run ([below](#expected-cost)) and get their confirmation;
4. destroy everything at the end ([`full-run.sh`](#one-command) does it unless told `--keep`).

**Topics**

- [What is created](#what-is-created)
- [Expected cost](#expected-cost)
- [One command](#one-command)
- [The AWS scenarios](#the-aws-scenarios)
- [Signed-in agents and editors](#signed-in-agents-and-editors)
- [macOS on Scaleway](#macos-on-scaleway)
- [Step by step](#step-by-step)
- [Cleanup](#cleanup)
- [GitHub's runner](#githubs-runner)

## What is created

`terraform/` (local state, never committed):

- the network ([below](#network));
- an S3 bucket for the code, the results and the logs, emptied after 7 days;
- one instance per platform turned on with `enable_ubuntu`, `enable_wsl`, `enable_mac`, all off by default;
- the instances' role, `cactus-platform-tests-instance` (SSM, and the [AWS scenarios](#the-aws-scenarios) with `aws_scenarios`);
- the run's **deadline** (`terminate_at`, set by `full-run.sh --max-hours`): an EventBridge Scheduler schedule, and its role allowed to terminate only this run's instances, that terminates them at that time whatever happens to the run, to the computer that started it or to your AWS sign-in. What is left after it costs nothing by the hour; `destroy` removes it.

Ubuntu and WSL run on **Spot** (`use_spot`, on by default). AWS may take a Spot instance back at any time: it is then terminated, `full-run.sh` reports it, and the run starts over.

> **Cost warning: macOS.** `enable_mac=true` allocates an EC2 Mac dedicated host, which AWS bills for **at least 24 hours** from its allocation, even if you destroy it after ten minutes (about 17 $ in eu-west-1 in September 2026). It stays off unless the user agrees to that cost. A [Scaleway Mac mini](#macos-on-scaleway) costs about a quarter of that for the same 24 hours. To reuse an EC2 Mac host that is already allocated, pass `-var mac_host_id=h-...`.

- **No inbound rule anywhere**, no SSH, no RDP. The machines are driven with SSM Run Command and go out on ports 80 and 443 only.
- **The instances' role** gives SSM its access (`AmazonSSMManagedInstanceCore`), so the account needs no other SSM setup. Containers on the machines cannot read its credentials: the instance metadata requires IMDSv2 with one hop.
- The profile needs to create VPC (unless you bring the subnet), EC2 (including Spot and, for macOS, a dedicated host), S3 and IAM resources (a role, its policies and an instance profile), and to send SSM commands.

### Network

Two Terraform variables choose it. Pass them to `full-run.sh` with `--var`.

| Variables | Network | Extra cost |
|---|---|---|
| (default) | A new VPC with one public subnet. Each instance has a public IPv4 address, which serves only its own outbound connections since nothing is let in | about 0.005 $/h per address |
| `enable_nat=true` | A new VPC with the instances in a private subnet, with no public address, going out through a NAT gateway | about 0.05 $/h, plus the traffic through it |
| `existing_subnet_id=subnet-...` | A subnet of yours: Terraform adds only the security group and the instances. `existing_subnet_public_ip=true\|false` gives them a public address or not (default: the subnet's setting) | yours |

In an existing subnet, the way out is yours. The machines must reach:

- SSM (`ssm`, `ssmmessages`, `ec2messages`) and S3, directly or through endpoints;
- the downloads of the setup scripts: package mirrors, Docker, Node, VS Code, Cursor, Kiro, GitHub, Microsoft;
- the registries the container builds use.

| Platform | Instance | Notes |
|---|---|---|
| Ubuntu 24.04 | m8i.large (`ubuntu_instance_type`), Spot | Xvfb and openbox as the desktop |
| Windows Server 2025, WSL | m8i.xlarge (`windows_instance_type`), Spot | Ubuntu 24.04 in WSL 2 with Docker Engine; VS Code, Cursor and Kiro on Windows. Nested virtualization on, which only 8th-generation Intel types offer (c8i, m8i, r8i) |
| macOS 26 | mac2.metal on a dedicated host (`mac_instance_type`) | off by default; billed **24 hours at least** |

## Expected cost

Prices change: before every run, look up the Spot prices and give the user the total for the planned duration.

```bash
export CACTUS_TEST_PROFILE=<the profile the user named>
tests/infra/scripts/full-run.sh --platforms ubuntu,wsl --estimate
```

`--estimate` prints the current Spot prices of the types used, and nothing is created. For the on-demand prices, or another region:

```bash
aws pricing get-products --region us-east-1 --service-code AmazonEC2 --filters \
  Type=TERM_MATCH,Field=instanceType,Value=m8i.xlarge Type=TERM_MATCH,Field=regionCode,Value=eu-west-1 \
  Type=TERM_MATCH,Field=operatingSystem,Value=Windows Type=TERM_MATCH,Field=tenancy,Value=Shared \
  Type=TERM_MATCH,Field=preInstalledSw,Value=NA Type=TERM_MATCH,Field=capacitystatus,Value=Used \
  --query 'PriceList[0]' --output text | python3 -c "import json,sys; t=json.load(sys.stdin)['terms']['OnDemand']; print([d['pricePerUnit'] for x in t.values() for d in x['priceDimensions'].values()])"
```

For reference only (eu-west-1, on-demand, September 2026): Ubuntu m8i.large 0.118 $/h; Windows m8i.large 0.210 $/h, so about twice that for m8i.xlarge. A full run lasts about 1-1.5 hours on Ubuntu and 2-3 hours on the WSL machine. At on-demand prices the two platforms cost at most about 2 $, and less on Spot. On top of that:

- each public IPv4 address, about 0.005 $/h;
- the EBS volumes while they exist, a few cents;
- the AWS scenarios' calls, all free except the model calls with `--model` (a few hundred tokens).

## One command

`scripts/full-run.sh` does a whole run: it creates the machines, sets each one up, runs every suite and the desktop checks on all of them in parallel, fetches the results, and destroys everything.

```bash
export CACTUS_TEST_PROFILE=<the profile the user named>
tests/infra/scripts/full-run.sh                              # ubuntu, wsl: the platforms, no AWS scenarios
tests/infra/scripts/full-run.sh --aws                        # with the AWS scenarios
tests/infra/scripts/full-run.sh --var enable_nat=true        # instances behind a NAT gateway
tests/infra/scripts/full-run.sh --var existing_subnet_id=subnet-0abc   # in your own network
tests/infra/scripts/full-run.sh --platforms ubuntu --suites "unit ui" --no-desktop   # a quick one
```

| Option | Effect |
|---|---|
| `--platforms` | Any of `ubuntu`, `wsl`, `scaleway`, `mac`. Default `ubuntu,wsl`. `scaleway` alone creates nothing on AWS and needs no profile |
| `--logins` | On the Scaleway Mac, the agents' and Kiro's logins: [below](#signed-in-agents-and-editors) |
| `--suites` | Any of `unit e2e ui ext ext-editors` (default: all). `ext-editors`: the extension's tests again in Cursor and in Kiro |
| `--no-desktop` | Leaves out the desktop checks |
| `--aws` | The [AWS scenarios](#the-aws-scenarios), on every AWS machine (not on Scaleway) |
| `--slow` | With `--aws`: also the scenarios that wait for CloudTrail delivery (`cactus scan`, up to 20 minutes; `CACTUS_E2E_SLOW=1`). With `--model` too, the scan's analysis runs on Bedrock |
| `--model` | Also the scenarios that send a few tokens to a model (`CACTUS_E2E_MODEL=1`) |
| `--var name=value` | Passed to Terraform: the [network](#network), instance types, `region`, `az` |
| `--max-hours` | The instances are terminated this many hours after the start (default 4), even if the run, the computer or the AWS sign-in dies first: the most a run can cost. A full run with WSL needs 3 |
| `--keep` | Leaves the machines up at the end, until the deadline (for a look with SSM; then [Cleanup](#cleanup)) |
| `--estimate` | Prints the prices and stops |

**Results** go to `tests/infra/out/<run>/` (never committed):

- `SUMMARY.md`: pass or fail per platform; the totals per suite (tests, failures, errors, skipped); the coverage; the id of every failed test;
- one `<platform>.log`: each step, with its output;
- one folder per platform: the JUnit XML of each suite, `coverage.txt` and `coverage.xml` (the host code, measured in the tests and in the `cactus` and `cactus-ui` processes they start), the suite logs, the Web UI screenshots taken on failures, the extension's results.

The exit status is 0 only if everything passed.

What runs where:

| Script | What for |
|---|---|
| `test-suite.sh` | The four suites on Linux, WSL and macOS, as the machine's user; uploads `results.tgz` (`wsl-cactus.ps1` starts it in WSL, after the extension's tests from Windows) |
| `ubuntu-agents.sh`, `wsl-agents.ps1`, `mac-agents.sh` | The desktop checks, one `PASS` or `FAIL` line per agent and editor |
| `logins.sh`, `ubuntu-logins.sh`, `wsl-logins.ps1`, `agents-prompt.sh` | The [logins](#signed-in-agents-and-editors): packed and uploaded, installed on each machine, and one prompt per agent in the desktop checks |
| `ubuntu-setup.sh`, `windows-setup.ps1` + `windows-setup-2.ps1` + `wsl-setup.ps1` + `windows-editors.ps1`, `mac-setup.sh` + `mac-install.sh` | Each machine's setup. On Ubuntu and in WSL, what a user installs comes from the repository's `install.sh` (`--yes`), and its `--check` must then find nothing missing: the setup tests the install script. Cursor and Kiro are installed there, before the suites: the end-to-end suite checks Kiro's way in when Kiro is installed |
| `run.sh`, `linux-job.sh`, `win-job.sh`, `mac-job.sh`, `scaleway-mac.sh job` | Run a script on a machine ([Step by step](#step-by-step)) |
| `push.sh`, `put-url.sh`, `get.sh` | The working tree up, results down |

## The AWS scenarios

The end-to-end scenarios marked `aws` start real sessions: they scope the host profile's credentials down with `sts:GetScopedCredentials`, rotate them and answer permission requests through the Web UI's API. The platform tests do not need them: unit, e2e without AWS, Web UI, extension and desktop checks cover the platforms. Without `--aws` they are left out.

With `--aws`, Terraform (`aws_scenarios=true`) makes the instances' role the scenarios' host profile, as a user's permission set is for a real session. Nothing is deployed for cactus itself, and **no user's credentials reach the machines.**

- **The instances' role** is the sessions' ceiling: it gets PowerUserAccess (`scenarios_ceiling`; the scenarios' EC2 calls are dry runs) and, beyond SSM, the calls cactus makes from the host:
  - `sts:GetScopedCredentials`;
  - reading named policies (`iam:GetPolicy`, `GetPolicyVersion`, `ListPolicies`);
  - IAM Access Analyzer;
  - CloudTrail `LookupEvents` (`cactus scan`);
  - the Price List;
  - Bedrock (the analyses, with `--model`);
  - `iam:CreateAccessKey` and `iam:ListAccessKeys` on users named `cactus-e2e-nonexistent-*`, which never exist: so that the escalation guard's explicit deny, not the ceiling, is what refuses the first in the container.
- **On the machines**, the profile `cactus-e2e` names no credentials, so botocore and the AWS CLI take the instance role's from the instance metadata. WSL is one hop too far for the metadata: Windows reads it and hands the credentials over as `credential_process`.
- **Containers** on the machines cannot read those credentials (IMDSv2 with one hop): they get only the scoped ones cactus writes.

The policies are destroyed with the rest. The scenarios run in the machines' account, the one `CACTUS_TEST_PROFILE` names.

The probes the scenarios run in the container change nothing. EC2 calls use `--dry-run`. IAM calls name a user that does not exist, and a missing user means the call was allowed.

## Signed-in agents and editors

Without logins, the agents and editors run signed out: the suites use a scripted model, and the desktop checks see the extensions attach. With `CACTUS_TEST_LOGINS`, the machines get real logins, and the run also checks that:

- each agent's login, and Kiro's, reaches the session's container, on every platform;
- with both agents in VS Code, Claude Code (Haiku) and Codex each answer one prompt from their extension's own CLI. That is a few tokens on the accounts of those logins;
- the analyses of the model scenarios (`--model`) run on the shared Claude and Codex logins.

The folder is yours, in your home. `logins.sh` refuses one inside a git repository. It holds any of:

| File | What it is | Installed as |
|---|---|---|
| `claude-credentials.json` | Claude Code's `.credentials.json` | `~/.claude/.credentials.json` |
| `codex/auth.json` | Codex's `auth.json` | `~/.codex/auth.json` |
| `kiro/token.json`, `kiro/client.json` | An AWS SSO-OIDC token (Builder ID or IAM Identity Center) and its client registration | Kiro's `~/.aws/sso/cache/kiro-auth-token.json` and `<clientIdHash>.json` |
| `cursor-home/.config/cursor/auth.json` | The Cursor CLI's login | `~/.config/cursor/auth.json`. Cursor's editor stays signed out: signed in, it opens on a first-run onboarding that nobody can skip on a test machine |

```bash
export CACTUS_TEST_LOGINS=~/.config/cactus-tests/secrets
tests/infra/scripts/full-run.sh --aws --model
```

How they travel:

- packed on your machine and uploaded to the run's bucket. Each install job downloads them with a presigned URL valid 15 minutes. The object is deleted at the end of the run, even with `--keep`;
- never in a command's text, so SSM's command history does not keep them;
- on each machine, readable by the test user only, with `auth.host_login: share` in Cactus's configuration there: with the default, `separate`, Cactus never reads a computer's own logins.

On the WSL machine, Claude Code's and Kiro's logins go into the **Windows** home only, and Codex's into the WSL home. Cactus in WSL must find the first two on the Windows side, as it does for a user whose agents run on Windows.

Some refresh tokens are single-use. A machine that refreshes one, for example Kiro's, whose access token lasts an hour, can leave your own copy dead: sign in again before the next run.

**The Scaleway Mac** gets the logins over SSH with `--logins` (or `CACTUS_TEST_LOGINS` set), and runs the same checks:

- they come from this computer's own logins (`~/.claude`, `~/.codex`, `~/.aws/sso/cache`, `~/.config/cursor`; in WSL, also under the Windows home) and from `CACTUS_TEST_LOGINS` when it is set. Of each login, the copy whose access token expires last wins;
- **access tokens only** (`logins.sh pack --access-only`): Claude Code's and the Cursor CLI's copies lose their refresh tokens, and Codex's gets a placeholder instead (Codex and cactus take a Codex login only with all its fields), so nothing on the Mac can spend one and sign you out here. Kiro's IAM Identity Center refresh token is not single-use and stays;
- Claude Code's access token lasts hours, so the Mac gets the logins again before the desktop checks, and loses them at the end of the run (`scaleway-mac.sh logins-delete`).

An EC2 Mac does not get the logins yet.

## macOS on Scaleway

Apple's licence makes every cloud Mac a 24-hour rental at least. A Scaleway Mac mini M2 (16 GB) costs 0.17 €/h, about 4 € for those 24 hours, against about 17 $ for an EC2 Mac host (Scaleway's prices, October 2026: check [scaleway.com/en/pricing/apple-silicon](https://www.scaleway.com/en/pricing/apple-silicon/)). The M1 is cheaper, but its 8 GB leave colima 4 GB (it gets half the Mac's memory) and little for the editors. Availability is limited: Mac minis are often out of stock, every type at once at times, for hours. The API's server types say so (`no_stock`), and an order then fails.

`scripts/scaleway-mac.sh` orders the Mac through Scaleway's API and **flags it for deletion as soon as its 24 hours end**: a forgotten Mac costs one day, not a month. Within those 24 hours, `full-run.sh --platforms scaleway` reuses it. The code goes up and the results come down over SSH: alone, the Mac needs nothing on AWS.

What it orders and what it may spend:

- **the size**: the first of `CACTUS_SCW_TYPES` in stock, by default the 16 GB types from the cheapest, `M2-M M2-L M4-S M4-SP`. With no type in stock, `create` waits, checking every `CACTUS_SCW_POLL` seconds (300) for up to `CACTUS_SCW_WAIT_HOURS` (24). `scaleway-mac.sh wait-stock` does the waiting alone;
- **the cap**: each Mac ordered is recorded in `out/scaleway-spend.tsv` with its 24 hours' price, VAT included (`price_24h` in the script, from Scaleway's public catalog). An order that would take the total over `CACTUS_SCW_MAX_EUR` (15) is refused, and so is a type with no known price;
- **one Mac at a time**: a Mac already in the project is reused, never doubled.

### One-time setup

In the [Scaleway console](https://console.scaleway.com):

1. **Account and billing.** Create the account, add a payment method (Scaleway does not accept prepaid or reloadable cards), and agree to the Bare Metal and macOS licence conditions. This is a new supplier: check with procurement first.
2. **Project.** Create a project `cactus-tests`. Note its ID (*Project settings*): `scaleway-mac.sh keys` asks for it.
3. **IAM application**, a robot identity that is not you. Under *IAM > Applications*, create `cactus-tests-runner`.
4. **Policy.** Under *IAM > Policies*, create `cactus-tests-apple-silicon` for that application with one rule: scope *Access to resources* in the project `cactus-tests`, and the permission set **`AppleSiliconFullAccess`** only. The key can then order, read and delete Mac minis in that project, and nothing else. Check that the policy's **principal** is the application: a policy without one gives the key nothing, and ordering fails with `403 permissions_denied`.
5. **API key.** Under the application's *API keys*, generate a key with an **expiry**, for example 90 days. Scaleway shows the secret key once: keep the page open for the next step.
6. **Save the keys** on the machine you run the tests from (Linux, macOS or WSL: the same everywhere):

   ```bash
   tests/infra/scripts/scaleway-mac.sh keys
   ```

   It asks for the access key (optional: the API takes the secret key alone), the secret key (not shown while you type), the project ID and the zone. The zone is `fr-par-1` for M2 and M4, `fr-par-3` for M1. It also creates an SSH key for these tests if there is none.

Nothing to add in the console for SSH: a new Mac mini accepts only its user's password, so `setup` logs in once with the password Scaleway's API gives (through `SSH_ASKPASS`, never on a command line) and installs the public key, which every later connection uses.

### Where the keys are

Both keys stay **on the machine that runs `scaleway-mac.sh`**, kept the way Scaleway's own tools keep them:

- **The API key** is in `~/.config/scw/cactus-tests.yaml`, a Scaleway CLI config file of its own (your main Scaleway config, if you have one, is not touched). The file is readable by you only (0600).
  - `SCW_CONFIG_PATH` moves the file.
  - Scaleway's standard variables (`SCW_SECRET_KEY`, `SCW_DEFAULT_PROJECT_ID`, `SCW_DEFAULT_ZONE`) take its place, for example from a password manager or a CI secret.
- **The SSH key** is in `~/.ssh/cactus-scaleway`, 0600 like any SSH key. `CACTUS_SCW_SSH_KEY` moves it.

They never reach a test machine:

- the Mac mini receives jobs over SSH;
- the EC2 machines know nothing of Scaleway;
- the Mac's own `sudo` password is read from Scaleway's API at setup and passed over SSH's standard input.

The secret never appears on a command line, so other users of the machine cannot see it in the process list.

**Never in a git repository.** `scaleway-mac.sh` refuses a key path inside one (`SCW_CONFIG_PATH` or `CACTUS_SCW_SSH_KEY` pointing into a checkout), so a `git add -A` can never take a key. Two more nets back that up:

- `.gitignore` names the key files;
- the unit test `tests/test_no_secrets.py` fails if a real-looking Scaleway key, AWS key or private key appears in any file git tracks or would add.

What limits the damage if the key leaks is the key itself:

- **Scope**: only `AppleSiliconFullAccess`, only in the project `cactus-tests`. A leaked key can order and delete Mac minis there, and do nothing else.
- **Expiry**: it stops working on its own.
- **Rotation**: before the key expires, generate a new one in the console, run `scaleway-mac.sh keys` again, then delete the old key in the console.
- **Revocation**: delete the API key in the console. It stops working at once.

### Running

```bash
tests/infra/scripts/full-run.sh --platforms scaleway --logins --model   # alone: nothing on AWS, no profile
export CACTUS_TEST_PROFILE=<the profile of the test machines>
tests/infra/scripts/full-run.sh --platforms ubuntu,wsl,scaleway
```

On Scaleway there is no instance role, so no AWS scenarios (`--aws`). With `--logins`, `--model` adds the analyses on the Claude and Codex logins.

By hand, `scaleway-mac.sh` takes these commands:

| Command | What it does |
|---|---|
| `keys` | Saves the API key and creates the SSH key (once, and again at each key rotation) |
| `wait-stock` | Waits until one of `CACTUS_SCW_TYPES` is in stock and prints it |
| `create [type]` | Orders the Mac (by default the first type in stock, waiting for one), within the cap, and waits until it is ready |
| `setup` | Passwordless sudo, autologin into the desktop (the editors need a session), no sleep, reboot, then `mac-install.sh` |
| `logins`, `logins-delete` | Installs the [logins](#signed-in-agents-and-editors) on the Mac, access tokens only; removes them |
| `job mac-cactus.sh` | Copies the working tree to the Mac and runs a job, here the suites; `~/results.tgz` comes down to `$RESULTS_DIR/$RESULTS_NAME.tgz` |
| `job mac-agents.sh` | Runs a job, here the desktop checks |
| `schedule` | Flags the Mac for deletion at the end of its 24 hours, if `create` could not (`create` and `setup` do it) |
| `info` | Shows the address, the user and when the Mac can be deleted (`deletable_at`) |
| `delete` | Deletes the Mac after its 24 hours. Otherwise Scaleway deletes it itself at `deletable_at` |

`full-run.sh` does not delete the Mac: it stays for reruns until Scaleway deletes it (`out/scaleway-mac.id` and `out/scaleway-mac.setup` record it and its setup; a rerun skips both). `create` flags it for deletion once it is ready (Scaleway refuses the flag while the Mac is starting); `info` shows `deletion_scheduled`. Scaleway's macOS images have no Homebrew: `mac-install.sh` installs it.

## Step by step

The same as `full-run.sh`, one step at a time, for example after a failure with `--keep`. The scripts read the profile from `CACTUS_TEST_PROFILE`, and the region and bucket from the Terraform outputs.

```bash
export CACTUS_TEST_PROFILE=<the profile the user named>
cd tests/infra/terraform
terraform init
terraform plan -var profile=$CACTUS_TEST_PROFILE -var enable_ubuntu=true \
  -var terminate_at=$(date -u -d '+4 hours' +%Y-%m-%dT%H:%M:%S) -out plan.tfplan   # add enable_wsl / enable_mac
terraform apply plan.tfplan
```

Every later `plan` or `apply` must pass **all** the `enable_*` flags in use, or Terraform destroys the machines left out, and the same `terminate_at`, or it moves the deadline (an empty one removes it). Wait until an instance is *Online* in SSM (`aws ssm describe-instance-information`): a few minutes, 15-30 for an EC2 Mac.

| Script | What for |
|---|---|
| `run.sh <id> <linux\|windows> <script> [timeout]` | Runs a script as root or SYSTEM with SSM and prints its output (capped at 24000 characters) |
| `linux-job.sh <id> <job.sh>` | The same, starting with `$CODE_URL` (the working tree) and `$RESULTS_URL` (where the job uploads `<RESULTS_NAME>.tgz`), and the `CACTUS_E2E_*` settings set in your shell |
| `mac-job.sh <id> <job.sh>` | A job as `ec2-user` in its macOS desktop session, with the same variables and Homebrew on `PATH` |
| `win-job.sh <id> <job.ps1> [shots...]` | A job as the Windows user `tester` in its desktop session, with the same variables, screenshots and clicks (`win-helpers.ps1`) |
| `get.sh <name> [dest]` | Downloads a result or screenshot |

Presigned URLs carry the profile's temporary credentials for as long as they last (4 hours at most). Never print them in logs, and remember that SSM keeps the commands it ran.

- **Ubuntu**:
  1. `linux-job.sh <id> ubuntu-setup.sh` (a job: it needs the working tree, for `install.sh`);
  2. `RESULTS_NAME=ubuntu linux-job.sh <id> ubuntu-cactus.sh` (the suites);
  3. `linux-job.sh <id> ubuntu-agents.sh` (the desktop checks).
- **Windows, WSL**:
  1. `run.sh <id> windows windows-setup.ps1`;
  2. reboot: `shutdown.exe /r /t 5 /f` through `run.sh`;
  3. `run.sh <id> windows windows-setup-2.ps1`, which checks that `tester` is logged on;
  4. `win-job.sh <id> wsl-setup.ps1`, which imports Ubuntu's WSL image (checked against its SHA256SUMS) as `tester`'s distribution, with systemd and the tests' tools, then runs `install.sh` there as `tester` (Docker Engine, the AWS CLI, VS Code's Dev Containers extension) and its `--check`;
  5. `win-job.sh <id> windows-editors.ps1` (Cursor and Kiro on Windows);
  6. `RESULTS_NAME=wsl win-job.sh <id> wsl-cactus.ps1`;
  7. `win-job.sh <id> wsl-agents.ps1`.

  The first VS Code start shows its welcome and trust dialogs. Take a screenshot (`Shot $SHOT_<name>`) and click them away (`[Mouse]::Click(x, y)`).
- **macOS on EC2**:
  1. Wait until no SSM command is in progress on the instance (`aws ssm list-commands --instance-id <id> --query "Commands[?Status=='InProgress'].DocumentName"`). An account's SSM Quick Setup may run `AWS-UpdateSSMAgent` as soon as the instance registers. A reboot in the middle of it leaves the Mac without its agent: unreachable, and not recovered by a root volume replacement.
  2. `run.sh <id> linux mac-setup.sh`: a random password for `ec2-user`, kept on the instance, autologin, reboot.
  3. `mac-job.sh <id> mac-install.sh`.
  4. `RESULTS_NAME=mac mac-job.sh <id> mac-cactus.sh`.
  5. `mac-job.sh <id> mac-agents.sh`.

  The desktop cannot be captured: macOS asks for screen-recording permission, which nobody can give. Check windows with `code --status`, which lists their titles, and with the logs.

## Cleanup

`full-run.sh` destroys everything at the end, unless `--keep`. By hand:

```bash
cd tests/infra/terraform
terraform destroy -var profile=$CACTUS_TEST_PROFILE -var enable_ubuntu=true -var enable_wsl=true -var enable_mac=true
```

A Mac dedicated host cannot be released before 24 hours from its allocation. After its instance is terminated, it is also scrubbed for up to a couple of hours, during which `destroy` fails on the host. Release it later and run `destroy` again. A host passed with `mac_host_id` is not Terraform's: release it yourself.

```bash
aws ec2 describe-hosts --filter Name=tag:Project,Values=cactus-platform-tests --query 'Hosts[].[HostId,State,AllocationTime]'
aws ec2 release-hosts --host-ids <h-...>
```

Without the state, everything carries the tag `Project=cactus-platform-tests`:

```bash
aws resourcegroupstaggingapi get-resources --tag-filters Key=Project,Values=cactus-platform-tests --query 'ResourceTagMappingList[].ResourceARN'
```

A Scaleway Mac mini deletes itself at its `deletable_at` (`scaleway-mac.sh info`).

## GitHub's runner

`.github/workflows/tests.yml` runs on GitHub's Linux runner at every push and pull request: the unit tests, the type checks, the Web UI's build and its browser tests that need no Docker. That, with the tests on your own platform, is what a contribution needs.

GitHub's other runners cannot take over what these machines do: the macOS runners have no nested virtualization, so no colima, and the Windows runners have no WSL 2, which Cactus needs there.
