# Remote sessions and your phone

A remote session runs on an EC2 instance, so the agent keeps working while your computer is off. You give it a task when you start it. From your phone you read its replies, send it the next instruction and answer its permission requests. When you are back, one command brings its work into your folder.

Each half works on its own. Without a phone channel, a remote session works on its task alone and stops when it is done. Without remote sessions, the channel sends your local sessions' notifications to your phone.

## What you need

- **An AWS account for the instances**, normally a sandbox account of its own, not one the sessions work on. Its profile on your computer is `remote.profile`. Nothing is deployed in the session's accounts, and no account trusts another.
- **The AWS CLI v2 and the [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)** on your computer. Cactus reaches the instance only through Session Manager.
- **Claude Code or Codex**, signed in on this computer once (or `auth: bedrock`). A remote session runs the agent from its CLI, with no editor.
- **For the phone:** a messaging service and a bot of your own. Telegram is the one supported for now, and it needs no company workspace; the channel is written so that others (Slack) can be added.

## Setting it up

1. In the config, or in the Web UI's Settings (sections 7, *Remote sessions*, and 8, *Notifications and phone*):

   ```yaml
   remote:
     profile: my-sandbox        # the account that runs the instances
   channel:
     type: telegram
     totp: true                 # optional: high-risk approvals need a code from an authenticator app
   ```

2. Deploy what the instances need, once per account and region:

   ```bash
   cactus remote setup
   ```

   It creates an instance role that can only register with Systems Manager, a security group with no inbound rule, and the network. **An instance never has a public address**:

   | `remote.subnet` | Network |
   |---|---|
   | Empty (default) | Cactus makes a VPC with a private subnet for the instances, and a small public subnet for a NAT gateway only. A NAT gateway is billed by the hour whether it is used or not, so cactus creates it when a remote session starts and deletes it when no remote instance is left (at `fetch` or `destroy`). |
   | A private subnet of yours | Used as it is. It must have a way out to the internet through its own NAT gateway; a subnet whose default route goes to an internet gateway (a public one) is refused. |

3. Pair your phone, in the Web UI's Settings (section 8, *Notifications and phone*), or on a terminal:

   ```bash
   cactus channel setup --totp
   ```

   1. In Telegram, ask @BotFather for a new bot (`/newbot`), and give its token to *Pair* (or paste it in the terminal). The token is kept in `~/.cactus/channel/` and never in the config file, and never shown again.
   2. Open the link it gives and tap *Start*. From then on, only your account in that private chat is listened to.
   3. The authenticator app (Microsoft Authenticator, Google Authenticator, 1Password...): *Set it up* (or `--totp`) shows a key; add an account in the app with that key (or scan the QR code, shown when `qrencode` is installed), and type the code the app shows. The key is kept only once a code matches it. Then turn on `channel.totp`.

   *Send a test message* (or `cactus channel test`) checks it all.

## Starting a remote session

In the Web UI: *New session*, *Where it runs: A remote instance*, the agent's first instruction in *Task*, then *Check what is sent* and *Start on the remote instance*. The session appears under *Remote* in Sessions, with what its instance is doing. On a terminal:

```bash
cactus start --remote --task "Fix the failing tests in api/, then open a summary in NOTES.md" ~/proj -p dev=poweruser
```

It takes every option `cactus start` takes: profiles and policies, egress, budget, git tokens. `--task-file PATH` reads a longer instruction from a file. Before anything leaves your computer, Cactus shows:

- the instance, the agent, and what the agent may do without asking (`remote.agent_permissions`);
- the profiles and their policies;
- what it will send from your folder, and what it leaves out.

It asks once to confirm. It then starts the instance, installs Docker and the Dev Containers CLI, builds the tools image, starts the session and gives the agent its task. This takes several minutes the first time. Once it says *running*, you can close your computer.

The agent works inside the same container a local session has: the same session policies, permission requests, egress allowlist, chat journal, monitoring and budget. `remote.agent_permissions` sets what it does without asking:

