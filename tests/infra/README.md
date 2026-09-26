# Optional platform tests on EC2

Throwaway machines to run cactus on native Ubuntu, Windows and macOS: the unit tests, the end-to-end scenarios that need no AWS login, and the checks that need a desktop (VS Code opening on the container, the window closing at stop, the desktop shortcut, the browser signing in).

**These tests are never run unless the user asks for them.** They create billable resources in an AWS account. Before creating anything, whoever runs them (a person or a coding agent) must:

1. have the user name the **AWS profile** (and so the account) to use: there is no default;
2. agree with the user **which platforms**, **on-demand or Spot** (below), and the **region**;
3. give the user the **expected cost** of that run (below) and get their confirmation;
4. destroy everything at the end (and keep the cleanup commands at hand from the start).

## What is created

`terraform/` (local state, never committed): a VPC with a private subnet and a NAT gateway, VPC interface endpoints for SSM, an S3 bucket for the code and the logs, and one instance per platform turned on with `enable_ubuntu`, `enable_windows`, `enable_mac`. All three are off by default.

> **Cost warning: macOS.** `enable_mac=true` allocates an EC2 Mac dedicated host, which AWS bills for **at least 24 hours** from its allocation, even if you destroy it after ten minutes (about 17 $ in eu-west-1 in September 2026; check the current price, below). Turn it on only when the user has agreed to that cost; every `plan` and `apply` with it on prints a warning that says so. To reuse a Mac host that is already allocated (its 24 hours are already being paid), pass `-var mac_host_id=h-...`: Terraform then puts the instance on it and neither creates nor releases the host.

- No inbound rule anywhere, no SSH, no RDP: the machines are reached with SSM Run Command through the endpoints, and go out through the NAT on ports 80 and 443 only.
- No IAM is created: SSM manages the instances through the account's *Default Host Management Configuration* (Systems Manager > Fleet Manager > Account management). It must be enabled in the region, or the instances never show up in SSM.
- The profile needs to create VPC, EC2 (including a Mac dedicated host), S3 and SSM commands.

| Platform | Instance | Notes |
|---|---|---|
| Ubuntu 24.04 | m8i.large | |
| Windows Server 2025 | m8i.large (`windows_instance_type`) | nested virtualization on (WSL 2 under the container engine), only on 8th-generation Intel types (c8i, m8i, r8i); m8i.xlarge gives 16 GiB |
| macOS 26 | mac2.metal on a dedicated host (`mac_instance_type`) | the host is billed for **24 hours at least** and cannot be released earlier |

## Expected cost

Prices change: look them up for the region before every run, and give the user the total for the planned duration.

```bash
# On-demand, per hour (Linux / Windows instances, Mac host, NAT gateway, interface endpoints)
aws pricing get-products --region us-east-1 --service-code AmazonEC2 --filters \
  Type=TERM_MATCH,Field=instanceType,Value=m8i.large Type=TERM_MATCH,Field=regionCode,Value=eu-west-1 \
  Type=TERM_MATCH,Field=operatingSystem,Value=Windows Type=TERM_MATCH,Field=tenancy,Value=Shared \
  Type=TERM_MATCH,Field=preInstalledSw,Value=NA Type=TERM_MATCH,Field=capacitystatus,Value=Used \
  --query 'PriceList[0]' --output text | python3 -c "import json,sys; t=json.load(sys.stdin)['terms']['OnDemand']; print([d['pricePerUnit'] for x in t.values() for d in x['priceDimensions'].values()])"
aws pricing get-products --region us-east-1 --service-code AmazonEC2 --filters \
  Type=TERM_MATCH,Field=instanceType,Value=mac2 Type=TERM_MATCH,Field=regionCode,Value=eu-west-1 \
  Type=TERM_MATCH,Field=productFamily,Value="Dedicated Host" --query 'PriceList[0]' --output text | head -c 2000
# Spot, the last prices
aws ec2 describe-spot-price-history --region eu-west-1 --instance-types m8i.large \
  --product-descriptions "Linux/UNIX" "Windows" --max-items 4 --query 'SpotPriceHistory[].[ProductDescription,AvailabilityZone,SpotPrice]'
```

For reference only (eu-west-1, on-demand, September 2026): network 0.086 $/h while the VPC exists (NAT 0.048, three endpoints 0.033, one public IPv4 0.005) plus 0.048 $/GB through the NAT; Ubuntu m8i.large 0.118 $/h; Windows m8i.large 0.210 $/h; the Mac host 0.716 $/h, so at least about 17 $ for its 24 hours. A run of all three platforms was about 25-30 $, two thirds of it the Mac host.

### Spot

`-var use_spot=true` puts Ubuntu and Windows on Spot: usually much cheaper, but AWS may take the instance back at any time (it is then terminated, and the run starts over). The Mac host cannot be Spot. Ask the user which they prefer.

## Running

```bash
export CACTUS_TEST_PROFILE=<the profile the user named>
cd tests/infra/terraform
terraform init
terraform plan -var profile=$CACTUS_TEST_PROFILE -var enable_ubuntu=true -out plan.tfplan   # add enable_windows / enable_mac / use_spot
terraform apply plan.tfplan
```

