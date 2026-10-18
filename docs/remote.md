# Remote sessions

*Experimental.* A remote session runs on an EC2 instance, so the agent keeps working while your computer is off. You follow it in Telegram: its replies, your next instruction, its permission requests. Back at your computer, you bring its work into your folder.

*Before using it for work:* your folder and AWS access can go to another AWS account that you configure, maybe in another region or country, and the AWS calls then come from there. Check that this fits your organisation's guidelines and internal standards. Cactus is provided as is: its use within those rules is up to you, and its authors take no responsibility for its misuse.

**In short:**

1. Set `remote.profile` and a subnet in *Settings › Remote*, or [Set up](#set-up) a network.
2. Pair [Telegram](telegram.md).
3. *New session* › *Where it runs: A remote instance*, a *Task*, *Start*.
4. Answer the agent in its chat. When done, [bring back](#bringing-the-work-back) its work and *Terminate*.
5. When you are done, [Clean up](#what-stays-in-the-account).

## What you need

- **An AWS account for the instances** (`remote.profile`): best a personal sandbox only you can reach ([why](#who-can-do-what-in-the-aws-account)), if your organisation allows it.
- **A subnet with a way out:** best behind a NAT gateway, where the instance gets a private address only. A public subnet works only if you allow it ([A public subnet](#a-public-subnet)). [Set up](#set-up) can make either.
- **The AWS CLI v2**, 2.12 or later, on your computer.
- **The [permissions](#permissions-your-profile-needs)** in that account.
- **[Telegram](telegram.md)**, or nobody can answer the agent until you bring it back.

## Setting it up

![Settings › Remote: the account, the subnet, the mobile sign-in, and Set up / Clean up](images/settings-remote.png)

In *Settings › Remote*, or in the config:

```yaml
remote:
  profile: my-sandbox                    # the account that runs the instances: best, one only you can reach
  subnet: subnet-0123456789abcdef0       # yours, with a way out to the internet; or leave it out and Set up
```

- **The instance:** a spot `t3.large` running Debian by default (`remote.instance_type`, `remote.spot`). Other keys: [Configuration](configuration.md).
- **Where the calls come from:** the NAT gateway's AWS address, in the subnet's region. In a public subnet, CloudTrail records the instance's own address, a new one at each start. Monitoring, or policies limited to your company's addresses, may flag or refuse them.
- **At the first start,** cactus makes a security group and the VPC's EC2 Instance Connect Endpoint (a few minutes, once), or reuses the VPC's endpoint, adding an SSH-out rule for the session if needed. Each session also gets its own disk key.

### Set up

*Settings › Remote › Set up…* (`cactus setup remote --prepare`) makes ahead of time, once you confirm its plan:

| What | By default |
|---|---|
| The security group and the EC2 Instance Connect Endpoint | Made, kept |
| A network: VPC and subnet, public (the instance gets a public address) or private (a NAT gateway) | Only from *Advanced* (`--network public\|private`). Kept, and written to your settings |
| The private network's NAT gateway and Elastic IP | Made at each start, deleted when no session needs it. Tick it to keep it |
| *Keep a disk key*: one key for every session | Unticked: each session gets its own |
| *Build an image* (AMI) with Docker, the Dev Containers CLI and the tools images | Unticked: each instance installs them at its start, which takes some minutes |
| The companion's page, for `remote.mobile_signin` | Hosted when the mobile sign-in is on |

The image holds the tools images of your agents and `tools` (editable), and nothing of yours. When the image lacks a session's agent or tools, or a newer cactus changed the tools image, that start installs them as without an image. Run *Set up* again to rebuild the image. Costs: [What stays in the account](#what-stays-in-the-account).

## The session's AWS credentials

`remote.credentials` (*Settings › Remote*) picks where the instance's AWS access comes from:

| | `user` (default): yours | `role`: the instances' role |
|---|---|---|
| What the instance uses | Your temporary credentials of each session profile, in its memory | Its own role, trusted by the cactus role of each account |
| How long | Until your profiles' session ends (a permission set: 1 to 12 hours), or longer with a mobile sign-in | As long as the session |
| Setup | None | Once per account |

**Yours.** Your SSO login stays on your computer; an IAM user's keys go as a session token. When they end, the agent goes on without AWS, or the session ends (`remote.end_with_credentials`). To last longer, the safer way is `aws sso login` just before starting, and a longer permission set session (up to 12 hours, set in IAM Identity Center).

**Renewed from your mobile device** (`remote.mobile_signin`, off by default): about 20 minutes before your credentials end, the session asks you to sign in to AWS in [the companion](telegram.md#the-companion-signing-in-on-your-mobile-device), and renews its access while that sign-in lasts. It needs session profiles on one IAM Identity Center portal. Its risk: [The mobile sign-in](#your-credentials-the-role-the-mobile-sign-in).

**The instances' role** is set up once, by whoever deploys the cactus role. They add `--remote PROFILE=ROLE` (default role `CactusRemoteHost`; in a setup file `remote: my-sandbox=CactusRemoteHost`). Cactus deploys that role, then the cactus roles that trust it. With an existing role's ARN instead, cactus deploys nothing for the instances and only makes the cactus roles trust it. Then set `remote.credentials: role`. With `auth: bedrock`, its `agent_profile` still goes as your temporary credentials and ends with them: the plan says so.

```bash
cactus setup -p dev=poweruser --remote my-sandbox=CactusRemoteHost
# cactus roles deployed before: deploys the role, then asks before updating each stack's or StackSet's trust
cactus setup remote --remote my-sandbox=CactusRemoteHost --roles-in <profile>
```

*Check with your organisation first:* if the instances' account is outside your organisation, the sessions assume your organisation's cactus roles from outside it. Audits readily spot that. Do it only where your guidelines allow, at your own responsibility. A resource control policy (RCP) can rule it out.

## Starting a remote session

*New session*, *Where it runs: A remote instance*, a *Task*, *Check what is sent*, *Start*. Or:

```bash
cactus start --remote --task "Fix the failing tests in api/" ~/proj -p dev=poweruser
```

![cactus start --remote: what is sent, then the instance starting](images/remote-start-terminal.png)

A running local session can move with *Continue on a remote instance…* in its details (`--continue`): the agent resumes the same conversation remotely. Only the workspace's latest session can move, and it stops only once the plan's checks pass and you confirm.

| Your setting | What the instance runs |
|---|---|
| Claude Code or Codex | Its CLI, with the model and effort of `models:` |
| Cursor or Kiro, no agent | Their own CLI, with an API key in `~/.cactus/cursor-api-key` or `~/.cactus/kiro-api-key` (Kiro: Pro plans). Experimental: cactus does not see its tool calls, so `allowed_tools` cannot apply |

**Your folder** goes as it is, uncommitted changes included, as files only: git's data stays out of the agent's reach, your history and remotes on your computer. Left out, and listed first: what `.gitignore` excludes, caches, likely secrets (`.env`, keys, `*.tfstate`...), files over 50 MB.

**What the agent may do** (`remote.agent_permissions`), since nobody is at a terminal:

| Setting | File edits | Other tool calls (commands, fetches, MCP) |
|---|---|---|
| `ask` (default with Telegram) | Allowed, except those below: asked | Asked in the chat: *Allow*, *Always* or *Deny*. No answer in 15 minutes: denied |
| `edits` (default without Telegram) | Allowed | Refused. Not with Codex, which would run every command unasked: without Telegram, Codex needs `all` |
| `all` | Allowed | Allowed |

**\*Always\* allows the tool, not the call:** one *Always* on a shell command allows every shell command for the rest of the session.

**`ask` still asks before an edit** outside the folder, to `.claude`, `.codex`, `.git`, `.mcp.json`, `.vscode` or `.devcontainer` (what they set could run commands later, outside any tool call), through a symbolic link in the folder, with `..` in its path, or whose target cannot be told. Such an edit gets *Allow* or *Deny*, never *Always*.

Reading files and `cactus-perm` are never asked. `ask` needs Claude Code or Codex. The container, session policy, egress allowlist and `allowed_tools` stay the limits.

## Following it on Telegram

Each session has its own chat, with a [session bot](telegram.md#session-bots-made-for-you). The agent's reply arrives at each turn's end, links defanged and credentials masked; reply with the next instruction. With `channel.voice`, a voice message is transcribed on the instance and the text comes back to you; `/y` sends it. Times are your computer's.

<img src="images/session-chat-android.png" alt="A remote session's chat: the agent's reply, a tool-call request, and Allow / Always / Deny buttons" width="360">

| Command | What it does |
|---|---|
| `/status` | What the session is doing |
| `/stop` | End the session |
| `/revoke` | Take its AWS credentials away for good, and log out the mobile sign-in |
| `/signin` | Where to sign in on your mobile device |
| `/approve r<n> [code]`, `/deny r<n>` | Answer permission request `r<n>` |
| `/allow t<n>`, `/always t<n>`, `/deny t<n>` | Answer tool call `t<n>`; its buttons do the same |

**Permission requests:** one with no warning, whose checks (`analysis.auto_minutes`) found nothing, is low risk and approved with its button. Any other is high risk and needs a code from your authenticator app (`channel.totp`): reply to the request with it, or `/approve r1 123456`. The code approves only that request. Any message carrying a code is deleted.

- **With `auto_minutes: 0`** (the default) the checks are off, so every AWS request is high risk.
- **Without an authenticator**, a high-risk request cannot be approved from your phone: deny it there, or answer it back at your computer.
- **Five wrong codes** and the session takes no more. A missing code, or one already used in its 30 seconds, does not count: wait for the next one.
- **Too long to show in full,** or with a part masked as a credential, a request or tool call can only be denied from the phone: answer it at your computer, or let the agent ask for less. A request's reason and expected calls come last, cut to 300 characters each.

## When it ends, and bringing the work back

A session ends `remote.idle_minutes` (15) after the agent's last turn with no reply, at `remote.max_hours` (8, held at every boot), or with `/stop`. The instance commits the work, deletes every secret, tells you, and stops.

### Bringing the work back

In *Sessions*, under *Remote*:

| The session | Its button | What happens |
|---|---|---|
| Running | *Stop and bring back* | The agent stops, the work comes back, the instance stops |
| Ended | *Bring back* | The instance starts, the work comes back, it stops |
| Brought back | *Apply*, *Terminate* | The changes go into your folder; instance and disk are deleted |

On a terminal, `cactus stop <id>` does it all, asking first (`--discard` drops the work). So does `cactus stop ~/proj`, unless a local session runs there: that one stops, and the remote one's command is printed. Declining to stop a running session leaves it running as before. Until the work is back cactus reminds you, and *Terminate* on a session not brought back asks first and offers to bring it back. If you changed the same files meanwhile, or the result would put a directory where a file was never sent (`.env`, a link), the changes go to `proj.cactus-<id>` instead. The records come back too, for `cactus scan`.

## Security

### What the instance holds

| Where | What | Until |
|---|---|---|
| Memory | Your temporary credentials or mobile sign-in, git tokens, an editor CLI's API key, the session bot's token (never your cactus bot's), the pairing, the authenticator seed | The session's end; the bot's token dies once the work is back |
| Disk, encrypted with your key | The agent's login | The session's end |
| Disk, encrypted with your key | Your folder, the session's records | Terminate |
| User data, readable by whoever may describe the instance | The session's public SSH key, the setup script | Terminate |

### Who can do what in the AWS account

| What | Who |
|---|---|
| Log in, run a command | Only your computer, with the session's SSH key: no Systems Manager or other way in |
| Open a tunnel to its SSH port | Whoever may use EC2 Instance Connect: useless without the key |
| Read its disk or a snapshot | Only you (your KMS key), but see [spot](#the-disk-key) |
| Start it again, maybe with other user data | Only you, and EC2's Spot service after an interruption |
| Stop or terminate it, delete its key | Whoever the account allows, so someone can end the costs if you are cut off. Neither reads anything |

- **A session profile in the instances' account,** in a local session too, is denied EC2, EC2 Instance Connect, KMS and CloudFront on what carries the `cactus:remote` tag, changes to that tag, the companion's bucket and stack, and passing the instances' role: the agent cannot touch its host, key or companion.
- **A shared account:** an administrator can add a service control policy that denies EC2 Instance Connect on `cactus:remote` to everyone but you. Leave stop and terminate allowed, so others can still end the costs.

### The disk key

`remote.disk_key: cactus` (default) gives each session a KMS key of its own, deleted with its instance; *Keep a disk key* makes one, `alias/cactus-remote/<your user>`, for every session.

- **Only you use it:** your role; with a permission set, only your own user of it. The account may only read it and schedule its deletion.
- **Spot weakens it:** EC2's Spot service must use the key to restart an interrupted instance. The key cannot limit that to one instance. So anyone the account lets run spot instances could have EC2 read the disk. On demand (`remote.spot: false`), only you can.
- **Other keys:** a key ARN or alias, or `account`: the default EBS key, which anyone allowed EBS there can use.

### A public subnet

`remote.public_subnet: true` accepts a subnet that goes out through an internet gateway. The instance gets a public IPv4 address; its security group and firewall still let in only SSH from the endpoint.

- **One barrier less:** behind a NAT, the internet cannot reach the instance whatever its security group says. Here, anyone allowed to change the group could open it; the firewall and the SSH key still stand.
- **A new address at every start:** a policy or alert limited to known addresses cannot name it.
- **Your organisation's checks:** a service control policy may refuse public addresses, and posture tools flag them.
- **Cost:** a public IPv4 address is billed by the hour while the instance runs, far less than a NAT gateway.

### Your credentials, the role, the mobile sign-in

- **`user`:** your credentials sit in the instance's memory, out of the container, until they end. Whoever got into the instance could use them with your own permissions.
- **`role`:** nothing of yours leaves your computer. But anyone allowed to launch an instance with that role (`ec2:RunInstances`, `iam:PassRole`) could assume the cactus roles trusting it, as any user: keep that account to cactus. The report marks such a session's user as stated until CloudTrail shows who launched the instance.
- **The mobile sign-in,** like the AWS CLI's, reaches every account and role you have in that Identity Center, and the instance holds it while it lasts: that is why it is off by default.

### Telegram

Bot chats are not end-to-end encrypted, and Telegram keeps them: if the work must not leave the company, set `channel.agent_replies: false`. Cactus never asks in the chat for a password or sign-in code: [the anti-phishing rule](telegram.md#one-rule-against-phishing).

### What remains

- **Your identity's administrators** (Identity Center, or the account's IAM) can sign in as you.
- **The instance's software** comes unpinned from Debian, npm and PyPI at first boot.
- **The records brought back** are as trustworthy as the instance.
- **The companion's page** could be altered, between cactus's check and its opening, by whoever can change its bucket or distribution in your account (not the agent's sessions), or by Telegram, whose script it loads.

## What stays in the account

**Clean up** (*Settings › Remote*, *Sessions › Remote*, or `cactus setup remote --cleanup`) lists what cactus keeps in the current profile's account and region, with its cost, and removes what no session needs; what it could not remove is kept for the next run. It never terminates an instance whose work is not back, that another computer started, or whose spot request it could not cancel, nor deletes a key a disk uses. A start killed on your computer (a closed Web UI, a crash) is marked failed by the next start, Clean up or *Sessions › Remote*, freeing what it held. After the last session, cactus says what remains.

| What | Cost | Removed by |
|---|---|---|
| The instance (each start) | Its spot or on-demand hourly price while it runs | Terminate (cancel its spot request first) |
| Its disk | While it exists | Terminate |
| A session's disk key | About 1 USD a month, by the hour | Terminate: deleted after 7 days, free while waiting |
| Kept disk key `alias/cactus-remote/<you>` (Set up) | About 1 USD a month | Clean up, once no disk uses it |
| Security group `cactus-remote-<vpc>`, endpoint and its group `cactus-remote-eice-<vpc>` (first start in a VPC) | None (traffic between zones aside) | Clean up |
| A rule on your own endpoint's group | None | Terminate, if no other session needs it |
| Cactus's network (Set up) | None | Clean up |
| Its NAT gateway and Elastic IP | By the hour and by the GB | When no session needs it; if kept, Clean up |
| A public IPv4 address (public subnet) | By the hour | Released when the instance stops |
| Cactus's image (Set up) | Its snapshot, by the GB-month | Clean up |
| The companion's page: S3 and CloudFront (Set up or pairing) | Cents a month | Clean up |
| Stack `cactus-remote`, the instances' role | None | Delete the stack |

Prices: AWS pricing pages.

**If you lose access to the account,** someone else there ends the costs: cancel the spot request, then terminate the instance (both tagged `cactus:remote`; the request would otherwise start a new one), and schedule the key's deletion. The work not brought back is lost.

## When something goes wrong

| Message | What it means |
|---|---|
| *the instance still has another way in (…): nothing was sent* | Something else would let someone in. Nothing was sent: `cactus stop --discard <id>`. |
| *needs the AWS CLI v2, 2.12 or later* | Update the AWS CLI. |
| *… lets in more than SSH from …*, *… needs one inbound rule: TCP 22 from …* | `remote.security_group` must let in only SSH from the endpoint's group. Leave it empty and cactus makes one. |
| Bring back: `Client.InvalidKMSKey` | The disk key is disabled, being deleted, or not yours. |
| Bring back: *stopped by EC2 (a spot interruption)* | Only EC2 starts it again, when capacity returns: bring it back then, or *Terminate* and lose the work. |
| *edits cannot hold Codex to file edits* | Set `remote.agent_permissions` to `ask` (with Telegram) or `all`. |
| The endpoint cannot be made | One per VPC, five per account and region: reuse or free one. |
| Clean up: *still in use* | Something is still terminating: retry in a few minutes. |

Telegram's messages: [Telegram](telegram.md#when-something-goes-wrong).

## Permissions your profile needs

In the account of `remote.profile`:

| Service | Actions |
|---|---|
| EC2, sessions | `RunInstances`, `CreateTags`, `DescribeInstances`, `DescribeInstanceTypes`, `DescribeImages`, `DescribeInstanceAttribute`, `StartInstances`, `TerminateInstances`, `CancelSpotInstanceRequests`, `DescribeSubnets`, `DescribeRouteTables`, `DescribeSecurityGroups`, `CreateSecurityGroup`, `AuthorizeSecurityGroupIngress`, `AuthorizeSecurityGroupEgress`, `RevokeSecurityGroupEgress` |
| EC2, Clean up | `DescribeVolumes`, `DeleteSecurityGroup`, `RevokeSecurityGroupIngress`, `DeleteInstanceConnectEndpoint` |
| EC2, Set up's network | `DescribeInstanceTypeOfferings`, `CreateVpc`, `CreateInternetGateway`, `AttachInternetGateway`, `CreateSubnet`, `CreateRouteTable`, `CreateRoute`, `ReplaceRoute`, `DeleteRoute`, `AssociateRouteTable`, `DescribeNatGateways`, `CreateNatGateway`, `DeleteNatGateway`, `AllocateAddress`, `ReleaseAddress`; to remove it: `DisassociateRouteTable`, `DeleteSubnet`, `DeleteRouteTable`, `DetachInternetGateway`, `DeleteInternetGateway`, `DeleteVpc` |
| EC2, Set up's image | `CreateImage`, `DeregisterImage`, `DeleteSnapshot` |
| EC2 Instance Connect Endpoint | `ec2:CreateInstanceConnectEndpoint`, `ec2:CreateNetworkInterface`, `ec2:DescribeInstanceConnectEndpoints`, `ec2-instance-connect:OpenTunnel` (limit it to port 22 with `ec2-instance-connect:remotePort`); the account's first endpoint: `iam:CreateServiceLinkedRole` |
| KMS | `CreateKey`, `TagResource`, `CreateAlias` (a kept key), `DescribeKey`; Clean up: `DeleteAlias`. The key's own policy gives you the rest |
| SSM | `ssm:GetParameter` on Debian's public image parameter (read only) |
| CloudTrail | `LookupEvents`, for the report of a `role` session |
| The role way | `cloudformation:DescribeStacks`, `iam:PassRole` on the instances' role |

## How it works

The whole cactus host moves to the instance, reached only by SSH through the endpoint. Details, and why no Systems Manager: [How remote sessions work](design/remote.md).
