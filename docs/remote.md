# Remote sessions

*Experimental.* A remote session runs on an EC2 instance, so the agent keeps working while your computer is off. You follow and answer it in Telegram, then bring its work back or continue it later.

<!-- cards -->
- ☁️ [Runs on EC2](#starting-a-remote-session): your folder and your credentials, or a new folder cloned from a template.
- 📱 [On Telegram](#following-it-on-telegram): replies, instructions, permission requests and tool calls.
- 🖥️ [From your computer](#from-your-computer-while-it-runs): its requests, grants and AWS access, as for a local session.
- 🔁 [Continued later](#continuing-a-session-on-its-instance): on its instance, now or at a time.
- 🛡️ [Isolated](#security): SSH only through an EC2 Instance Connect Endpoint, a disk key only you can use.

**In short:**

1. Set `remote.profile` and a subnet in *Remote › Configure*, or [Set up](#set-up) a network.
2. Pair [Telegram](telegram.md).
3. *Remote › New remote session*, a *Task*, *Start*.
4. Answer the agent in its chat. When its run ends, [continue it](#continuing-a-session-on-its-instance) or [bring the work back](#bringing-the-work-back), then *Terminate*.
5. When you are done, [Clean up](#what-stays-in-the-account).

![Your computer starts the instance through an EC2 Instance Connect Endpoint; the session's host and container run there, and you follow it on Telegram](images/cactus-remote.png)

> **Warning** Your folder and AWS access go to another AWS account you choose, maybe another region or country, and the AWS calls come from there. Check that this fits your organisation's rules. Cactus is provided as is; its use within those rules is up to you, and its authors take no responsibility for its misuse.

## What you need

- **An AWS account for the instances** (`remote.profile`): best a personal sandbox only you can reach ([why](#who-can-do-what-in-the-aws-account)), if your organisation allows it.
- **A subnet with a way out**: best behind a NAT gateway; a public one only if you allow it ([A public subnet](#a-public-subnet)). [Set up](#set-up) can make either.
- **The AWS CLI v2**, 2.12 or later, and the [permissions](#permissions-your-profile-needs) in that account.
- **[Telegram](telegram.md)**, or nobody can answer the agent until you bring it back.

## Setting it up

![Remote › Configure: the account, the subnet, the mobile sign-in, and Set up / Clean up; the bar above holds each session's defaults](images/remote-configure.png)

```yaml
remote:
  profile: my-sandbox                    # the account that runs the instances
  subnet: subnet-0123456789abcdef0       # with a way out to the internet; or leave it out and Set up
```

The instance is a spot `t3.large` running Debian ([other keys](configuration.md#7-remote)). Its AWS calls come from the NAT gateway's address (in a public subnet, its own, new at each start): monitoring may flag it and address-based policies may refuse it. The first start makes a security group and the VPC's EC2 Instance Connect Endpoint (a few minutes, once), or reuses the VPC's endpoint, adding an SSH-out rule if needed. Each session gets its own disk key.

### Set up

*Remote › Configure › Set up…* (`cactus setup remote --prepare`) makes ahead of time, once you confirm its plan:

| What | By default |
|---|---|
| The security group and the EC2 Instance Connect Endpoint | Made, kept |
| A VPC and subnet, public or private (NAT) | Only from *Advanced* (`--network public\|private`); kept, and written to your settings |
| The private network's NAT gateway and Elastic IP | Made at each start, deleted when unused; tick to keep |
| *Keep a disk key*, one for every session | Off: one per session |
| *Build an image* (AMI) with Docker and the tools images | Off: each instance installs them at start (some minutes) |
| The companion's page | Hosted when `remote.mobile_signin` is on |

The image holds the tools images of your agents and `tools`, nothing of yours; what it lacks is installed at the start. Run *Set up* again to rebuild it. A [template](#templates) can have its own (`--image-template NAME`). Costs: [What stays in the account](#what-stays-in-the-account).

## The session's AWS credentials

The instance gets your temporary credentials for each session profile, in memory, and scopes them down there with the session policy, as your computer does for a local session. Nothing is deployed for it.

- **They last** until your profiles' session ends (a permission set: 1 to 12 hours), or longer with a mobile sign-in. Your SSO login stays home. When they end, the agent goes on without AWS, or the session ends (`remote.end_with_credentials`). For the longest run, sign in just before the start, with a permission set session of up to 12 hours (set in IAM Identity Center).
- **Renewed from your phone** (`remote.mobile_signin`, off): about 20 minutes before they end, the session asks you to sign in with [the companion](telegram.md#the-companion-signing-in-on-your-mobile-device); it needs session profiles on one IAM Identity Center portal ([risk](#your-credentials-the-mobile-sign-in)). For one session: **Renew from the phone** in the start panel's AWS tab, or `-s remote.mobile_signin=false`.
- **An IAM user's keys never leave as such**: a session token of those keys goes instead, for the session's hours.

## Starting a remote session

*Remote session* (next to *New session*), or *New session › Where it runs: A remote instance*; a *Task*, *Check what is sent*, *Start*. Or:

```bash
cactus start --remote --task "Fix the failing tests in api/" ~/proj -p dev=poweruser
```

![cactus start --remote: what is sent, then the instance starting](images/remote-start-terminal.png)

*Continue on a remote instance…* in a running local session's details (`--continue`) moves it: the agent resumes the same conversation remotely. Only the workspace's latest session can move, and it stops only once the plan's checks pass and you confirm.

- **The agent**: Claude Code or Codex run as their CLI, with `models:`. With Cursor or Kiro and no agent, their own CLI runs, with an API key in `~/.cactus/cursor-api-key` or `~/.cactus/kiro-api-key` (Kiro: Pro plans; experimental: `allowed_tools` cannot apply).
- **Your folder** goes as files, uncommitted changes included, and, when it is a git repository, its current [branch's history](#with-the-git-history). The repositories inside it go too, their files and their branch's history, as a local session sees them. Left out, and listed first: what `.gitignore` excludes (each repository's own too), caches, likely secrets (`.env`, keys, `*.tfstate`…), files over 50 MB, repositories more than five levels deep or past the first 200.
- **[Read-only folders](container.md#read-only-folders)** (`read_only_folders`) go the same way, each a copy the agent reads at `/read-only/<name>` and nothing comes back from.

### With the git history

As in a local session, where the agent commits in your own repository, the agent's commits come back to yours: a folder that is a git repository goes with its current branch's history (`remote.git_history`, on by default). *Git history › Files only* in the start panel's *Options › Git* (or `-s remote.git_history=false`; for every session, *Remote › Configure › Each session › Git history*) sends the files alone, and the work comes back uncommitted.

```bash
cactus start --remote --task "Merge upstream and fix the conflicts" ~/proj
```

- **On the instance** the folder is a repository on the same branch and commit, your uncommitted changes still uncommitted, with your remotes that carry no credentials (HTTPS or SSH URLs; not local paths or helpers such as `codecommit::`). The agent commits and branches as at home.
- **At Apply** the agent's commits move your branch forward, and `git status` shows only what it left uncommitted. Its new branches are made under their names.
- **Left aside** under `refs/cactus/remote/<id>/<branch>` (the apply says why; merge or cherry-pick them): commits on your branch when you moved it meanwhile, switched branch, staged something, or the result went to another folder; commits that change a file of yours that was never sent (a secret, an ignored file); a branch whose name you already have.
- **The plan says** what goes, and warns of the files that look like secrets in the history: they go with it, whatever the snapshot leaves out. If one is there, choose *Files only* before *Start*.
- Only for a folder that is the top of a repository with a branch checked out; not for [new folders](#on-a-new-folder). A folder inside a repository, or with none, goes as files.
- **The repositories inside the folder** go the same way: each on a branch goes with its history (the plan names it, and warns of secret-looking files in it), is a repository on the instance, and gets the agent's commits at Apply by the same rules; one not on a branch goes as files.
- **A repository the agent clones** into the folder (or into a new folder) comes back as a repository: its files, its branches and commits (never its configuration or hooks), on the branch the agent left checked out, with `origin` when it is an HTTPS URL with no credentials or an SSH one; `git status` there shows what the agent left uncommitted. At most 50 of them; where you already have a repository at that path, yours is left alone and the agent's branches stay in the shadow repository, as the apply says.

### What the agent may do

`remote.agent_permissions`, since nobody is at a terminal:

| Setting | File edits | Other tool calls (commands, fetches, MCP) |
|---|---|---|
| `ask` (default with Telegram) | Allowed, except risky ones (below) | Asked in the chat: *Allow*, *Always*, *Deny*; unanswered in 15 minutes: denied |
| `edits` (default without Telegram) | Allowed | Refused. Not with Codex: without Telegram it needs `all` |
| `all` | Allowed | Allowed |

- ***Always* allows the tool, not the call**: one *Always* on a shell command allows every shell command for the rest of the session.
- **Risky edits are always asked** (*Allow* or *Deny*): outside the folder, into `.claude`, `.codex`, `.git`, `.mcp.json`, `.vscode`, `.devcontainer`, through a link or `..`, or to a target that cannot be told. Claude Code's project memory (the `.md` notes in `~/.claude/projects/<project>/memory/`) is the exception: text it reads, as the folder's `CLAUDE.md`, so it is written unasked.
- **`ask` needs Claude Code or Codex.** Never asked: reads and `cactus-perm`. The container, session policy, allowlist and `allowed_tools` still apply.
- **Long calls** are shown whole over up to five messages, the buttons on the last. Longer ones (about 14,000 characters), and calls with something that looks like a credential, are refused at once: the agent is told to split them, and its instructions say so from the start.

### On a new folder

A new folder sends nothing from your computer: it is empty, or holds a [template](#templates)'s repositories cloned on the instance. In the Web UI, give a workspace that does not exist: **Check what is sent** asks to use it as a new folder. On a terminal, use `--new-folder` with a path, or a bare name that goes under `remote.folders` (`~/cactus-remote`). The folder is made only when the work comes back, and only if the agent wrote something: a session that changed no file makes none. A repository the agent clones into the folder comes back as a repository, with its branches and commits ([how](#with-the-git-history)).

```bash
cactus start --remote --new-folder api-fix --template api --task "Fix issue 42"
cactus start --remote --new-folder ~/work/spike --task "Try the new SDK"   # a path that does not exist yet
```

Without `--task`, the template's `task` is the first instruction. From your phone: `/new` in your [cactus chat](telegram.md#commands-in-your-cactus-chat).

### Templates

`remote.templates` names ways to start (*Remote › Templates*); `--template NAME`, the form's *Template*, or the default `remote.template` picks one:

```yaml
remote:
  template: api                          # the default one; none when unset
  templates:
    api:
      description: The API and its client
      repos:
        - https://github.com/acme/api
        - {url: https://github.com/acme/client, branch: develop, path: client}
      tools: [jq, postgresql-client]
      setup: make deps
      task: Run the tests and fix what fails
      instructions: Run `make test` before you say you are done.
```

| Key | What it does |
|---|---|
| `description` | Shown in the form and the plan |
| `repos` | Up to 10, cloned into a [new folder](#on-a-new-folder) only: an `https://` URL, or `{url, branch, path}` (`path` defaults to the repository's name; `.`: the folder itself, for one repository) |
| `base` | `debian-13` (default), `debian-12`, or a Debian-based `ami-…` the instances' account owns (shared or public images are refused) |
| `tools` | Packages added to the container's [tools](container.md) |
| `instance_type`, `volume_gb`, `spot` | In place of `remote.`'s |
| `setup` | A command run in the container, as the agent's user, before the first turn; if it fails, you are told and the agent starts anyway |
| `task`, `instructions` | The first instruction when none is given; text added to the agent's instructions |

- **Cloning**: on the instance, HTTPS only, with the `git.credentials` token whose `remotes` name the repository (a private one needs it). A failed clone fails the start.
- **Brought back**, each repository is cloned on your computer at the commit the instance cloned, with the agent's changes on top (`git status` shows them). If that clone fails, the folder gets the files without git.
- **On your own folder**, a template brings everything but `repos`.

## Following it on Telegram

Each session has its own chat, with a [session bot](telegram.md#session-bots-made-for-you). The agent's reply arrives at each turn's end, links defanged and credentials masked; reply with the next instruction. With `channel.voice`, a voice message is transcribed on the instance and sent after `/y`. Times are your computer's.

<img src="images/session-chat-android.png" alt="A remote session's chat: the agent's reply, a tool-call request, and Allow / Always / Deny buttons" width="360">

| Command | What it does |
|---|---|
| `/status` | What the session is doing |
| `/stop` | End the session |
| `/revoke` | Take its AWS credentials away for good, and log out the mobile sign-in |
| `/signin` | Where to sign in on your phone |
| `/approve r<n> [code]`, `/deny r<n>` | Answer permission request `r<n>` |
| `/allow t<n>`, `/always t<n>`, `/deny t<n>` | Answer tool call `t<n>` (or its buttons) |
| `/resume [HH:MM \| +2h \| now \| off]` | When the agent resumes after its [usage limit](#when-the-agent-reaches-its-usage-limit) |

**Permission requests** follow the [same risk rules as a local session's chat](telegram.md#a-local-sessions-chat): a low-risk one is approved by its button, a high-risk one needs your authenticator code (`/approve r1 123456`, or reply with it), which approves only that request.

- **With `analysis.auto_minutes: 0`** (default) the checks are off: the warnings alone decide.
- **Long requests** are shown whole over up to five messages; a code may reply to any of them. Longer, or partly masked: only *Deny* from the phone, and the agent can split it into smaller requests. A request's reason and expected calls come last, cut to 300 characters each.
- **Live monitoring** runs on the instance: its alerts come to the chat, the start message says it is on, and `/status` says when it last looked. A window with no AWS change, request or refused connection sends nothing.
- **Codes**: five wrong ones and the session takes no more ([more](telegram.md#what-else-to-know)).

## From your computer while it runs

*Manage…* on a running session's card in *Remote* opens what a local session shows, read from its instance over the session's SSH:

- **Permission requests**: approve (as edited, if you like) or deny, no authenticator code needed; *Always* is not offered (it would save on the instance only). The chat is told, and the first answer, here or there, wins.
- **Tool calls** (`remote.agent_permissions: ask`): *Allow*, *Always*, *Deny*, as in the chat.
- **Granted permissions**: take one or all back. **Revoke AWS credentials**, as `/revoke`.
- **Change access…**: the start form's AWS options (profiles, session policies, ceiling, region, guards) and the allowlist's hosts, applied at once; a profile the session did not have gets your temporary credentials sent. Git keeps the start's settings there.
- **Live monitoring**: when it last looked, the windows reviewed, the last problem.

Only a session with a chat has requests to answer: without one they are refused at once. Each look is one SSH exchange, so your computer must be signed in to `remote.profile`, and the panel refreshes every 20 seconds.

**The agent's login** stays usable on both sides. A login token can be refreshed only once, and Claude Code refreshes it on its own five minutes before it expires, so the instance and your computer would otherwise sign each other out. While `cactus-ui` (or `cactus schedule run`) runs, your computer compares the two copies when either may have refreshed, and keeps the newer on both. With your computer off, the session's end keeps its newest login on the instance's encrypted disk, and *Bring back* or *Continue* takes it back first, so a token refreshed there comes home. Only if your computer refreshed the same login meanwhile (a local session past the token's expiry) does one side ask you to sign in again.

## When the agent reaches its usage limit

The chat says when the limit resets ([what is covered](usage-limits.md#what-is-supported)).

- **`resume.remote`** (default): the session waits on its instance (billed by the hour, idle end paused) and resumes at the reset with `resume.message`. Off: the chat asks (*Resume at 16:52*); no answer, and it ends as after any turn.
- **`/resume 18:30`, `+2h`, `now`** move it; `/resume off` cancels it.
- **Past `remote.max_hours`** it ends as usual: [continue it](#continuing-a-session-on-its-instance) later.
- **Cursor's and Kiro's CLIs** count credits, mostly monthly: add credits or raise the limit, then `/resume now`.

## When it ends, and bringing the work back

A session ends:

- **When the agent finishes the task.** It has no terminal and every reply ends its turn, so it is told to settle routine choices itself and to end its final message with the line `CACTUS: DONE` once the whole task is complete. The chat then says *Task done*, with the agent's reply, and the session ends after `remote.done_minutes` (5) unless you reply: your reply starts the next turn. With no chat it ends at once. A message already queued for the agent, or its usage limit, comes first.
- **`remote.idle_minutes` (15) after the agent's last unanswered turn**, when it stopped without the line (to ask you something, or with work left).
- **At `remote.max_hours` (8)**, or with `/stop`. The limit stops the agent even in the middle of a turn: the chat says so ten minutes ahead.

The instance commits the work, deletes every secret (the agent's newest login is kept on its encrypted disk for your computer to take back), tells you why and stops. That last message says the chat no longer reads your messages: to go on, use *Continue* from your computer (below). When the chat has not shown the agent's last reply (the session ended during a turn), that message carries what the agent said last, so you can pick up from it; `channel.agent_replies: false` leaves it out, with the replies. The work and conversation wait on the stopped instance, which costs only its disk.

### Continuing a session on its instance

*Continue…* on its card in *Remote*, now or at a time, with an instruction or none (*carry on where you left off*; after a usage limit, `resume.message`). Or:

```bash
cactus start --continue r20261019-213000-a1b2c3          # by its id, or its workspace
cactus start --continue ~/proj --at 07:30 --task "Now update the docs"
```

- **A run like a start**, after the same checks as Bring back: new credentials, bot token, logins and time limit (`remote.max_hours` from now), the template's instructions; the same conversation and folder. Bringing it back later brings every run's work.
- **From your phone**: `/continue` in your [cactus chat](telegram.md#commands-in-your-cactus-chat). A spot instance stopped by EC2 waits for EC2.
- **At a time** (up to 8 days ahead): run on your computer, which must be on, by `cactus-ui` or `cactus schedule run` ([The schedule](cli.md#the-schedule); [why](design/remote.md#carrying-a-session-on)). Up to 24 hours late it still runs (*ran late*); later, it is missed. A failed or missed one also comes from your cactus bot, with Telegram set up. A job keeps the config file it was scheduled with (`cactus start --continue -c`). *Sessions › Remote* lists the jobs and says when no cactus process runs the schedule.

### Bringing the work back

In *Sessions › Remote*:

| The session | Its button | What happens |
|---|---|---|
| Running | *Manage…* | [Its requests, grants and AWS access](#from-your-computer-while-it-runs), as for a local session |
| Running | *Stop and bring back* | The agent stops, the work comes back, the instance stops |
| Ended (*stopped*) | *Continue…* | [Continued](#continuing-a-session-on-its-instance), now or at a time |
| Ended (*stopped*) | *Bring back* | The instance starts, the work comes back, it stops |
| Just ended (*stopping*) | *Continue…*, *Bring back* | As above, once the instance has stopped: they wait for it |
| State unknown (*on its instance*, its profile signed out) | *Manage…*, *Bring back* | Sign in to see it; *Bring back* says if it still runs and offers to stop it |
| Brought back | *Apply* (*Make … here* for a new folder), *Terminate* | The changes go into your folder; instance and disk are deleted |

On a terminal, `cactus stop <id>` (or `~/proj` when no local session runs there) does it all, asking first; `--discard` drops the work. If you changed the same files meanwhile, or the result would put a directory where a file was never sent (`.env`, a link), the changes go to `proj.cactus-<id>` instead. A [new folder](#on-a-new-folder) is made then, under `remote.folders` (`<name>.cactus-<id>` if the name was taken meanwhile). The records come back too, listed in *Reports* under your folder; with `analysis.auto_minutes` (`--scan after=`) the [report](reports.md) is made on your computer once they are back. Until the work is back, Cactus reminds you, and *Terminate* asks first and offers to bring it back.

## Security

### What the instance holds

| Where | What | Until |
|---|---|---|
| Memory | Your temporary credentials or mobile sign-in, git tokens, an editor CLI's API key, the session bot's token (never your cactus bot's), the pairing, the authenticator seed | The session's end; the bot's token dies once the work is back |
| Disk, encrypted with your key | The agent's login | Taken back by *Bring back* or *Continue* (kept after the session's end for that), or *Terminate* |
| Disk, encrypted with your key | Your folder (with `remote.git_history`, its branch's history), the copies of the read-only folders, the session's records | Terminate |
| User data, readable by whoever may describe the instance | The session's public SSH key, the setup script | Terminate |

### Who can do what in the AWS account

| What | Who |
|---|---|
| Log in, run a command | Only your computer, with the session's SSH key: no Systems Manager or other way in. *Manage…* uses it too, after the same check for another way in |
| Open a tunnel to its SSH port | Whoever may use EC2 Instance Connect: useless without the key |
| Read its disk or a snapshot | Only you (your KMS key), but see [spot](#the-disk-key) |
| Start it again, maybe with other user data | Only you, and EC2's Spot service after an interruption |
| Stop or terminate it, delete its key | Whoever the account allows, so someone can end the costs if you are cut off. Neither reads anything |

- **Session profiles in that account**, local ones too, are denied the `cactus:remote`-tagged instances, keys and companion: the agent cannot touch its host.
- **A shared account**: an SCP can deny EC2 Instance Connect on `cactus:remote` to everyone but you; leave stop and terminate allowed.

### The disk key

`remote.disk_key: cactus` (default): a KMS key per session, deleted with the instance (*Keep a disk key*: one, `alias/cactus-remote/<your user>`, for all). Only you may use it (with a permission set, only your own user of it); the account may only read it and schedule its deletion. Other values: a key ARN or alias, or `account` (the default EBS key, usable by anyone allowed EBS there).

> **Warning** Spot weakens the key: EC2's Spot service must use it to restart an interrupted instance, so anyone the account lets run spot instances could have EC2 read the disk. On demand (`remote.spot: false`), only you can.

### A public subnet

`remote.public_subnet: true` accepts a subnet with an internet gateway (no NAT). The security group and firewall still let in only SSH from the endpoint, but anyone allowed to change the group could open it (the firewall and the SSH key still stand). Its address changes at every start, SCPs may refuse it and posture tools flag it; it costs far less than a NAT gateway.

### Your credentials, the mobile sign-in

| | Risk |
|---|---|
| Your credentials | They sit in the instance's memory, out of the container, until they end, unscoped: whoever got into the instance could use them with all your permissions |
| Mobile sign-in | Reaches every account and role you have in that Identity Center while it lasts: off by default |

### What remains

- **Telegram** keeps bot chats, not end-to-end encrypted: set `channel.agent_replies: false` if the work must not leave the company ([the anti-phishing rule](telegram.md#one-rule-against-phishing)).
- **Your identity's administrators** can sign in as you; **the instance's software** comes unpinned from Debian, npm and PyPI; **the records brought back** are as trustworthy as the instance.
- **The companion's page** could be altered by whoever can change its bucket or distribution (not the agent's sessions), or by Telegram, whose script it loads.

## What stays in the account

**Clean up** (*Remote › Configure*, or `cactus setup remote --cleanup`) lists what Cactus keeps in the current profile's account and region, with its cost, and removes what no session needs: never an instance whose work is not back, that another computer started, or whose spot request it could not cancel, nor a key a disk uses. A start killed on your computer (a closed Web UI, a crash) is marked failed by the next start, Clean up or *Sessions › Remote*. After the last session, Cactus says what remains.

| What | Cost | Removed by |
|---|---|---|
| The instance (each start) | Its spot or on-demand hourly price while it runs | Terminate (cancel its spot request first) |
| Its disk | While it exists | Terminate |
| A session's disk key | About 1 USD a month, by the hour | Terminate: deleted after 7 days, free while waiting |
| Kept disk key `alias/cactus-remote/<you>` (Set up) | About 1 USD a month | Clean up, once no disk uses it |
| Security group `cactus-remote-<vpc>`, endpoint and its group `cactus-remote-eice-<vpc>` | None (traffic between zones aside) | Clean up |
| A rule on your own endpoint's group | None | Terminate, if no other session needs it |
| Cactus's network (Set up) | None | Clean up |
| Its NAT gateway and Elastic IP | By the hour and by the GB | When no session needs it; if kept, Clean up |
| A public IPv4 address (public subnet) | By the hour | Released when the instance stops |
| Cactus's images (Set up), one per template built | Their snapshots, by the GB-month | Clean up |
| The companion's page: S3 and CloudFront | Cents a month | Clean up |

Prices: AWS pricing pages. **If you lose access to the account**, someone else there can end the costs: cancel the spot request first (or it starts a new instance), terminate the instance (both tagged `cactus:remote`), schedule the key's deletion. Work not brought back is lost.

## When something goes wrong

| Message | What it means |
|---|---|
| *the instance still has another way in (…): nothing was sent* | Something else would let someone in. Nothing was sent: `cactus stop --discard <id>` |
| *needs the AWS CLI v2, 2.12 or later* | Update the AWS CLI |
| *… lets in more than SSH from …*, *… needs one inbound rule: TCP 22 from …* | `remote.security_group` must let in only SSH from the endpoint's group. Leave it empty and Cactus makes one |
| Bring back: `Client.InvalidKMSKey` | The disk key is disabled, being deleted, or not yours |
| Bring back, Continue or a start: *has no credentials (aws sso login?)*, *SSO session has expired* | Sign in again: `aws sso login --profile <remote.profile>`. Cactus uses the credentials the `aws` CLI cached while they last, so this comes only once `aws` itself would ask |
| Bring back or Continue: *stopped by EC2 (a spot interruption)* | Only EC2 starts it again, when capacity returns: bring it back or continue it then, or *Terminate* and lose the work |
| Continue: *the session is still running on its instance* | Answer it in its chat, or *Stop and bring back* |
| Bring back or Continue says the instance *began to stop while it was being reached* | Its run had just ended (from the chat, say): it is started again once stopped, nothing to do |
| Continue: *… was terminated: its work is gone* | Nothing to continue |
| *No cactus process runs the schedule now* (*Remote*), *No runner* (*Local*'s *Scheduled*) | Start `cactus-ui` or `cactus schedule run` |
| A scheduled continuation *was missed* | Nothing ran it within 24 hours: continue it now, or schedule it again |
| *… is not an available image of this account's own* | A template's `base` must be an image the instances' account owns, of the instance type's architecture |
| *edits cannot hold Codex to file edits* | Set `remote.agent_permissions` to `ask` (with Telegram) or `all` |
| The endpoint cannot be made | One per VPC, five per account and region: reuse or free one |
| Clean up: *still in use* | Something is still terminating: retry in a few minutes |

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
| SSM | `ssm:GetParameter` on Debian's public image parameters (read only) |

*How it works and why:* the whole Cactus host moves to the instance, reached only by SSH through the endpoint, without Systems Manager: [Remote design](design/remote.md).