| Value | What the agent may do without asking |
|---|---|
| `edits` (default) | Edit files and use `cactus-perm`. Other tools only where its own settings allow them. |
| `all` | Every tool. The session policy, the egress allowlist and `allowed_tools` stay the limits. |

Codex always runs with full access inside the container, as in a local session.

### A session you are running: carry it on remotely

In Sessions, open a session and choose *Continue on a remote instance…*, with the agent's next instruction. On a terminal, `cactus start --remote --continue --task "..." ~/proj`. The session stops here if it runs, a remote one starts with its options and its folder, and the agent resumes the same conversation there: its transcript goes with it, and the first turn picks it up with your instruction.

### When the profiles are in the instances' account

A session may use a profile of the account that runs the instances, even `remote.profile` itself. Then whatever its policy allows there, the session policy of those profiles also denies every way into the session's instance: commands and sessions through Systems Manager, SSH keys through Instance Connect, snapshots of its disk, changes to it, a stop. The deny names the instances by their `cactus:remote` tag, which the session cannot add or remove. It takes about 550 of the session policy's 2,048 characters.
### A folder that is not a git repository

Remote sessions move files with git, through a *shadow repository* in `~/.cactus/remote/shadow/`. Your folder never gets a `.git`, and if it is already a repository, its history, branches and index are not touched.

The folder goes as it is, uncommitted changes included. Its `.gitignore` files apply, and so does a list of caches and dependencies (`node_modules`, `.venv`, `.terraform`...). Cactus refuses to send, and lists:

- files that look like secrets: `.env`, keys, `*.tfstate`, `*.tfvars`, `.npmrc`, `.aws/`...;
- files over 50 MB;
- repositories nested inside the folder.

They stay on your computer. If the agent needs one of them, give it another way: a git token, a permission request.

## From your phone

At the end of each turn the agent's reply comes to the chat. It is marked as the agent's words, with links defanged so they cannot be tapped. Reply with text to give it its next instruction. A message sent while it is working becomes its next instruction.

| Command | What it does |
|---|---|
| `/status` | Whether the agent is working, when the session ends, and the requests waiting |
| `/stop` (or *End the session*) | End the session now. Its work stays on the instance. |
| `/revoke` | Take the session's AWS credentials away |
| `/approve <request> [code]`, `/deny <request>` | Answer a permission request |
| `/renew <code>` | Sign in again for the session's credentials; only with `remote.renew` (see [below](#renewing-the-credentials-from-your-phone)) |

**Permission requests come with their risk:**

| Risk | When | How you approve it |
|---|---|---|
| Low | No warning, and the checks on requests ran and found nothing: Access Analyzer and the AI review, which `analysis.auto_minutes` turns on | *Approve* button. A network request: no warning. |
| High | Everything else: identity actions, deletions, wildcards, a check that could not run, or checks that are off | `/approve req-3 123456` with a code from your authenticator app (`channel.totp`). Without the authenticator it cannot be approved from the phone: deny it, or leave it waiting. |

An approval from the phone is for this session only. The code is accepted once and deleted from the chat. Every answer is recorded on the instance (`decisions.jsonl`).

Without a channel nobody can answer, and every request is refused as in a session with no terminal.

Live-monitoring and budget alerts come with *Revoke AWS credentials* and *End the session* buttons.

## When it ends

A remote session ends at the first of:

- `/stop`;
- `remote.idle_minutes` (60) after the agent's last turn without a reply from you;
- `remote.max_hours` (8);
- the end of the session's AWS credentials.

How long the AWS credentials last depends on the profile:

| Profile | How long its credentials last |
|---|---|
| IAM Identity Center | The permission set's session duration, 1 to 12 hours |
| An IAM user | A session token of its own, for the session's hours |
| A role profile | One hour |

At the end, the instance commits your folder and deletes everything secret it was given: credentials, logins, tokens. It tells the chat, then stops itself. A shutdown set when it booted also stops it at `remote.max_hours`, whatever the session does. A stopped instance costs only its disk.

## Bringing the work back