Every later `plan`/`apply` must pass **all** the `enable_*` flags in use, or Terraform destroys the machines left out. Wait until an instance is *Online* in SSM (`aws ssm describe-instance-information`): a few minutes, 15-30 for the Mac.

The scripts in `scripts/` read the profile from `CACTUS_TEST_PROFILE` and the region and bucket from the Terraform outputs:

| Script | What for |
|---|---|
| `run.sh <id> <linux\|windows> <script>` | run a script as root / SYSTEM with SSM, print its output (capped at 24000 characters) |
| `linux-job.sh <id> <job.sh>` | the same, with `$CODE_URL` pointing at the uploaded working tree |
| `mac-job.sh <id> <job.sh>` | a job as `ec2-user` in its macOS desktop session, with `$CODE_URL` and Homebrew on `PATH` |
| `win-job.sh <id> <job.ps1> [shots...]` | a job as the Windows user `tester` in its desktop session, with `$CODE_URL`, screenshots and clicks (`win-helpers.ps1`) |
| `push.sh` | upload the working tree, print a presigned URL for it |
| `put-url.sh <name>`, `get.sh <name>` | a presigned upload URL for a log or screenshot, and its download |
| `browser-check.py` | a headless-Chromium check of the Web UI's sign-in (with Playwright on the instance) |

Presigned URLs carry the profile's temporary credentials for as long as they last: never print them in logs, and remember that SSM keeps the commands it ran.

**Ubuntu**: `run.sh <id> linux ubuntu-setup.sh`, then `linux-job.sh <id> ubuntu-cactus.sh`.

**Ubuntu, experimental editors**: `linux-job.sh <id> ubuntu-agents.sh` (Codex in VS Code, Claude Code and Codex in Cursor and Kiro, on the headless desktop).

**Windows**: `run.sh <id> windows windows-setup.ps1`; reboot (`shutdown.exe /r /t 5 /f` through `run.sh`); `run.sh <id> windows windows-setup-2.ps1` (checks that `tester` is logged on); `as-tester.py windows-podman.ps1 --elevated`, run with `run.sh`; then `win-job.sh <id> windows-cactus.ps1`, and `win-job.sh <id> windows-agents.ps1` for the experimental agents and editors. The first VS Code start shows its welcome and trust dialogs: take a screenshot (`Shot $SHOT_<name>`) and click them away (`[Mouse]::Click(x, y)`).

**macOS**: before the first script, wait until no SSM command is in progress on the instance (`aws ssm list-commands --instance-id <id> --query "Commands[?Status=='InProgress'].DocumentName"`): an account's SSM Quick Setup may run `AWS-UpdateSSMAgent` as soon as the instance registers, and a reboot in the middle of it leaves the Mac without its agent: unreachable, and not recovered by a root volume replacement. A new instance on the same host must then wait for the host's scrubbing after the termination, which took more than an hour and a half in September 2026. Then `run.sh <id> linux mac-setup.sh` (a random password for `ec2-user`, kept on the instance, autologin, reboot), then `mac-job.sh <id> mac-install.sh` (Homebrew: colima, Docker CLI, Python, Node, VS Code; starts colima) and `mac-job.sh <id> mac-cactus.sh`. `mac-job.sh <id> mac-agents.sh` then checks the experimental agents and editors: Codex in VS Code, Claude Code and Codex in Cursor and in Kiro (installed with Homebrew, not signed in). `mac-job.sh` runs a job as `ec2-user` in its desktop session. The desktop cannot be captured (macOS asks for screen-recording permission, which nobody can give): check windows with `code --status`, which lists their titles, and the logs.

### Checks with a desktop

On each platform, with a workspace such as `~/ws/demo` (a git repository):

1. `cactus start --no-aws --yes ~/ws/demo`: VS Code opens attached to the container (the window title has "Dev Container").
2. `cactus stop ~/ws/demo`: the window closes by itself, the container is gone.
3. `cactus-ui --create-shortcut`, then open the shortcut: the server starts and the browser opens signed in (the address loses its `#/?login=` part).
4. From the Web UI, start a session, stop it with `cactus stop`, start it again: VS Code attaches each time.
5. `cactus-ui --stop` with a session running: no container is left.
6. The VS Code extension (`npm run package` in `ui/vscode-extension`, then `code --install-extension`): `~/.cactus/api.log` shows its calls answered 200.

## Cleanup

```bash
cd tests/infra/terraform
terraform destroy -var profile=$CACTUS_TEST_PROFILE -var enable_ubuntu=true -var enable_windows=true -var enable_mac=true
```

A host passed with `mac_host_id` is not Terraform's: release it yourself (below). A Mac dedicated host cannot be released before 24 hours from its allocation, and after its instance is terminated it is scrubbed for up to a couple of hours: `destroy` then fails on the host. Release it later and run `destroy` again:

```bash
aws ec2 describe-hosts --filter Name=tag:Project,Values=cactus-platform-tests --query 'Hosts[].[HostId,State,AllocationTime]'
aws ec2 release-hosts --host-ids <h-...>
```

Without the state, everything carries the tag `Project=cactus-platform-tests`:

```bash
aws resourcegroupstaggingapi get-resources --tag-filters Key=Project,Values=cactus-platform-tests --query 'ResourceTagMappingList[].ResourceARN'
```
