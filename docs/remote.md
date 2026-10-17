# Remote sessions

*Experimental.* A remote session runs on an EC2 instance, so the agent keeps working while your computer is off. You follow it on your mobile device, in Telegram: its replies, your next instruction, its permission requests. Back at your computer, you bring its work into your folder.

*Before using it for work:* your folder and AWS access can go to another AWS account that you configure, maybe in another region or country, and the AWS calls then come from there. Check that this fits your organisation's guidelines and internal standards. Cactus is provided as is: its use within those rules is up to you, and its authors take no responsibility for its misuse.

**In short:** set `remote.profile` (and a subnet, or let *Set up* make a network), pair [Telegram](telegram.md) to follow the session on your phone, then *New session* › *A remote instance* with a task. The agent works alone on the instance; you answer its questions in a chat; when it is done you *Bring back* its work into your folder. The rest of this page is the detail behind those steps.

## Setting it up

![Settings › Remote: the account, the subnet, the mobile sign-in, and Set up / Clean up](images/settings-remote.png)

In the Web UI's Settings, section *Remote*, or in the config:

```yaml
remote:
  profile: my-sandbox                    # the account that runs the instances: best, one only you can reach
  subnet: subnet-0123456789abcdef0       # yours, with a way out to the internet; or leave it out and Set up
```

