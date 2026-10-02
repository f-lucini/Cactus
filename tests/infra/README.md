# Platform tests on AWS Spot

Throwaway machines that run every Cactus test on every platform: native Ubuntu, native Windows (PowerShell, Podman), Windows from a WSL shell (Docker Engine in WSL) and, on request, macOS. On each one:

- the unit tests;
- the end-to-end scenarios, real Docker included (the AWS scenarios too, when you give the run a profile: [below](#the-aws-scenarios));
- the Web UI in a real browser (Playwright);
- the VS Code extension in a real extension host;
- the desktop checks: every agent in every editor (VS Code, Cursor, Kiro) attaches, and closes at stop.

They are the only place these tests run. A developer machine runs the unit tests at most.

**These tests are never run unless the user asks for them.** They create billable resources in an AWS account. Before creating anything, whoever runs them (a person or a coding agent) must:

1. have the user name the **AWS profile** (and so the account) for the machines: there is no default;
2. agree with the user on **which platforms** and the **region**, and whether the run includes the [AWS scenarios](#the-aws-scenarios) (with which profile) and the model scenarios;
3. give the user the **expected cost** of that run ([below](#expected-cost)) and get their confirmation;
4. destroy everything at the end ([`full-run.sh`](#one-command) does it unless told `--keep`).

**Topics**

- [What is created](#what-is-created)
- [Expected cost](#expected-cost)
- [One command](#one-command)
- [The AWS scenarios](#the-aws-scenarios)
- [macOS on Scaleway](#macos-on-scaleway)
- [Step by step](#step-by-step)
- [Cleanup](#cleanup)
- [Later: GitHub-hosted runners](#later-github-hosted-runners)

## What is created

`terraform/` (local state, never committed):

- a VPC with one public subnet;
- an S3 bucket for the code, the results and the logs, emptied after 7 days;
- one instance per platform turned on with `enable_ubuntu`, `enable_windows`, `enable_wsl`, `enable_mac`, all off by default.

Ubuntu, Windows and WSL run on **Spot** (`use_spot`, on by default). AWS may take a Spot instance back at any time: it is then terminated, `full-run.sh` reports it, and the run starts over.

> **Cost warning: macOS.** `enable_mac=true` allocates an EC2 Mac dedicated host, which AWS bills for **at least 24 hours** from its allocation, even if you destroy it after ten minutes (about 17 $ in eu-west-1 in September 2026). It stays off unless the user agrees to that cost. A [Scaleway Mac mini](#macos-on-scaleway) costs about a quarter of that for the same 24 hours. To reuse an EC2 Mac host that is already allocated, pass `-var mac_host_id=h-...`.

- **No inbound rule anywhere**, no SSH, no RDP. The machines are driven with SSM Run Command, and go out on ports 80 and 443 only, through their public IPv4 address. There is no NAT gateway and no VPC endpoint: they were most of the fixed hourly cost.
- **No IAM is created.** SSM manages the instances through the account's *Default Host Management Configuration* (Systems Manager > Fleet Manager > Account management). It must be enabled in the region, or the instances never show up in SSM.
- The profile needs to create VPC, EC2 (including Spot and, for macOS, a dedicated host) and S3 resources, and to send SSM commands.

| Platform | Instance | Notes |
|---|---|---|
| Ubuntu 24.04 | m8i.large (`ubuntu_instance_type`), Spot | Xvfb and openbox as the desktop |
| Windows Server 2025, native | m8i.xlarge (`windows_instance_type`), Spot | Podman on WSL 2; nested virtualization on, which only 8th-generation Intel types offer (c8i, m8i, r8i) |
| Windows Server 2025, WSL | m8i.xlarge, Spot | Ubuntu 24.04 in WSL 2 with Docker Engine; VS Code, Cursor and Kiro on Windows. Its own machine, so it runs alongside native Windows |
| macOS 26 | mac2.metal on a dedicated host (`mac_instance_type`) | off by default; billed **24 hours at least** |

## Expected cost

Prices change: before every run, look up the Spot prices and give the user the total for the planned duration.

```bash
export CACTUS_TEST_PROFILE=<the profile the user named>
tests/infra/scripts/full-run.sh --platforms ubuntu,windows,wsl --estimate
```

`--estimate` prints the current Spot prices of the types used, and nothing is created. For the on-demand prices, or another region:

```bash
aws pricing get-products --region us-east-1 --service-code AmazonEC2 --filters \
  Type=TERM_MATCH,Field=instanceType,Value=m8i.xlarge Type=TERM_MATCH,Field=regionCode,Value=eu-west-1 \
  Type=TERM_MATCH,Field=operatingSystem,Value=Windows Type=TERM_MATCH,Field=tenancy,Value=Shared \
  Type=TERM_MATCH,Field=preInstalledSw,Value=NA Type=TERM_MATCH,Field=capacitystatus,Value=Used \
  --query 'PriceList[0]' --output text | python3 -c "import json,sys; t=json.load(sys.stdin)['terms']['OnDemand']; print([d['pricePerUnit'] for x in t.values() for d in x['priceDimensions'].values()])"
```

For reference only (eu-west-1, on-demand, September 2026): Ubuntu m8i.large 0.118 $/h; Windows m8i.large 0.210 $/h, so about twice that for m8i.xlarge. A full run lasts about 1-1.5 hours on Ubuntu and 2-3 hours on each Windows machine. At on-demand prices the three platforms cost at most about 3 $, and less on Spot. On top of that:

- each public IPv4 address, about 0.005 $/h;
- the EBS volumes while they exist, a few cents;
- the AWS scenarios' calls, all free except the model calls with `--model` (a few hundred tokens).

## One command

`scripts/full-run.sh` does a whole run: it creates the machines, sets each one up, runs every suite and the desktop checks on all of them in parallel, fetches the results, and destroys everything.

```bash
export CACTUS_TEST_PROFILE=<the profile the user named>
tests/infra/scripts/full-run.sh                                  # ubuntu, windows, wsl; no AWS scenarios
tests/infra/scripts/full-run.sh --aws-profile <p> --aws-role <role>   # with the AWS scenarios
tests/infra/scripts/full-run.sh --platforms ubuntu --suites "unit ui" --no-desktop   # a quick one
```

| Option | Effect |
|---|---|
| `--platforms` | Any of `ubuntu`, `windows`, `wsl`, `scaleway`, `mac`. Default `ubuntu,windows,wsl` |
| `--suites` | Any of `unit e2e ui ext` (default: all) |
| `--no-desktop` | Leaves out the desktop checks |
| `--aws-profile`, `--aws-role` | The [AWS scenarios](#the-aws-scenarios) |
| `--model` | Also the scenarios that send a few tokens to a model (`CACTUS_E2E_MODEL=1`) |
| `--aws-write` | Also the scenarios that change IAM (`CACTUS_E2E_AWS_WRITE=1`: taking back a session's credentials puts an inline policy on the role) |
| `--slow` | Also the scenarios that wait for CloudTrail delivery (`cactus scan`, up to 20 minutes; `CACTUS_E2E_SLOW=1`). With `--model` too, the scan's analysis runs on Bedrock with the `--aws-profile` credentials |
| `--keep` | Leaves the machines up at the end (for a look with SSM; then [Cleanup](#cleanup)) |
| `--estimate` | Prints the prices and stops |

**Results** go to `tests/infra/out/<run>/` (never committed):

- `SUMMARY.md`: pass or fail per platform; the totals per suite (tests, failures, errors, skipped); the coverage; the id of every failed test;
- one `<platform>.log`: each step, with its output;
- one folder per platform: the JUnit XML of each suite, `coverage.txt` and `coverage.xml` (the host code, measured in the tests and in the `cactus` and `cactus-ui` processes they start), the suite logs, the Web UI screenshots taken on failures, the extension's results.

The exit status is 0 only if everything passed.

What runs where:

| Script | What for |
|---|---|
| `test-suite.sh` | The four suites on Linux, WSL and macOS, as the machine's user; uploads `results.tgz` |
| `windows-cactus.ps1` | The same on native Windows |
| `ubuntu-agents.sh`, `windows-agents.ps1`, `wsl-agents.ps1`, `mac-agents.sh` | The desktop checks, one `PASS` or `FAIL` line per agent and editor |
| `ubuntu-setup.sh`, `windows-setup.ps1` + `windows-setup-2.ps1` + `windows-podman.ps1`, `wsl-setup.ps1`, `mac-setup.sh` + `mac-install.sh` | Each machine's setup |
| `run.sh`, `linux-job.sh`, `win-job.sh`, `mac-job.sh`, `scaleway-mac.sh job` | Run a script on a machine ([Step by step](#step-by-step)) |
| `push.sh`, `put-url.sh`, `get.sh`, `aws-creds.sh` | The working tree up, results down, credentials for the AWS scenarios |

## The AWS scenarios

The end-to-end scenarios marked `aws` start real sessions: they assume the cactus role, rotate its credentials and answer permission requests through the Web UI's API. Without `--aws-profile` they are left out.

With `--aws-profile P`, `aws-creds.sh` exports the **current temporary credentials** of `P` and sends them to each machine:

- they go into a profile of their own, `cactus-e2e`;
- they travel through the run's bucket (encrypted, a presigned URL), never through SSM commands or logs;
- only an SSO or assumed-role session is accepted, never long-term keys.

They expire on their own, and the machines are destroyed at the end.

- `P` is a profile of the **test account** where `cactus setup` deployed the role (`--aws-role`, default the one your config assumes). Prefer a permission set limited to what the scenarios need over an administrator: assume the cactus role, `sts:GetCallerIdentity`, IAM Access Analyzer's `ValidatePolicy` and `CheckAccessNotGranted`, the IAM simulation cactus runs for its escalation guard, and, with `--aws-write`, `iam:PutRolePolicy` and `iam:DeleteRolePolicy` on that role.
- Sign in just before the run: the credentials must outlive it. `aws-creds.sh` warns when they have less than 2 hours left. Raise the permission set's session duration if needed.
- The probes the scenarios run in the container change nothing. EC2 calls use `--dry-run`. IAM calls name a user that does not exist, and a missing user means the call was allowed.

## macOS on Scaleway

Apple's licence makes every cloud Mac a 24-hour rental at least. A Scaleway Mac mini M2 (16 GB) costs 0.17 €/h, about 4 € for those 24 hours, against about 17 $ for an EC2 Mac host (Scaleway's prices, October 2026: check [scaleway.com/en/pricing/apple-silicon](https://www.scaleway.com/en/pricing/apple-silicon/)). The M1 is cheaper, but its 8 GB are too few for colima, the containers and the editors.

`scripts/scaleway-mac.sh` orders the Mac through Scaleway's API and **flags it for deletion as soon as its 24 hours end**: a forgotten Mac costs one day, not a month. Within those 24 hours, `full-run.sh --platforms scaleway` reuses it. The code and the results go through the AWS run's bucket, so `terraform apply` must have run, even with no AWS instance enabled.

### One-time setup

In the [Scaleway console](https://console.scaleway.com):

1. **Account and billing.** Create the account, add a payment method, and agree to the Bare Metal and macOS licence conditions.
2. **Project.** Create a project `cactus-tests`. Note its ID (*Project settings*).
3. **IAM application**, a robot identity that is not you. Under *IAM > Applications*, create `cactus-tests-runner`.
4. **Policy.** Under *IAM > Policies*, create `cactus-tests-apple-silicon` for that application with one rule: scope *Access to resources* in the project `cactus-tests`, and the permission set **`AppleSiliconFullAccess`** only. The key can then order, read and delete Mac minis in that project, and nothing else.
5. **API key.** Under the application's *API keys*, generate a key with an **expiry**, for example 90 days. Scaleway shows the secret key once: keep the page open for the next step.
6. **SSH key.** The Mac mini accepts the project's SSH keys. Generate one just for these tests, in WSL, and upload its public half in the console (*Project cactus-tests > SSH keys*):

   ```bash
   ssh-keygen -t ed25519 -N '' -C cactus-tests -f ~/.ssh/cactus-scaleway
   cat ~/.ssh/cactus-scaleway.pub      # paste it in the console
   ```

### Storing the keys

The API key and the private SSH key go into **SSM Parameter Store** as `SecureString` values: encrypted with KMS (the account's `aws/ssm` key), free in the standard tier, audited by CloudTrail. Put them in the test account and region that `CACTUS_TEST_PROFILE` uses. They then never sit in a file, a repository or an environment file. `scaleway-mac.sh` reads them at each run with that profile and keeps them in memory, or in a private temporary folder removed at exit. AWS Secrets Manager works the same way, at 0.40 $ a month per secret, if you want its automatic rotation.

```bash
export AWS_PROFILE=<the profile of the test machines>
read -rp  'Scaleway access key (SCW...): ' SCW_ACCESS
read -rsp 'Scaleway secret key: ' SCW_SECRET; echo          # not echoed, not in the shell history
read -rp  'Scaleway project ID: ' SCW_PROJECT
f=$(mktemp); chmod 600 "$f"
printf '{"access_key":"%s","secret_key":"%s","project_id":"%s","zone":"fr-par-1"}' "$SCW_ACCESS" "$SCW_SECRET" "$SCW_PROJECT" > "$f"
aws ssm put-parameter --name /cactus-tests/scaleway --type SecureString --overwrite --value "file://$f"
shred -u "$f"; unset SCW_SECRET
aws ssm put-parameter --name /cactus-tests/scaleway-ssh-key --type SecureString --overwrite \
  --value "file://$HOME/.ssh/cactus-scaleway"
shred -u ~/.ssh/cactus-scaleway                             # the copy in Parameter Store is the only one
```

`printf` is a shell builtin, so the secret never appears on a command line: other users of the machine see command lines, not builtins. The `zone` is where the Mac is ordered: `fr-par-1` for M2 and M4, `fr-par-3` for M1.

If other people can read Parameter Store in that account, limit `ssm:GetParameter` on `/cactus-tests/*` to the people who run the tests.

- **Rotation**: before the key expires, generate a new one, run the `put-parameter` for `/cactus-tests/scaleway` again with `--overwrite`, then delete the old key in the console.
- **Revocation**: delete the API key in the console. It stops working at once.

### Running

```bash
export CACTUS_TEST_PROFILE=<the profile of the test machines>
tests/infra/scripts/full-run.sh --platforms scaleway     # alone (the bucket is still created on AWS)
tests/infra/scripts/full-run.sh --platforms ubuntu,windows,wsl,scaleway
```

By hand, `scaleway-mac.sh` takes these commands:

| Command | What it does |
|---|---|
| `create [M2-M]` | Orders the Mac and waits until it is ready |
| `setup` | Passwordless sudo, autologin into the desktop (the editors need a session), no sleep, reboot, then `mac-install.sh` |
| `job mac-cactus.sh` | Runs a job, here the suites |
| `job mac-agents.sh` | Runs a job, here the desktop checks |
| `info` | Shows the address, the user and when the Mac can be deleted (`deletable_at`) |
| `delete` | Deletes the Mac after its 24 hours. Otherwise Scaleway deletes it itself at `deletable_at` |

`full-run.sh` does not delete the Mac: it stays for reruns until Scaleway deletes it. The Scaleway part has not been through a real run yet. Its first run should be watched (`info`, the console), and the API field names checked against Scaleway's API reference if a call is refused.

## Step by step

The same as `full-run.sh`, one step at a time, for example after a failure with `--keep`. The scripts read the profile from `CACTUS_TEST_PROFILE`, and the region and bucket from the Terraform outputs.

```bash
export CACTUS_TEST_PROFILE=<the profile the user named>
cd tests/infra/terraform
terraform init
terraform plan -var profile=$CACTUS_TEST_PROFILE -var enable_ubuntu=true -out plan.tfplan   # add enable_windows / enable_wsl / enable_mac
terraform apply plan.tfplan
```

Every later `plan` or `apply` must pass **all** the `enable_*` flags in use, or Terraform destroys the machines left out. Wait until an instance is *Online* in SSM (`aws ssm describe-instance-information`): a few minutes, 15-30 for an EC2 Mac.

| Script | What for |
|---|---|
| `run.sh <id> <linux\|windows> <script> [timeout]` | Runs a script as root or SYSTEM with SSM and prints its output (capped at 24000 characters) |
| `linux-job.sh <id> <job.sh>` | The same, starting with `$CODE_URL` (the working tree) and `$RESULTS_URL` (where the job uploads `<RESULTS_NAME>.tgz`), and `$CREDS_URL` when `CREDS_URL` is set (`aws-creds.sh`) |
| `mac-job.sh <id> <job.sh>` | A job as `ec2-user` in its macOS desktop session, with the same variables and Homebrew on `PATH` |
| `win-job.sh <id> <job.ps1> [shots...]` | A job as the Windows user `tester` in its desktop session, with the same variables, screenshots and clicks (`win-helpers.ps1`) |
| `get.sh <name> [dest]` | Downloads a result or screenshot |

Presigned URLs carry the profile's temporary credentials for as long as they last (4 hours at most). Never print them in logs, and remember that SSM keeps the commands it ran.

- **Ubuntu**:
  1. `run.sh <id> linux ubuntu-setup.sh`;
  2. `RESULTS_NAME=ubuntu linux-job.sh <id> ubuntu-cactus.sh` (the suites);
  3. `linux-job.sh <id> ubuntu-agents.sh` (the desktop checks).
- **Windows, native**:
  1. `run.sh <id> windows windows-setup.ps1`;
  2. reboot: `shutdown.exe /r /t 5 /f` through `run.sh`;
  3. `run.sh <id> windows windows-setup-2.ps1`, which checks that `tester` is logged on;
  4. `as-tester.py windows-podman.ps1 --elevated`, its output run with `run.sh`;
  5. `RESULTS_NAME=windows win-job.sh <id> windows-cactus.ps1`;
  6. `win-job.sh <id> windows-agents.ps1`.

  The first VS Code start shows its welcome and trust dialogs. Take a screenshot (`Shot $SHOT_<name>`) and click them away (`[Mouse]::Click(x, y)`).
- **Windows, WSL**: steps 1-3 of native Windows, then:
  1. `win-job.sh <id> wsl-setup.ps1`, which imports Ubuntu's WSL image (checked against its SHA256SUMS) as `tester`'s distribution, with systemd, Docker Engine and the tools;
  2. `RESULTS_NAME=wsl win-job.sh <id> wsl-cactus.ps1`;
  3. `wsl-agents.ps1` followed by `windows-agents.ps1`, concatenated into one job.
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
terraform destroy -var profile=$CACTUS_TEST_PROFILE -var enable_ubuntu=true -var enable_windows=true -var enable_wsl=true -var enable_mac=true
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

## Later: GitHub-hosted runners

Once the repository is public, GitHub's hosted runners are free for it. They can take over every suite except two:

- the end-to-end scenarios on macOS: the macOS runners have no nested virtualization, so no colima;
- those on Windows: the Windows runners have no WSL 2, so no Podman.

Those two would stay here, or move to these machines registered as self-hosted runners. Not set up yet.