In the Web UI: *Bring back* on the session under *Remote*, then *Apply*. Until you bring a session back, every `cactus` command, and the Web UI when it starts, reminds you. On a terminal:

```bash
cactus remote list
cactus remote fetch r20261007-210512-a1b2c3
```

`fetch` starts the instance again if it stopped. If the session is still running, it asks before stopping it. Then it shows what the agent changed and asks before applying it:

- **Your folder changed none of the same files since the start:** the changes are written into it, and files the agent deleted are removed.
- **Otherwise:** the whole result goes to a new folder next to yours (`proj.cactus-<id>`), and yours is untouched.

The session's records come back too: its chat journal, its requests and its metadata, so `cactus scan <session id>` reports on it like a local session. Then `fetch` offers to terminate the instance. `cactus remote destroy <id>` terminates it without bringing anything back.

The agent's login travels to the instance. If the agent refreshed it there, the copy on your computer may need a new sign-in.

## Renewing the credentials from your phone

With `remote.renew: true` (off by default), a session whose profiles come from IAM Identity Center can outlast the permission set's session duration, up to `remote.max_hours`. It needs the channel with an authenticator (`channel.totp`).

1. In the credentials' last hour, send `/renew <code>`, with a code from your authenticator app.
2. The chat answers with an AWS sign-in link and a code. Open the link, check that the page shows the same code, and sign in.
3. The instance gets new credentials for the session's permission sets. It signs out the sign-in it used and keeps nothing else.

**Open a sign-in link only as the answer to your own `/renew`, sent seconds before.** The page is AWS's own, so its address proves nothing: someone who wants your sign-in can send you a real AWS link with their code. The agent cannot send you such a link (its text is never a link in the chat), but whoever controls your Telegram account or the bot could. That is why renewal is off by default.

## Costs

While it runs, the instance costs its hourly price and its disk; stopped, its disk only; terminating it deletes the disk. In the network cactus makes, the NAT gateway costs its hourly price, its public address and the data it carries, from the start of a session until no remote instance is left: an instance that stopped at the end of its session keeps it until you bring it back or terminate it. Check the prices for your region on the AWS pricing pages; Cactus does not compute them.

## What leaves your computer, and where it goes

- **To the instance, in the account of `remote.profile`:**
  - the folder, minus what is listed above;
  - the session's config;
  - temporary credentials of the session's profiles. Long-term keys never go: an IAM user's become a session token. Your SSO login stays on your computer.
  - the agent's login, git tokens, and the channel's token and authenticator key.

  The secrets are kept in memory only (`/run`) and deleted when the session ends. The disk is encrypted.
- **To Telegram:** the agent's replies (`channel.agent_replies`), the permission requests and the alerts. The connections are encrypted (HTTPS from the computer or the instance to Telegram, Telegram's own encryption to the app), but bot chats are not end-to-end encrypted: Telegram's servers can read them and keep them. With `agent_replies` on, the agent is told that its replies go to your phone and to keep secrets, personal or customer data and long excerpts out of them, and Cactus masks what looks like a credential (AWS keys, private keys, tokens) before sending; neither catches everything. If what the agent works on must not leave the company, set `channel.agent_replies: false`: you then get only that a turn ended, and read the rest when you fetch. Your company may also have rules about which messaging services may carry work data.

## Limits

- One agent per session, Claude Code or Codex, from its CLI. Cursor's and Kiro's own AI, `no_role` profiles and the git clone mode are not supported remotely. Codex in a remote session is experimental.
- One remote session at a time may use the channel: Telegram has one reader per bot.
- Local sessions only *send* to the phone. Answering from the phone works for remote sessions.
- Live monitoring on Bedrock (`analysis.engine: bedrock`) is off remotely; monitoring in the sandbox works.
- An instance stopped by the end of a session does not start again on a message from the phone.
- A voice message is not an instruction: only text is read.

## How it works

[Remote sessions and the phone](design/remote.md) explains the design: why the host moves with the container, how the instance is reached and what it holds, the channel's tiers, and the renewal.
