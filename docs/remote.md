# Remote sessions

A remote session runs on an EC2 instance, so the agent keeps working while your computer is off. You follow it from your phone (Telegram or Slack): its replies, your next instruction, its permission requests. Back at your computer, you bring its work into your folder.

## Setting it up

In the Web UI's Settings, section *Remote*, or in the config:

```yaml
remote:
  profile: my-sandbox                    # the account that runs the instances
  subnet: subnet-0123456789abcdef0       # private, with a NAT gateway
  instance_profile: SSMInstanceProfile   # any instance profile with AmazonSSMManagedInstanceCore
```

Nothing has to be deployed first. The security group is made at the first start, with no inbound rule. The instance is a spot `t3.large` by default (`instance_type`, `spot`). It never gets a public address: it is reached through Session Manager, and goes out through the subnet's NAT gateway.

`cactus setup remote` can deploy the three instead, in the account of `remote.profile`: an instance role limited to Session Manager, the security group, and a VPC with a private subnet. In that VPC, cactus runs a NAT gateway only while a remote instance exists.

On this computer you need the AWS CLI v2 and the [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html).

## Your phone

In Settings, section *Phone*:

1. **Pair.** Choose the service and paste your bot's token:
   - Telegram: a bot from @BotFather (`/newbot`);
   - Slack: an app of your workspace whose bot has the scopes `chat:write`, `im:read`, `im:history` (and `files:read` for voice messages).

   Then do what it says on your phone (open the bot's link, or send it the code). From then on, only you, in that conversation, are read. The token is kept in `~/.cactus/channel/`, never in the config.
2. **Authenticator** (optional, recommended): *Set it up* shows a key for your authenticator app (Microsoft Authenticator, Google Authenticator, 1Password...), kept once the app's code matches. Then turn on `channel.totp`.
3. Set `channel.type`, and save.

On a terminal: `cactus channel setup [--type slack] [--totp]`, `cactus channel test`. Without remote sessions, the phone gets your local sessions' notifications (`channel.notify`).

## Starting one

In the Web UI: *New session*, *Where it runs: A remote instance*, the agent's first instruction in *Task*, *Check what is sent*, then *Start*. On a terminal:

```bash
cactus start --remote --task "Fix the failing tests in api/" ~/proj -p dev=poweruser
```

It takes every option `cactus start` takes, and works whatever your editor: the agent runs from its CLI (Claude Code, or Codex), the one of your `agent:` setting with Cursor or Kiro.

- **Your folder** goes as it is, uncommitted changes included, a git repository or not: git's data for it is kept outside it (`~/.cactus/remote/shadow/`). Left out, and listed before the start: what `.gitignore` excludes, caches (`node_modules`, `.venv`...), files that look like secrets (`.env`, keys, `*.tfstate`...), files over 50 MB.
- **What the agent may do without asking** (`remote.agent_permissions`): `edits` (default: file edits and `cactus-perm`) or `all` (every tool). The session policy, the egress allowlist and `allowed_tools` stay the limits.
- **A session you are running** can carry on remotely: *Continue on a remote instance…* in its details (`--continue` on a terminal). It stops here, and the agent resumes the same conversation there.

## From your phone

At the end of each turn the agent's reply comes to the chat, as text (links defanged, credentials masked; the agent is told its replies go there). Reply to give it the next instruction. With `channel.voice`, a voice message works too: it is transcribed on the instance, the text comes back, and `/y` sends it.

| | |
|---|---|
| `/status` | What the session is doing |
| `/stop` | End the session |
| `/revoke` | Take its AWS credentials away |
| `/approve <request> [code]`, `/deny <request>` | Answer a permission request |

A low-risk request (no warning, and the checks, on with `analysis.auto_minutes`, found nothing) is approved with a button (Telegram) or `/approve`. Any other only with `/approve <request> <code>` from your authenticator (`channel.totp`).

## When it ends

`remote.idle_minutes` (15) after the agent's last turn with no reply from you, at `remote.max_hours` (8), or with `/stop`. If its AWS credentials end before (a permission set's session duration, 1 to 12 hours), the agent goes on without AWS; with `remote.end_with_credentials` the session ends then. At the end, the instance commits the folder, deletes everything secret, tells you, and stops.

## Bringing the work back

In Sessions, under *Remote*: *Bring back*, then *Apply*. On a terminal: `cactus stop ~/proj` (`--discard`: terminate without bringing anything back). Until then, cactus reminds you at every command.

The changes are applied to your folder when you changed none of the same files since the start; otherwise they go to a new folder next to it (`proj.cactus-<id>`). The session's records come back too, so `cactus scan` reports on it. The instance is then terminated.

## Security, in short

- **The instance:** an account of its own, no trust between accounts. No public address, no open port: the computer reaches it over SSH inside Session Manager, with a key valid for 60 seconds.
- **What it gets:** the session's temporary credentials only (your SSO login stays here; an IAM user's keys become a session token), the agent's login, git tokens, the bot token. All kept in memory, and deleted at the end.
- **A profile of the instances' own account** may be used: its session policy then denies every way into the instance (Systems Manager, SSH, snapshots of its disk).
- **The messaging service:** the connection is encrypted, but bot chats are not end-to-end, and the service keeps them. If what the agent works on must not leave the company, set `channel.agent_replies: false`.

**Optional, `remote.renew`** (off; IAM Identity Center profiles, with the authenticator): in the credentials' last hour, `/renew <code>` answers with an AWS sign-in link and a code. Open it, check the code, sign in. Open such a link only right after your own `/renew`: the page is AWS's own, so its address proves nothing.

## Costs

The instance's spot (or on-demand) hourly price while it runs, its disk until it is terminated, and in the VPC `cactus setup remote` makes, the NAT gateway by the hour while a remote instance exists. Prices: the AWS pricing pages for your region.

How it works inside: [design/remote.md](design/remote.md).