- **The account:** best a personal sandbox account, so that nobody else can act on your instances, provided your organisation allows its code and credentials there (see above).
- **The subnet:** yours, or a network of cactus's that [Set up](#set-up) makes. In yours, the instance gets a private address only and reaches the internet through the subnet's NAT gateway; a subnet whose default route goes to an internet gateway is refused, unless you allow it ([a public subnet](#a-public-subnet)). The session's AWS calls (CloudTrail's source address) and its other traffic come from that NAT gateway's public address, an AWS address of the subnet's region: monitoring, or a policy limited to your company's addresses, may flag or refuse them, unlike the same calls from your computer.
- **The instance:** a spot `t3.large` running Debian by default (`instance_type`, `spot`).
- **On this computer:** the AWS CLI v2, version 2.12 or later.

At the first start, cactus makes what it needs and keeps it for later sessions: a security group and the VPC's EC2 Instance Connect Endpoint (through which your computer reaches the instance), both free. Each session also gets a KMS key for its disk that only you may use, deleted with its instance. They are listed, with their costs, in [what stays in the account](#what-stays-in-the-account).

**The endpoint** takes a few minutes to make, once: it costs nothing, so it stays for the next sessions. A VPC that has one already keeps its own, which cactus uses: when its security group does not let SSH out to the instances, cactus adds that one rule for the session and removes it when the instance is terminated.

For the agent's replies on your mobile device, pair Telegram: [Telegram](telegram.md).

### Set up

*Settings › Remote*, *The remote account › Set up…* (or `cactus setup remote --prepare`) makes once, before any start, what remote sessions need in the account of `remote.profile`. It shows what it will make, and makes nothing until you confirm. *Clean up…*, beside it, lists what is there and removes it.

| What | Cost | By default |
|---|---|---|
| The security group and the VPC's EC2 Instance Connect Endpoint | None | Made, kept |
| A network of cactus's (a VPC, an internet gateway, a subnet): public, the instance getting a public address while it runs; or private, the instance going out through a NAT gateway | None | Not made: only from *Advanced* (`--network public\|private`); once made, kept, and its subnet and `remote.public_subnet` written to your settings |
| The NAT gateway of a private network | By the hour, and by the GB it carries, with its Elastic IP | Not kept: made at each start, deleted once the session's work is back (or its instance terminated) and no other session needs it |
| A disk key | About 1 USD a month | Not kept: each session gets its own, scheduled for deletion with its instance |
| An image (AMI) with Docker, the Dev Containers CLI and the tools images already in it | Its snapshot, by the GB-month | Not built: each instance installs them at its start, some minutes |
| The companion's page (for `remote.mobile_signin`): a private S3 bucket behind CloudFront | Cents a month at most | Hosted when the mobile sign-in is on; kept. Pairing the companion hosts it too |

The image's tools images are those of the agents and `tools` of your settings, preselected in the window and editable. It holds nothing of yours: no folder, credential, key or login; each session's instance still gets its own SSH key, its checks, the folder and the secrets when it starts. A session whose agent or tools the image does not have, or a newer cactus whose tools image changed, builds it at the start as without an image (the plan says so): *Set up* builds the image again. [Clean up](#what-stays-in-the-account) removes all of it.

### A public subnet

Without a NAT gateway, `remote.public_subnet: true` (Settings › Remote; off by default) accepts a subnet whose way out is an internet gateway. The instance then gets a public IPv4 address, which it needs to go out, but nothing comes in from the internet: its security group still lets in only SSH from the VPC's EC2 Instance Connect Endpoint (cactus refuses a group with any other inbound rule), and the instance's own firewall, set again at every boot, takes SSH only from the endpoint's subnet. Before you turn it on:

- **One barrier less.** Behind a NAT gateway nothing on the internet can reach the instance, whatever its security group says. With a public address, the security group is what keeps the internet out: anyone allowed to change it in that account could open it. The firewall still keeps SSH to the endpoint, and SSH takes only your session's key, but it is one more reason to keep the account to yourself.
- **A new address at every start.** The session's AWS calls (CloudTrail's source address) come from the instance's own public address, a different one each time it starts: a policy or an alert limited to known addresses cannot name it, as it can a NAT gateway's.
- **Your organisation's checks.** A service control policy may refuse instances with a public address, and security posture tools commonly flag them.
- **Cost.** A public IPv4 address is billed by the hour, far less than a NAT gateway: see the Amazon VPC pricing page.

## The session's AWS credentials

There are two ways, `remote.credentials` (Settings › Remote): the instance uses your own temporary credentials, with nothing to set up, until your profiles' session ends; or a role of its own, trusted by the cactus role of each account, set up once, for as long as the session.

| | `user` (default): yours | `role`: the instances' role |
|---|---|---|
| What the instance uses | Your temporary credentials of each session profile, sent to its memory | Its own role, which the cactus role of each account trusts |
| How long | Until your profiles' session ends (a permission set: 1 to 12 hours), or longer with a sign-in on your mobile device | As long as the session |
| Setup | None | Once per account |

**Yours.** Your SSO login never leaves your computer, and an IAM user's keys go as a session token. When they end, the agent goes on without AWS, or the session ends (`remote.end_with_credentials`).

**Renewed from your mobile device** (`remote.mobile_signin`, with yours): off by default. The safer way, for your own sessions, is to sign in (`aws sso login`) before starting one: its credentials then last your permission set's session duration, and if that is too short for your work, your administrator can make it longer in IAM Identity Center (up to 12 hours).

You can still sign in from your mobile device before they end. About 20 minutes before, the session asks in its chat, and you tap its *Sign in* button in your cactus chat. It opens the companion, your cactus bot's Mini App, paired with your computer, where you sign in to your AWS access portal as usual; you send its reply back in the chat, sealed so that only this session can read it. The session then renews its access by itself while that sign-in lasts, and logs it out at its end. It needs the companion set up ([Telegram › the companion](telegram.md#the-companion-signing-in-on-your-mobile-device)) and session profiles that sign in with IAM Identity Center, all on one portal. Why it is off by default: like the AWS CLI's, that sign-in reaches every account and role you have in that Identity Center, and the instance holds it while it lasts.

**The instances' role** is set up once, by whoever deploys the cactus role:

- **While deploying it:** add `--remote PROFILE=ROLE`, the profile of the instances' account and the name of their role (default `CactusRemoteHost`). Cactus deploys that role there first, then the cactus role trusting it:

  ```bash
  cactus setup -p dev=poweruser --remote my-sandbox=CactusRemoteHost
  ```

  In a setup file: `remote: my-sandbox=CactusRemoteHost`. When the role exists already, `--remote` also takes its ARN.
- **For cactus roles deployed before:** `cactus setup remote --remote PROFILE=ROLE --roles-in <profile>` deploys the instances' role, finds the cactus roles that profile deployed (stacks and StackSets), and asks before updating each one's trust.

*Check with your organisation first:* from an account outside it (a personal one, say), the sessions assume the cactus roles from another organisation, which its audits readily spot. Set it up only where its guidelines allow it, at your own responsibility. An organisation can rule this out with a resource control policy (RCP) that blocks access from other organisations.

Then set `remote.credentials: role`. The trust admits only sessions named `session-*` that carry a source identity; the session policy still applies, within the role's ceiling. Anyone allowed to launch an instance with that role in the instances' account (`ec2:RunInstances` and `iam:PassRole` on it) could assume the cactus roles that trust it, as any user: keep that account to cactus and to the people who may.

## Starting one

In the Web UI: *New session*, *Where it runs: A remote instance*, the agent's first instruction in *Task*, *Check what is sent*, then *Start*. On a terminal:

```bash
cactus start --remote --task "Fix the failing tests in api/" ~/proj -p dev=poweruser
```

Cactus shows what it will send and how the session runs, then starts the instance:

![cactus start --remote: what is sent, then the instance starting](images/remote-start-terminal.png)

**Which agent runs:**

| Your setting | What the instance runs |
|---|---|
| Claude Code or Codex as the agent | Its CLI |
| Cursor or Kiro, with no agent (their own AI) | Their own CLI, with an API key in `~/.cactus/cursor-api-key` or `~/.cactus/kiro-api-key` (Kiro: Pro plans). Experimental: cactus does not see its tool calls, so `allowed_tools` cannot apply. |

The model and effort each one starts with are set in `models:` (Settings, section *Agent, editor and the container*).

**Your folder** goes as it is, uncommitted changes included, a git repository or not. On the instance it is files only, with no `.git`: git's data stays beside it, out of the agent's reach, and the agent is told its changes come back as files (your history, branches and remotes stay on your computer). Left out, and listed before the start: what `.gitignore` excludes, caches, files that look like secrets (`.env`, keys, `*.tfstate`...), files over 50 MB.

**What the agent may do** (`remote.agent_permissions`): nobody is at a terminal to answer its prompts, so:

| Setting | File edits | Any other tool call (a command, a web fetch, an MCP tool) |
|---|---|---|
| `ask` (default with Telegram set up) | Without asking | Asked on your mobile device: *Allow*, *Always* (this tool, every call of it, for example every command, for the rest of the session) or *Deny*. Without an answer in 15 minutes, denied, and the agent goes on without it |
| `edits` (default without Telegram) | Without asking | Refused |
| `all` | Without asking | Without asking |

Reading files and `cactus-perm`, which asks you for AWS access, never need an answer. `ask` works with Claude Code and Codex; Cursor's and Kiro's own CLIs get `edits` (their default) or `all`. The container, the session policy, the egress allowlist and `allowed_tools` stay the limits whatever you allow.

**A session you are running** can carry on remotely: *Continue on a remote instance…* in its details (`--continue` on a terminal). It stops here, and the agent resumes the same conversation there.

## From your mobile device

Each remote session has a chat of its own, with a bot your cactus bot made for it ([session bots](telegram.md#session-bots-made-for-you)), so sessions running at the same time never mix. At the end of each turn the agent's reply comes to the chat, as text: links defanged, credentials masked, and the agent is told its replies go there. Reply to give it the next instruction. With `channel.voice`, a voice message works too: it is transcribed on the instance, the text comes back, and `/y` sends it. The times in the chat are your computer's time zone.

<img src="images/session-chat-android.png" alt="A remote session's chat: the agent's reply, a tool-call request, and Allow / Always / Deny buttons" width="360">

| Command | What it does |
|---|---|
| `/status` | What the session is doing |
| `/stop` | End the session |
| `/revoke` | Take its AWS credentials away, for good, and log out the mobile sign-in |
| `/signin` | Where to sign in on your mobile device (the *Sign in* button in your cactus chat) |
| `/approve r<n> [code]`, `/deny r<n>` | Answer a permission request (`r1`, `r2`... as the chat numbers them) |
| `/allow t<n>`, `/always t<n>`, `/deny t<n>` | Answer a tool call the agent asks to make (`ask`); the message's buttons do the same |

A permission request with no warning, whose checks (on with `analysis.auto_minutes`) found nothing, is approved with its button. Any other only with a code from your authenticator app (`channel.totp`): reply to the request's message with the code (or `/approve r1 123456`). The code approves the request you replied to and no other, and is deleted from the chat.

## When it ends, and bringing the work back

A session ends `remote.idle_minutes` (15) after the agent's last turn with no reply, at `remote.max_hours` (8, held at every boot), or with `/stop`. The instance then commits the folder, deletes everything secret, tells you, and stops.

To bring the work back, in Sessions, under *Remote*, each session offers the step its state calls for:

| The session | Its button | What happens |
|---|---|---|
| Running on its instance | *Stop and bring back* | The agent stops, its work and records come back, the instance stops |
| Ended (the instance stopped) | *Bring back* | The instance starts, its work and records come back, it stops again |
| Brought back | *Apply*, then *Terminate* | The changes go into your folder; the instance and its disk are deleted |

On a terminal, `cactus stop ~/proj` does it all, asking first (`--discard` drops the work). Until then cactus reminds you at every command. The changes go into your folder when you changed none of the same files since the start; otherwise they go to a new folder next to it (`proj.cactus-<id>`). The session's records come back too, so `cactus scan` reports on it. *Terminate* on a session not brought back asks first, and offers to bring it back.

## Security

### What the instance holds

| Where | What | Until |
|---|---|---|
| Memory | Your temporary credentials or your mobile sign-in, git tokens, an editor CLI's API key, the session bot's token (never your cactus bot's) | The session's end, or the instance's stop; the bot's token stops working once the work is back |
| Its disk, encrypted with your key | Your folder, the session's records, the agent's login | Terminate (`cactus stop` does it once the work is back) |
| Its user data, readable by whoever may describe the instance | The session's public SSH key, the setup script | Terminate |

### Who can do what

| What | Who | Why |
|---|---|---|
| Log in, run a command | Only your computer | SSH with a key made on your computer for the session. Debian's image has no Systems Manager agent, the first boot removes any other way in (an agent, EC2 Instance Connect's key lookup), and your computer checks before it sends anything. |
| Open a tunnel to its SSH port | Whoever the account allows EC2 Instance Connect | Without the key it leads nowhere |
| Read its disk or a snapshot, attach it elsewhere | Only you | Your KMS key: only you may use it |
| Start it again once stopped (for example with other user data) | Only you, and EC2's Spot service after an interruption | Starting it needs your key |
| Stop or terminate it, delete its key | Whoever the account allows | On purpose: if you are ever cut off, someone can still end the costs. Neither reads anything: stopping clears its memory, and without the key the disk cannot be read. |

**When a session profile is in the instances' account,** the agent works in the same account as its host. Its session policy then also denies every EC2 and KMS action on what carries the `cactus:remote` tag (the instance, its disk, the security groups, the endpoint, your disk key), so the agent cannot stop its host, open its security group, or delete your key.

**In a shared account,** an administrator can narrow the rest further, for example with a service control policy that denies everyone but you EC2 Instance Connect on what carries the `cactus:remote` tag. Leave stopping and terminating out, for the reason above.

### The disk key

`remote.disk_key: cactus` (default): each session gets a KMS key of its own, in the instances' account and region, scheduled for deletion when its instance is terminated. With *Keep a disk key* in [Set up](#set-up), one key, `alias/cactus-remote/<your user>`, serves every session instead.

- **Who may use it:** your role, matched by its ARN. In an IAM Identity Center permission set, only your own user of it: others signed in with the same permission set cannot. The match is by name, so it still works when Identity Center makes the permission set's role again.
- **The account** may only read it and schedule its deletion. Nobody but you can change who may use it.
- **Spot and the boundary:** to restart a spot instance after an interruption, EC2's Spot service must be able to use the key, and that access cannot be narrowed to one instance (a snapshot keeps the volume's encryption context). So with spot, a principal the account lets run spot instances could have EC2 read the disk. On demand (`remote.spot: false`) needs no such access: the key is then a boundary only you cross. Either way, the account's admins are kept out of everything else — direct use, creating a volume, an on-demand launch — so the rule stands: run the instances in an account only you control. The account can still snapshot the live volume, but the snapshot is unreadable without the key.
- **Another key:** `remote.disk_key: <key ARN or alias>`. `account` uses the account's default EBS key, which anyone allowed EBS there can use.

### If you lose access to the account

Someone else in the account ends the costs:

1. Cancel the spot request, then terminate the instance. A persistent spot request starts a new instance when its own is terminated. Both carry the tag `cactus:remote`.
2. Schedule the deletion of the disk key: there is no charge while it waits.
3. The security groups and the EC2 Instance Connect Endpoint cost nothing: delete them once no instance uses them.

The work not brought back is lost: only you could read it.

### What remains

- **Whoever administers your identity** (your IAM Identity Center, or the IAM of the account) can sign in as you, and then do what you can.
- **The instance's software** comes from Debian, npm and PyPI at its first boot, unpinned: the instance is as trustworthy as those sources.
- **The records brought back** are as trustworthy as the instance: their tamper checks prove nothing about it.
- **The companion's page** is hosted in your own `remote.profile` account (a private bucket behind CloudFront) and checked by your computer (SHA-256) before each button that opens it; only a principal that can change that distribution or bucket, or Telegram (whose script it loads), could alter it.

### Telegram

Bot chats are not end-to-end encrypted, and Telegram keeps them. If what the agent works on must not leave the company, set `channel.agent_replies: false`. Cactus never asks you in the chat for a password or a sign-in code: [Telegram › security](telegram.md#security-phishing-and-what-remains).

## What stays in the account

| What | Made | Cost | Removing it |
|---|---|---|---|
| The instance and its disk | At each start; until Terminate, `cactus stop` or `cactus stop --discard` | Its hourly price while it runs; its disk while it exists | Terminate (cancel its spot request first) |
| Security group `cactus-remote-<vpc>` | First start in a VPC | None | Clean up, once no instance uses it |
| EC2 Instance Connect Endpoint, its group `cactus-remote-eice-<vpc>` | First start in a VPC with none (an existing one is reused) | None | Clean up, once no instance uses it |
| A rule on your own endpoint's group (SSH out to the instances) | A start whose endpoint's group did not let SSH out | None | With the instance (Terminate), when no other session needs it |
| A session's disk key | Each start with `disk_key: cactus` and no kept key | About 1 USD a month, by the hour | With the instance (Terminate): its deletion is scheduled in 7 days, with no charge while it waits |
| Disk key `alias/cactus-remote/<you>` | Set up, *Keep a disk key* | About 1 USD a month | Clean up, once no disk uses it: its deletion is scheduled in 7 days |
| cactus's network (VPC, subnets, internet gateway) | Set up | None | Clean up, once no instance is in it |
| The NAT gateway of cactus's private network, its Elastic IP | Each start, or Set up when kept | By the hour, and by the GB | Once no session needs it; a kept one with Clean up |
| cactus's image (AMI) and its snapshot | Set up, *Build an image* | The snapshot, by the GB-month | Clean up |
| The companion's page (bucket, CloudFront) | Set up or pairing, with `remote.mobile_signin` | Cents a month at most | Clean up, once no open session may ask for a sign-in |
| Stack `cactus-remote` (the instances' role) | `cactus setup remote`, or `cactus setup --remote PROFILE=ROLE` | None | Delete the stack |

**Clean up** (*Settings › Remote*, the *Remote* group in Sessions, or `cactus setup remote --cleanup`) lists what cactus keeps in the account of `remote.profile` and its region, with what it costs, then removes what no session needs. It never terminates an instance whose work was not brought back, or one this computer did not start, and never schedules the deletion of the disk key while a disk uses it (a stopped instance of another computer of yours, say). The next session makes again what it needs: the endpoint takes a few minutes, the key a moment. After the last session in an account ends, cactus says what remains there.

## Permissions your profile needs

In the account of `remote.profile`:

- **EC2:**
  - `RunInstances`, `CreateTags`, `DescribeInstances`, `DescribeInstanceTypes`, `DescribeImages`, `DescribeInstanceAttribute` (the user data, checked before every restart);
  - `StartInstances`, `TerminateInstances`, `CancelSpotInstanceRequests`;
  - `DescribeSubnets`, `DescribeRouteTables`;
  - `DescribeSecurityGroups`, `CreateSecurityGroup`, `AuthorizeSecurityGroupIngress`, `AuthorizeSecurityGroupEgress`, `RevokeSecurityGroupEgress`;
  - Clean up only: `DescribeVolumes`, `DeleteSecurityGroup`, `RevokeSecurityGroupIngress`, `DeleteInstanceConnectEndpoint`;
  - Set up and cactus's network: `DescribeInstanceTypeOfferings`, `CreateVpc`, `CreateInternetGateway`, `AttachInternetGateway`, `CreateSubnet`, `CreateRouteTable`, `CreateRoute`, `ReplaceRoute`, `DeleteRoute`, `AssociateRouteTable`, `DescribeNatGateways`, `CreateNatGateway`, `DeleteNatGateway`, `AllocateAddress`, `ReleaseAddress`; the image: `CreateImage`, `DeregisterImage`, `DeleteSnapshot`; Clean up of the network: `DisassociateRouteTable`, `DeleteSubnet`, `DeleteRouteTable`, `DetachInternetGateway`, `DeleteInternetGateway`, `DeleteVpc`.
- **CloudTrail:** `LookupEvents`, for the report of a session with the instances' role (who launched its instance).
- **EC2 Instance Connect Endpoint:** `ec2:CreateInstanceConnectEndpoint`, `ec2:CreateNetworkInterface`, `ec2:DescribeInstanceConnectEndpoints`, `ec2-instance-connect:OpenTunnel` (it can be limited to port 22 with `ec2-instance-connect:remotePort`). The first endpoint of the account also needs `iam:CreateServiceLinkedRole`.
- **KMS:** `CreateKey`, `TagResource` (the key is tagged as it is made), `CreateAlias` (a kept key), `DescribeKey`; Clean up: `DeleteAlias` on the alias. The key's own policy gives you the rest on it, its deletion included.
- **The image:** `ssm:GetParameter` on the public parameter of Debian's images (Parameter Store, read only: nothing of Systems Manager runs on the instance).
- **The role way:** `cloudformation:DescribeStacks`, and `iam:PassRole` on the instances' role.

## Costs

| What | When |
|---|---|
| The instance | Its spot (or on-demand) hourly price while it runs |
| Its disk | While it exists |
| A disk key | About 1 USD a month, prorated by the hour: a session's own costs only while its instance exists |
| A NAT gateway (yours, or cactus's private network's), or the instance's public address in a public subnet | By the hour (the NAT also by the GB); cactus's NAT only while a session needs it, unless kept |
| cactus's image | Its snapshot, by the GB-month |
| The endpoint, the security groups | Nothing (traffic between availability zones aside) |

Prices: the AWS pricing pages for your region.

## When something goes wrong

| Message | What it means |
|---|---|
| *the instance still has another way in (…): nothing was sent* | Something the first boot could not remove (an agent, a key lookup, another key) would let someone else in. Nothing of yours was sent. Terminate it: `cactus stop --discard <id>`. |
| *needs the AWS CLI v2, 2.12 or later* | Update the AWS CLI on this computer. |
| *… lets in more than SSH from the VPC's EC2 Instance Connect Endpoint* | `remote.security_group` has other inbound rules: leave it empty, and cactus makes its own. |
| *… needs one inbound rule: TCP 22 from …* | `remote.security_group` must let in SSH from the endpoint's group, and nothing else. |
| Bring back fails with `Client.InvalidKMSKey` | The disk key is disabled, scheduled for deletion, or you are not its owner (another user, another role). |
| The endpoint cannot be made | A VPC takes one EC2 Instance Connect Endpoint, an account five per region: reuse the VPC's, or free one. |
| Clean up: *still in use* | An instance is still terminating, or the endpoint still deleting: Clean up again in a few minutes. |

How it works inside: [design/remote.md](design/remote.md).
