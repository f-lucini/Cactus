# Remote sessions

A remote session runs on an EC2 instance, so the agent keeps working while your computer is off. You follow it from your phone, on Telegram: its replies, your next instruction, its permission requests. Back at your computer, you bring its work into your folder.

## Setting it up

In the Web UI's Settings, section *Remote*, or in the config:

```yaml
remote:
  profile: my-sandbox                    # the account that runs the instances: best, one only you can reach
  subnet: subnet-0123456789abcdef0       # with a way out to the internet (a NAT gateway)
```

**Use an account only you can reach**, such as a personal sandbox account: see [who can reach the instance](#who-can-reach-the-instance).

Cactus creates no network: the instance goes in your subnet, with a private address only. It must reach the internet through the subnet's NAT gateway, for the agent's model, the packages and AWS. A subnet whose default route goes to an internet gateway is refused. The instance is a spot `t3.large` by default (`instance_type`, `spot`).

At the first start, cactus makes what it needs and keeps it for later sessions:
- the security group: out on HTTPS and HTTP; in, SSH from the endpoint only;
- the VPC's EC2 Instance Connect Endpoint: one per VPC, no charge, reused if the VPC has one;
- your disk key: a KMS key only you may use, about 1 USD a month.

The instance gets no role, except with the role way.

On this computer you need the AWS CLI v2, version 2.12 or later. Your profile needs the EC2, KMS and EC2 Instance Connect permissions to make and use these.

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

## Security, in short

- **The instance:** no public address. It lets in only SSH from the VPC's EC2 Instance Connect Endpoint, with a key only your computer has, and has no Systems Manager agent.
- **Its secrets:** the user way's credentials, the phone way's sign-in, git tokens, API keys and the bot token are in memory; the agent's login is on the encrypted disk. All are deleted at the end.
- **A profile of the instances' own account** may be used: its session policy then denies Systems Manager's ways to run anything (account-wide), Instance Connect, and every EC2 action on the instance and what belongs to it.
- **Telegram:** the connection is encrypted, but bot chats are not end-to-end, and Telegram keeps them. If what the agent works on must not leave the company, set `channel.agent_replies: false`.
- **Phishing:** cactus never asks you in the chat for a password or a sign-in code: [Telegram › security](telegram.md#security-phishing-and-what-remains).

### Who can reach the instance

While it runs, the instance holds what the session works with: your temporary credentials, or your sign-in from the phone, which reaches every account of that Identity Center. It also holds your folder and the agent's login. Cactus keeps it to you:

- **Only your computer's key opens it.** The instance is reached by SSH with a key made on your computer for that session, through the VPC's EC2 Instance Connect Endpoint. It runs Debian, whose image has no Systems Manager agent: unlike Ubuntu's, it cannot register even where the account attaches an instance profile to new instances. Its first boot also removes any agent or EC2 Instance Connect key lookup another image would bring. Your computer checks they are gone before it sends anything. Others allowed Session Manager or Instance Connect in the account can open a tunnel to it, but they cannot log in, run a command, or push a key that works.
- **Only you can use its disk's key.** The volume is encrypted with your own KMS key (`remote.disk_key: cactus`). Its policy lets your role, and within an IAM Identity Center permission set only your own user, use it, plus EC2's Spot service to restart an interrupted instance. Nobody else can attach the disk, read a snapshot of it, or start the stopped instance again (that needs the key), for example with other user data.
- **Who may manage the key** (`remote.disk_key_admins`):
  - `none` (default): only you.
  - `tagged`: you, and principals tagged `cactus:key-admin=true`, such as a break-glass role.
  - `account`: the account's administrators may change its policy or delete it, but not use it, so the key is never lost. Changing its policy to use it is recorded in CloudTrail.

  With `none`, if you lose access to the account, nobody can manage the key, not even the account's root user: the work not brought back is lost, and the key stays (about 1 USD a month) until AWS Support helps the account regain it.

What remains:
- **Stopping or terminating the instance:** anyone allowed EC2 in the account can do it. Its memory, with the secrets, is cleared, and nothing is read.
- **Rewriting the key's policy:** an administrator can do it only with `disk_key_admins: account` (or a tagged principal, with `tagged`), and CloudTrail records it.
- **A personal account** keeps everyone else out of all of this. In a shared account, an administrator can also add a service control policy that denies everyone but you EC2 and Instance Connect actions on what carries the `cactus:remote` tag.

## Costs

- **The instance:** its spot (or on-demand) hourly price while it runs, and its disk until it is terminated.
- **Your subnet's NAT gateway:** billed as usual, by you.

Prices: the AWS pricing pages for your region. How it works inside: [design/remote.md](design/remote.md).
