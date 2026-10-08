# Remote sessions

A remote session runs on an EC2 instance, so the agent keeps working while your computer is off. You follow it from your phone, on Telegram: its replies, your next instruction, its permission requests. Back at your computer, you bring its work into your folder.

## Setting it up

In the Web UI's Settings, section *Remote*, or in the config:

```yaml
remote:
  profile: my-sandbox                    # the account that runs the instances: best, one only you can reach
  subnet: subnet-0123456789abcdef0       # with a way out to the internet (a NAT gateway)
```

**Use an account only you can reach**, such as a personal sandbox account: see [who can do what](#who-can-do-what).

Cactus creates no network: the instance goes in your subnet, with a private address only. It must reach the internet through the subnet's NAT gateway, for the agent's model, the packages and AWS. A subnet whose default route goes to an internet gateway is refused. The instance is a spot `t3.large` by default (`instance_type`, `spot`).

At the first start, cactus makes what it needs and keeps it for later sessions:
- the security group: out on HTTPS and HTTP; in, SSH from the endpoint only;
- the VPC's EC2 Instance Connect Endpoint: one per VPC, no charge, reused if the VPC has one;
- your disk key: a KMS key only you may use, about 1 USD a month.

The instance gets no role, except with the role way.

On this computer you need the AWS CLI v2, version 2.12 or later. What your profile needs: [permissions](#permissions-your-profile-needs).

## The session's AWS credentials: three ways

| | `user` (default) | `phone` | `role` |
|---|---|---|---|
| What the instance uses | Your temporary credentials of each session profile, sent to its memory | An IAM Identity Center sign-in you make on your phone when the session asks | Its own role, which the cactus role of each account trusts |
| How long | Until your profiles' session ends (a permission set: 1 to 12 hours); then the agent goes on without AWS, or the session ends (`end_with_credentials`) | Renewed by itself while your Identity Center sign-in lasts; then it asks you again | As long as the session: the role renews itself |
| Setup | None | Once: the companion, on Telegram | Once per account, by whoever deploys the cactus role |
| Who the session is for | Your identity, as in a local session | Your identity, checked against your computer's | The identity your computer states at the start (CloudTrail also shows the instance) |

Set it with `remote.credentials` (Settings › Remote).

**The user way** needs nothing more. Your SSO login never leaves your computer, and an IAM user's keys become a session token.

**The phone way** needs the companion, a Telegram Mini App you host and pair once with your computer: [Telegram › the companion](telegram.md#the-companion-signing-in-to-aws-from-the-phone). Your session profiles must sign in with IAM Identity Center, one portal per session. The session starts once you have signed in. Like the AWS CLI's, the sign-in reaches every account and role you have in that Identity Center. It stays in the instance's memory, out of the container, and is logged out at the end and on `/revoke`.

**The role way** is set up once, from whoever deploys the cactus role. Two roads:

- **While deploying the cactus role** (a first setup, or running it again): add `--remote PROFILE=ROLE`, the profile of the instances' account and the name of their role (`CactusRemoteHost` if you leave `=ROLE` out). Cactus deploys that role there first (stack `cactus-remote`, its instance profile has the same name), then the cactus role trusting it, as one plan you confirm:

  ```bash
  cactus setup -p dev=poweruser --remote my-sandbox=CactusRemoteHost
  cactus setup -m org-management -o ou-abcd-dev00000=poweruser --remote my-sandbox=CactusRemoteHost
  ```

  In a setup file: `remote: my-sandbox=CactusRemoteHost`, or `remote: {profile: my-sandbox, role: CactusRemoteHost, region: eu-west-1}`. When the instances' role exists already, `--remote` (or `remote:`) also takes its ARN.
- **For cactus roles deployed before:** `cactus setup remote --remote PROFILE=ROLE` (default: `remote.profile` and `CactusRemoteHost`) deploys the instances' role, then looks for the cactus roles that profile deployed, and those of each `--roles-in` profile (stacks, and the StackSets a management account or delegated administrator manages), and asks before updating each one. Only the trust changes; everything else stays as deployed.

  ```bash
  cactus setup remote --remote my-sandbox=CactusRemoteHost --roles-in dev --roles-in org-management
  ```

Then leave `remote.instance_profile` empty (cactus takes the role's), and set `remote.credentials: role`. Running either again is safe: the instances' role keeps every cactus role it may already assume. Its name, once deployed, stays: the cactus roles trust it by name, so setup refuses another one in the same account.

The trust admits only sessions named `claude-*` that carry a source identity; the session policy still applies, within the role's ceiling. Any instance with that role can assume the cactus role while the trust stays, so keep the role to cactus alone.

## Your phone

Pair your Telegram bot in Settings, section *Phone*, or with `cactus channel setup`, and set an authenticator app for high-risk answers: [Telegram](telegram.md).

## Starting one

In the Web UI: *New session*, *Where it runs: A remote instance*, the agent's first instruction in *Task*, *Check what is sent*, then *Start*. On a terminal:

```bash
cactus start --remote --task "Fix the failing tests in api/" ~/proj -p dev=poweruser
```

**Which agent runs:**

| Your setting | What the instance runs |
|---|---|
| Claude Code or Codex as the agent | Its CLI |
| Cursor or Kiro, with no agent (their own AI) | Their own CLI, with an API key in `~/.cactus/cursor-api-key` or `~/.cactus/kiro-api-key` (Kiro: Pro plans). Experimental: cactus does not see its tool calls, so `allowed_tools` cannot apply. Each instruction and reply is kept in the session's records instead. |

The model and effort each one starts with are set in `models:` (Settings, section *Agent*).

**Your folder** goes as it is, uncommitted changes included, a git repository or not (git's data for it is kept in `~/.cactus/remote/shadow/`). Left out, and listed before the start:

- what `.gitignore` excludes;
- caches;
- files that look like secrets (`.env`, keys, `*.tfstate`...);
- files over 50 MB.

**What the agent may do without asking** (`remote.agent_permissions`): `edits` (file edits, and `cactus-perm`) or `all` (every tool). The session policy, the egress allowlist and `allowed_tools` stay the limits.

**A session you are running** can carry on remotely: *Continue on a remote instance…* in its details (`--continue` on a terminal). It stops here, and the agent resumes the same conversation there.

## From your phone

At the end of each turn the agent's reply comes to the chat, as text: links defanged, credentials masked, and the agent is told its replies go there. Reply to give it the next instruction. With `channel.voice`, a voice message works too: it is transcribed on the instance, the text comes back, and `/y` sends it.

| Command | What it does |
|---|---|
| `/status` | What the session is doing |
| `/stop` | End the session |
| `/revoke` | Take its AWS credentials away, for good (signed in from the phone: and log that sign-in out) |
| `/signin` | Signed in from the phone: the companion's link again |
| `/approve <request> [code]`, `/deny <request>` | Answer a permission request |

How a permission request is approved depends on its risk:

- **Low risk** (no warning, and the checks, on with `analysis.auto_minutes`, found nothing): a button, or `/approve`.
- **Any other request:** only `/approve <request> <code>`, with your authenticator (`channel.totp`).

## When it ends, and bringing the work back

A session ends:

- `remote.idle_minutes` (15) after the agent's last turn with no reply;
- at `remote.max_hours` (8, held at every boot);
- with `/stop`.

The instance then commits the folder, deletes everything secret, tells you, and stops.

To bring the work back: in Sessions, under *Remote*, *Bring back* then *Apply*; on a terminal, `cactus stop ~/proj` (`--discard` drops it). Until then cactus reminds you at every command.

The changes go into your folder when you changed none of the same files since the start; otherwise they go to a new folder next to it (`proj.cactus-<id>`). The session's records come back too, so `cactus scan` reports on it. The instance is then terminated.

## Security of the instance

### What it holds

| Where | What | Until |
|---|---|---|
| Memory (`/run/cactus`) | Your temporary credentials (user way) or your sign-in from the phone (phone way), git tokens, an editor CLI's API key, the Telegram bot's token and pairing | The session's end, or the instance's stop |
| Its disk (encrypted with your key) | Your folder, the session's records, the agent's login | Bring back, or Terminate |
| Its user data (readable by whoever may describe the instance) | This session's public SSH key, the setup script | Terminate |

The phone way's sign-in reaches every account and role you have in that IAM Identity Center, like the AWS CLI's: the reason to keep the instance to yourself.

### Who can do what

| What | Who | How cactus keeps it so |
|---|---|---|
| Log in, run a command | Only your computer, with the session's key | No Systems Manager agent (Debian's image has none; any other is removed at the first boot), no EC2 Instance Connect key lookup, sshd takes only that key; checked before anything is sent |
| Open a tunnel to its SSH port | Anyone allowed EC2 Instance Connect in the account | Without the key the tunnel leads nowhere |
| Run a Systems Manager command or session | Nobody | Systems Manager does not know the instance |
| Read its disk, a snapshot of it, or attach it elsewhere | Only you | Your KMS key: its policy lets only you use it |
| Start it again once stopped (for example with other user data) | Only you, and EC2's Spot service after an interruption | Starting it needs your key |
| Stop or terminate it | Anyone allowed EC2 in the account | On purpose: see below |
| Manage the disk key, never use it | You, plus whom `remote.disk_key_admins` names | See below |

**Stopping and terminating are left to the account, on purpose.** If you are ever cut off (a lost login, a removed permission set), someone else must still be able to end the billing. Stopping clears the instance's memory, where its secrets are. Its disk stays encrypted with your key, so nothing is read either way.

**In a shared account**, an administrator can narrow this further with a service control policy that denies everyone but you the other EC2 and Instance Connect actions on what carries the `cactus:remote` tag. Leave stopping and terminating out of that policy, for the reason above. A personal sandbox account needs none of this.

### The disk key

With `remote.disk_key: cactus` (the default), the first start makes a KMS key for you, named `alias/cactus-remote/<your user>`, in the instances' account and region. Every later session reuses it.

- **Who may use it:** your role, matched by its ARN. In an IAM Identity Center permission set, only your own user of it, matched by the session name Identity Center sets. Others signed in with the same permission set cannot use it. The match is by name, so it still works when Identity Center makes the permission set's role again. EC2's Spot service may use it too, to restart an instance after an interruption.
- **Who may manage it** (`remote.disk_key_admins`), never use it:
  - `none` (default): only you.
  - `tagged`: also principals tagged `cactus:key-admin=true`, such as a break-glass role your administrators keep.
  - `account`: also the account's administrators, through IAM. The key can then never be lost; one of them could rewrite its policy to use it, and CloudTrail records that.
- **Changing it** in the config updates the key's policy at the next start. A policy change takes some seconds to reach every KMS server.
- **Your own key** instead: `remote.disk_key: <key ARN or alias>`; or `account` for the account's default EBS key, which anyone allowed EBS there can use.

### If you lose access to the account

The instance and its work are yours only. Someone else in the account can still end the costs:

1. **Cancel the spot request first**, then terminate the instance: a persistent spot request starts a new instance when its own is terminated. Both carry the tag `cactus:remote`.
2. **The disk key:**
   - with `account` or `tagged`, an administrator schedules its deletion (no charge while it waits);
   - with `none`, nobody else can, not even the account's root user, and it stays, about 1 USD a month, until AWS Support helps the account regain it.
3. **The security groups and the EC2 Instance Connect Endpoint** cost nothing. Delete them once no instance uses them.

The work not brought back is lost: only your key could read it.

### Telegram and phishing

- Telegram's connection is encrypted, but bot chats are not end-to-end, and Telegram keeps them. If what the agent works on must not leave the company, set `channel.agent_replies: false`.
- Cactus never asks you in the chat for a password or a sign-in code: [Telegram › security](telegram.md#security-phishing-and-what-remains).
- A profile of the instances' own account may be a session profile: its session policy then denies Systems Manager's ways to run anything (account-wide), Instance Connect, and every EC2 action on the instance and what belongs to it.

## What stays in the account

| What | Made | Kept | Cost | Removing it |
|---|---|---|---|---|
| The instance and its disk | At each start | Until Bring back, Terminate or `cactus stop --discard` | Its hourly price while it runs; its disk while it exists | Terminate (cancel its spot request first) |
| Security group `cactus-remote-<vpc>` | First start in a VPC | For later sessions | None | Delete when no instance uses it |
| EC2 Instance Connect Endpoint, and its group `cactus-remote-eice-<vpc>` | First start in a VPC with none (an existing one is reused) | For later sessions | None | Delete the endpoint, then its group |
| Your disk key `alias/cactus-remote/<you>` | First start with `disk_key: cactus` | For later sessions | About 1 USD a month | Delete the alias and schedule the key's deletion (7 to 30 days, free while waiting), once no instance uses it |
| Stack `cactus-remote` (the role way's instance role) | `cactus setup remote` | Until deleted | None | Delete the stack |

## Permissions your profile needs

In the account of `remote.profile`:

- **EC2:**
  - `RunInstances`, `CreateTags`, `DescribeInstances`, `DescribeInstanceTypes`, `DescribeImages`;
  - `StartInstances`, `TerminateInstances`, `CancelSpotInstanceRequests`;
  - `DescribeSubnets`, `DescribeRouteTables`;
  - `DescribeSecurityGroups`, `CreateSecurityGroup`, `AuthorizeSecurityGroupIngress`, `AuthorizeSecurityGroupEgress`, `RevokeSecurityGroupEgress`.
- **EC2 Instance Connect Endpoint:** `ec2:CreateInstanceConnectEndpoint`, `ec2:CreateNetworkInterface`, `ec2:DescribeInstanceConnectEndpoints` and `ec2-instance-connect:OpenTunnel`. The first endpoint in the account also needs `iam:CreateServiceLinkedRole`, for EC2 Instance Connect's own role. `OpenTunnel` can be limited to port 22 (`ec2-instance-connect:remotePort`).
- **KMS:** `CreateKey`, `CreateAlias`, `DescribeKey`. The key's own policy then gives you everything else on it.
- **The image:** `ssm:GetParameter` on the public parameter of Debian's images (no Systems Manager on the instance).
- **The role way:** `cloudformation:DescribeStacks` and `iam:PassRole` on the instances' role.

On this computer: the AWS CLI v2, version 2.12 or later (its `ec2-instance-connect open-tunnel`), `ssh` and `git`.

## Costs

| What | When |
|---|---|
| The instance | Its spot (or on-demand) hourly price while it runs |
| Its disk | While it exists, until Bring back or Terminate |
| Your disk key | About 1 USD a month, prorated, while it exists |
| Your subnet's NAT gateway | As usual, by you |
| The endpoint, the security groups | Nothing (traffic between zones aside) |

Prices: the AWS pricing pages for your region.

## When something goes wrong

| Message | What it means |
|---|---|
| *the instance still has another way in (…): nothing was sent* | The instance's image or the account put a Systems Manager agent, a key lookup or another key there, and the first boot could not remove it. Nothing of yours was sent. Terminate it: `cactus stop --discard <id>`. |
| *needs the AWS CLI v2, 2.12 or later* | Update the AWS CLI on this computer. |
| *… lets in more than SSH from the VPC's EC2 Instance Connect Endpoint* | `remote.security_group` has other inbound rules: leave it empty, and cactus makes its own. |
| *… needs one inbound rule: TCP 22 from …* | `remote.security_group` needs SSH from the endpoint's group, and nothing else. |
| Bring back fails with `Client.InvalidKMSKey` | The disk key is disabled, scheduled for deletion, or its policy does not match who you are now (another user, another role): only the key's owner can start the instance. |
| The endpoint cannot be made | A VPC takes one EC2 Instance Connect Endpoint, and an account five per region: reuse the VPC's, or free one. |

How it works inside: [design/remote.md](design/remote.md).
