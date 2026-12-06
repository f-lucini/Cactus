# Remote design

How a session runs on an EC2 instance and reaches your mobile device, and why. User guide: [Remote sessions](../remote.md).

<!-- cards -->
- ☁️ [Instance as host](#the-host-moves-with-the-container): the same session code, on an instance.
- 🔐 [Private instance](#keeping-the-instance-to-the-user): no Systems Manager, an SSH key, a disk key only you use.
- 🔁 [Continuing](#carrying-a-session-on): from your computer's schedule, nothing in AWS.
- 📱 [Mobile channel](#the-mobile-channel): Telegram as a transport, never an authority.

## The host moves with the container

A session has two parts. The **host** decides: it scopes the credentials down, renews them, answers the requests and keeps the journal. The **container** runs the agent, and everything it writes is hostile input. They talk through directories on one machine.

Moving only the container would leave the host on a computer that sleeps, so the whole host moves. The instance runs the same `Session` code, with no editor. The agent's CLI takes one turn per instruction (`claude -p --resume`, `codex exec resume`), under the same managed settings, hooks and `allowed_tools`. With Cursor or Kiro and no agent, their own CLI runs instead, signed in with an API key; Cactus does not see its tool calls, so the host keeps each instruction and reply in the records, and refuses `allowed_tools` it could not enforce.

The computer decides before the instance exists: it loads the config, expands the profiles, takes the folder's snapshot, and sends the resolved config as JSON, file paths replaced by the copies it sends.

### The agent's permissions

Nobody is there to answer a prompt, and a CLI run without a terminal refuses what it would have asked. So each CLI gets a mode that never prompts, in its own terms: Claude Code's permission mode, Kiro's trusted tools, Cursor's `--force`. Codex never asks in a container it is told is its sandbox, so `edits` cannot hold it and is refused for Codex. `edits` allows file edits and `cactus-perm`; `all` allows every tool.

`ask` puts you back where the prompt was, on the mobile device:

1. Every tool call already stops at the journal's hook (`cactus-record`), which waits for the host to record it.
2. For a call that would need a prompt, the host answers *hold*, and the hook waits up to 15 minutes while the host asks in the chat.
3. An *allow* comes back as Claude Code's own `permissionDecision`, which skips its prompt (its deny rules still apply). A refusal comes back with its reason, which the agent reads.
4. The hook refuses by itself before its own timeout, since a hook that times out lets the call through.

File edits need no answer, except outside the folder, into the agents' and editors' settings (`.claude`, `.codex`, `.git`, `.mcp.json`, `.vscode`, `.devcontainer`), whose hooks and MCP servers run later, outside any tool call, or where the target cannot be told: a patch line that only looks like a file line, a symbolic link or `..` in the path (each part is checked; a link made between check and write by a leftover process remains), a clipped input (then refused, as it cannot be shown). These get no *Always*: one *Always Write* for a file in `/tmp` would let the next write change the settings unasked. Claude Code's project memory (the `.md` notes directly in `~/.claude/projects/<project>/memory/`, matched by path, no link) is written unasked although it is in the agent's home: Markdown the agent reads, as it reads the folder's `CLAUDE.md`, which it may already change; nothing there runs or widens what it may do.

*Always* allows the tool for the rest of the session: one *Always* on a shell command allows every shell command. Allowing only the exact command was weighed: asking about each new command was more than anyone answers on a phone. The editors' CLIs run no hooks headless, so `ask` is refused for them. Whoever holds the chat can allow commands, as they can allow low-risk AWS requests; the container, the session policy and the egress allowlist remain the limits.

### The end of the task

Each turn ends when the CLI exits, whether the task is complete or the agent stopped to ask, and an idle end would keep a finished session billed for `remote.idle_minutes` more. So the agent's instructions say it runs headless (decide routine choices, ask only what only you can answer) and to end its final message with the line `CACTUS: DONE` when the whole task is complete. The host reads only the reply's last line, whatever Markdown or terminal colours wrap it, so a quoted marker ends nothing; it is taken out of what the chat shows. With a chat the session waits `remote.done_minutes` (5 by default) for a reply, which starts a new turn and calls the end off. It is a setting of its own, shorter than `remote.idle_minutes` (15) after a turn that asks you something: a finished session waits only for a follow-up, billed meanwhile, while a question needs its answer. Without a chat nobody could reply, so it ends at once. Its last message says the chat no longer reads messages and that the session goes on with *Continue* from the computer, so nothing typed after the end is silently lost. A queued message or the usage limit comes first.

The marker is the container's writing, so it can only do what any idle end does: end the session early, its work committed and continued later. It never approves or extends anything.

## The account, the network, the instance

The instances run in the account of `remote.profile`, best a sandbox of your own, in your subnet or a network Set up makes.

**Private by default.** Behind a NAT gateway nothing on the internet can reach the instance, whatever its security group allows. A public subnet (`remote.public_subnet`) gives it a public IPv4 address, never IPv6, and keeps the internet out twice: the security group is checked at every start to let in only SSH from the endpoint's group, and a firewall rule set at every boot drops SSH from anywhere but the endpoint's subnet. So a group someone opens later still does not expose sshd.

**At the first start** cactus makes and keeps the instances' security group (out on 443 and 80; in, SSH from the endpoint's group only) and the VPC's EC2 Instance Connect Endpoint (one per VPC, free). An existing endpoint is reused; if none of its groups lets SSH out to the instances, a rule is added and removed with the last instance that needs it.

### Set up

Set up (`remotesetup.py`) makes once what a first start would make. Free things are kept; what costs is your choice, unticked by default, and otherwise made per session.

- **A network,** only from its advanced part: a VPC with one subnet in a zone that offers the instance type, public or private (a NAT gateway). Its subnet and kind are written to the settings.
- **The NAT gateway,** per session: deleted once no session of the computer needs a way out (its work back, or its instance gone; fetching needs only the endpoint).
- **The disk key,** per session: scheduled for deletion with its instance. A key pending deletion is not billed.
- **The image:** an instance given nothing of yours installs the packages and tools images, is cleaned (cactus's files, SSH and host keys, cloud-init's state, the machine id), imaged and terminated. Its snapshot uses the account's EBS key (nothing secret, and it must outlive the sessions' keys); each instance's disk is encrypted again with its session's key. Instances from it run their own user data and checks. Its id is kept on the computer, never looked up by name, so an image someone else registers is not used.

### Clean up, stopping, spot

- **Clean up** finds what carries the `cactus:remote` tag in the profile's account and region, and removes nothing until you have seen the list and its costs. It keeps an instance with work not back (and its VPC's endpoint and groups), terminates none whose spot request it could not cancel, and schedules a key's deletion at the minimum (seven days), deleting its alias at once so the next session makes a new key. The next session remakes what was removed: the endpoint in minutes, a key at once.
- **Stopping:** a session that ends by itself commits its work and stops the instance, leaving only the disk to pay. Stopped from the computer, the instance runs while the computer fetches the work, then stops. The fetch's own one-hour limit, set only once the fetch goes ahead, covers a computer that went away.
- **Spot:** a persistent request that stops the instance when interrupted, so disk and work stay. Only EC2 restarts it, when capacity returns; *Bring back* and *Continue* refuse until then. The request is cancelled on every way out, or it would start a new instance. The time limit and the metadata block are set again at every boot. A session whose process did not survive is finished by the next *Bring back* (`remotehost finalize`).
- **Failed starts:** the time limit comes first in the user data; an instance that fails before anything was sent is terminated at once. A start killed on the computer is told by its lock: the next start, Clean up or the Web UI's remote list marks it failed and frees its bot, endpoint rule, NAT gateway and key.
- **The metadata service:** IMDSv2 only, hop limit 1, and a `DOCKER-USER` rule, so the containers never reach the metadata service, nor an instance profile an account's automation attaches.

## The credentials

The instance gets your temporary *source* credentials from the computer (a permission set's, a role's, or an IAM user's session token), read through `credential_process`, and its host scopes them down with `sts:GetScopedCredentials` for the container, as the computer does for a local session: the same guard and session layers, the same renewal. Nothing in the session's accounts trusts the instance, and the SSO login stays on the computer. The source credentials stay in the host's memory, out of the container, unscoped: that is the price of having nothing deployed.

**Renewed from the mobile device:** the session gets an Identity Center token of its own ([Signing in on the mobile device](#signing-in-on-the-mobile-device)); `credential_process` then gives that token's role credentials, and the computer's until there is one. Scoped credentials never outlive the ones they come from, so without it the session's AWS access ends with the computer's sign-in.

**Who ran it:** the scoped credentials keep your identity, and the report finds the session's events by the access keys the instance records, as a local session's ([Who the agent is in CloudTrail](overview.md#who-the-agent-is-in-cloudtrail)).

## Keeping the instance to the user

### No Systems Manager

Systems Manager authenticates with IAM alone, with no second factor to add: anyone the account allows Session Manager, Run Command or an automation on an instance could read what it holds. So the instance has none. Weighed and dropped: just-in-time node access (approvals only once standing permissions are removed, at the organization's level); WorkSpaces (its directory's administrators can reset the login).

### A key as the second factor

The computer reaches the instance by SSH through the EC2 Instance Connect Endpoint: IAM authorizes the tunnel to port 22, and sshd accepts only the key made for the session (its public half in the user data).

- **Debian, not Ubuntu:** Ubuntu's image has a Systems Manager agent. In a test account whose Quick Setup attaches an instance profile, it registered two seconds after boot and received the account's commands before the user data could remove it.
- **No other way in:** the first boot removes any agent and any EC2 Instance Connect key lookup an image brings, and the computer checks over SSH that none is left, nor any other key, before sending anything. If one is, it sends nothing and says so.
- **The host key** is trusted on first use, through a tunnel only AWS authorizes. Every forwarding is refused, so the instance cannot reach back into the computer.

### The disk key

The disk is encrypted with a KMS key of your own (`diskkey.py`), whose policy has three statements:

- **The owner,** every action: the principal whose ARN matches your role and, in a permission set, whose `aws:userid` ends with your session name.
- **EC2's Spot service,** what EC2 needs to restart an interrupted instance, only with `remote.spot`.
- **The account,** through IAM: reading the key and scheduling or cancelling its deletion. Never using, granting or changing it.

The principal is `*`, narrowed by conditions on the ARN's text (a named principal would be stored as the id of a role Identity Center may recreate). Starting an instance with such a volume needs `kms:CreateGrant`, so nobody else can start it with other user data, or attach or copy the volume.

**The spot residual.** The Spot service's access cannot be scoped to one instance: a snapshot keeps the volume's encryption context, so KMS cannot tell "restart this volume" from "read a snapshot of it". A principal allowed to run spot instances could have the Spot service read the disk; on demand needs no such access. Either way, the account's admins cannot use the key, create a volume or launch an on-demand instance with it; they can snapshot the live volume, but not read the snapshot.

### User data, the alias, what is left to the account

- **User data someone else changes:** whoever may stop the instance may change its user data, which cloud-init runs as root. So the first boot disables cloud-init for later boots, and every restart checks the user data's SHA-256 against the launch's, and afterwards that no other way in appeared.
- **The key's alias** comes from your name, which anyone could take first on their own key; the computer refuses an alias whose key it did not make.
- **Left to the account, on purpose:** stopping, terminating and deleting the key. A user who is cut off must not leave costs running, and none of these reads anything: stopping clears the memory, and the disk is unreadable without the key.
- **A session profile in the instances' account** could otherwise stop its host, open its security group, delete the endpoint, schedule the key's deletion, or change the companion's page. Its session policy denies EC2, EC2 Instance Connect (keys pushed to an instance or its serial console), KMS and CloudFront on what carries the `cactus:remote` tag, changes to that tag, and S3 and CloudFormation on the companion's bucket and stack. Local sessions get them too, in every account where this computer's records show running instances or the companion. The statements go with the other guards' denies, beside every combination of them. Left over: CloudFront's response-headers policy and origin access control cannot be tagged.

## What the instance holds

| Where | What |
|---|---|
| Its home (EBS, your key) | The cactus package, the session's config, the folder's snapshot, the records |
| `/run/cactus/<id>` (memory) | The source credentials and the AWS config that reads them; the mobile sign-in's sealing key, token and role credentials; git tokens, an editor CLI's API key, the session bot's token, the pairing and the authenticator seed |
| The agent's home (EBS) | The agent's login, deleted at the end; its newest copy kept beside the session's state until the computer takes it back |
| Beside the session's state (EBS, host-only) | `live.json`, what the computer shows of the running session |
| `/run/cactus/<id>/control` (memory) | The computer's commands and their answers: a change of access carries source credentials, a login its tokens |

## The files

What comes back is hostile input: records are unpacked into a new directory before being put in place (no link in an old directory is written through), a known session id is refused, sizes are capped, terminal text loses its control characters.

The folder moves by git, through a shadow repository outside it, so any folder works and your repository is never touched. On the instance, git's data stays beside the folder (`repo.git`, not mounted in the container): the agent gets files with no `.git` to rewrite, committed from outside at the end. The result is a commit on top of the snapshot; applying it goes to a new folder when it would put a directory where the folder has a file never sent or a link. Git runs with no system, global or folder configuration, and no hooks.

`read_only_folders` go as snapshots too, through the same shadow repository and with the same filter, but into a repository of their own on the instance (`read-only.git`): their copies are mounted read-only and never committed, and only `repo.git` is read when the work comes back, so no path leads from them back to the computer.

### The branch's history

Files alone lose what an agent's work often is: commits, a merge, a branch. `remote.git_history` sends the folder's current branch too. It is on by default, so that a remote session leaves the agent's commits in your repository as a local one does (where the folder, `.git` included, is yours, mounted). A history carries every file ever committed, which the snapshot's secret filter cannot take out: the plan warns of the secret-looking files in it before anything leaves, and *Files only* sends the files alone.

The repositories inside the folder go and come back like the folder itself: their files with the folder's (each one's `.gitignore` applied), each on a branch with that branch's history, made a repository on the instance. Going, up to 200 of them, five levels deep; the result at the end always holds those that went, whatever the agent adds, since one left out would read as its files deleted. Coming back, the agent's own repositories count apart, 50 at most: the instance's writing, so the work it costs the computer is bounded.

A repository the agent clones into the folder is taken back the same way: of its `.git` the host reads only its branches and the commits they reach (a fetch, objects checked), the branch checked out (`HEAD`, as text) and `origin` (from its config file alone, no include followed); the computer accepts a plain relative path, branch names and an HTTPS URL with no credentials or an SSH one. At Apply it makes that folder a repository with those branches, the index reset to the checked-out one, never where a `.git` of yours already is. Nothing is cloned from the network on your computer: the commits come from the instance, checked, so an `origin` the agent chose is only a name until you fetch or push.

- **Going:** the computer fetches the branch from your repository into the shadow one and pushes it beside the snapshot. On the instance the host makes the folder a repository at that commit, index included, so your uncommitted changes stay uncommitted; it copies only remotes whose URL carries no credentials. Inside the container that `.git` is protected like a workspace's at home (its config and hooks read-only).
- **Coming back:** the files still come back the usual way, from outside the container. Of the agent's repository the host takes only branch names and the commits they reach (a fetch, which runs none of its hooks, with objects checked), never its configuration. They travel to the computer's shadow repository like the result.
- **Into your repository**, at Apply and after the files: your branch moves only if nothing of yours is in the way. It must still be on that branch at the starting commit with nothing staged, the result must have gone into the folder, the commits must follow the starting one, and they must not change a file of the folder's that was never sent. Otherwise the commits' content would show up as your change against them, or be committed by the next `commit -a`. The move is a fast-forward of the ref plus an index reset, and the working tree is not touched (it already holds the result). New branch names are created and existing ones never overwritten. Whatever does not fit stays under `refs/cactus/remote/<id>/`, and the apply says why.

To carry a local session on, the computer runs the plan's checks, asks, and only then stops it and sends its newest transcript (only the workspace's latest session). The folder has the same path on both machines, so the first remote turn resumes that transcript.

## Templates and new folders

A session on a new folder sends nothing of the computer's: its snapshot is an empty commit, and the folder exists on the computer only once the work is back.

- **Repositories are cloned on the instance, outside the container,** by the host's git: no system or global configuration, no hooks or submodules, HTTPS only, a `git.credentials` token only for its host and the repositories its `remotes` name. Only the files go into the folder; the clones are the session's base snapshot.
- **Back on the computer,** each repository is cloned again with your git at that commit (hooks off, no local transports), and the agent's changes written over it, never through a symbolic link: you review uncommitted changes. A failed clone leaves the files without git, never a half-made repository.
- **Images of the account's own only:** a template's `base` is Debian's public parameter, or an image checked at every start to be owned by the instances' account and of the right architecture; shared or public images are refused. The first-boot checks apply to it too.
- **No repository in an image:** Set up's image for a template holds its base and tools images, nothing of yours. An image outlives the sessions, under the account's EBS key: code or tokens baked in would outlive them too.
- **The setup command** runs in the container, as the agent's user: no more reach than the agent. Its failure is told, not fatal.

## Usage limits and carrying a session on

### Waiting on the instance

A remote session at its usage limit waits for the reset on its running instance, its idle end held: the usual window is 5 hours, so the wait costs a few hours of the instance at most, and the session's secrets live in memory only, which a stop would wipe (only the computer can send them again). Past `remote.max_hours` it does not wait: the session ends, to be carried on later.

The limit is read from the journal's transcript copies, as locally ([Usage limits](overview.md#usage-limits)), and from the failed turn's own output for an agent whose transcript says nothing.

### Carrying a session on

A run that ended leaves its work and conversation on the stopped instance. Continuing it is a start without the folder: the computer starts the instance, checks it as Bring back does (the user data's digest, no other way in), and sends anew what a start sends: credentials, the session bot's re-keyed token, the logins, a time limit. Each run is a session of its own on the instance, which keeps their list, so Bring back brings every run's records.

A continuation at a time is the computer's to start, from its schedule (`~/.cactus/schedule.json`), run by the Web UI's server or `cactus schedule run`, one per computer by a lock. A job up to a day late runs and says so; later it is missed, since what you wanted may no longer hold. Nothing is decided at run time that you did not decide when scheduling; the checks run all the same.

Starting it from AWS was weighed and dropped:

- **EventBridge Scheduler, or a Lambda,** would need credentials in the instances' account that the instance never gets, and a grant on the disk key, which answers only to you (the [spot residual](#the-disk-key) aside): a second principal able to start the instance, the very thing the key rules out.
- **A stopped instance has no secrets left** to resume with: credentials, tokens and pairing lived in memory, and only the computer can send them again. Hibernation would keep them, by writing the memory to the disk.
- **Spot's "valid from"** applies to a new request only: it cannot start an existing stopped instance later.

## The mobile channel

Telegram, through a module with a two-step pairing (shared by the terminal and the Web UI) and five operations: send, receive, acknowledge a button, clear buttons, delete. The host always opens the connection (long polling): no listener or webhook anywhere. Slack was weighed and dropped: one service is enough, and Slack without Socket Mode had no buttons.

### Two kinds of bot

A bot's token is all it takes to act as the bot: read and write its chats, and open any page as its Mini App, where that bot's device storage (per bot, not per page) is readable. So what reaches an instance must be worth little elsewhere, and what protects the sign-in stays on the computer.

- **The cactus bot,** made by you, with Bot Management Mode on. Its token never leaves the computer. It is the companion, takes the commands for the computer, and manages the session bots.
- **Session bots** (Telegram's managed bots), one per remote session, and one per local session with `channel.notify`, whose token alone goes to the instance (a local session's stays on the computer, so its release keeps it): worth only that session's chat while it runs, and no page that can read the companion's storage (a page it opens gets its own, empty storage). Made by a tap in the cactus chat, confirmed in Telegram's own window, and pooled, since the Bot API can re-key managed bots but not delete them. One per session, because a bot's updates have one reader at a time. Bots others make through the management link are ignored.

When the work is back, or the instance gone, the computer replaces the bot's token and keeps the new one, which no instance ever had. Before every session it gives the bot that kept token (or a replacement when there is none: a first session, a release the computer missed), resets what an old token could set (webhook, menu button, name, description) and restricts the bot to its owner. One replacement per session: Telegram limits how often a bot's token is replaced, and refuses for hours after a few in a row; a second bot made ahead (`cactus setup channel bots --add`) spreads them and serves sessions run at once.

### A transport, not an authority

- **Who is read:** only the paired account, in its private chat.
- **Approvals by risk:** a low-risk request (no deterministic warning, and, when the checks are on, no finding from Access Analyzer or the AI review) by a button whose random nonce names the request as shown; a high-risk one only with an authenticator code (seed made on the computer, never sent through the channel), and only until five wrong codes.
- **One code, one request:** the code replies to the request's message, or names it (`r1`, never reused), so it cannot approve one that arrived meanwhile. One seed serves every session, so every message carrying a code is deleted; a missing or reused code does not count as wrong. Taking access away works from the channel alone.
- **What was shown is what is approved:** what an answer applies to comes first (profile, statements or hosts, warnings, findings); the agent's reason and calls follow, cut to 300 characters. What does not fit one message is shown whole over up to five, the buttons on the last, each part labelled, and approved only once every part was sent. Beyond that, or what a credential mask hides (a key's BEGIN line masks all that follows, which the agent can place), is never approved from the phone: a tool call is refused at once and the agent told to split it (Deny as the only answer helped nobody), a permission request can only be denied, since in a local session the Web UI can still answer it. `NotAction`/`NotResource` show as such. Times are the computer's time zone.
- **The agent's words:** control characters removed, dotted names and IPs defanged, slashes made inert, credentials masked; the agent is told its replies go there.
- **No redirects** on requests to Telegram, which carry the token. A sign-in address or AWS sign-in link sent to the chat is deleted at once, with a warning.

### A local session's chat

A local session gets a chat only when asked (`channel.notify`, off by default): a notification with nothing to answer was noise on a phone, so the chat carries only what can be answered (requests, the alerts that offer Revoke or End). Its requests follow the same rules as a remote session's, by the same code: the phone is one more place to answer, not a weaker one. Two places may answer one request, so the chat's answer takes the Web UI's own path (the server's lock, the first answer wins, the other side told), and the checks behind the risk run once for both. What the chat shows is the server's copy of the request, not its own read of the file, and its answer carries that copy's fingerprint: the server refuses it if its copy differs, so a request the container rewrites in between is never approved in a version the phone did not show. A session in a terminal has none: its prompt blocks until answered there, and nothing else could answer it meanwhile. Text typed in the chat never reaches the agent, whose instructions come from the editor.

**Voice messages** are fetched only from the paired account and Telegram's own host, and transcribed on the instance by faster-whisper, installed at boot, so the audio goes to no other service.

What went wrong most was the language, not the words: Whisper guesses it from the first seconds, and took English spoken with an Italian accent for Italian, or Latin, then wrote every word as such. With `channel.voice_languages` it chooses among the user's languages only, and when none is clearly ahead it transcribes in the two likeliest and keeps the one it is surer of (twice the time, for such a message only). The model is `small` rather than `base`. Measured on two CPUs, as a `t3.large` has, on recorded speech (spontaneous Italian over the phone, MINDS-14; English by Italian speakers, EDACC): word errors in Italian from 22% to 13%, in accented English from 54% (a wrong language one time in four) to 25% (never), in half the message's length (three quarters when the language was unclear) instead of a sixth to a third. `large-v3-turbo` did better in Italian (10%) but took four times the message's length: too slow there. A second model correcting the text was not added: it would cost a call and time for what the agent does anyway, told that the text was dictated (a misheard word then reads as one); and the user still confirms the text before it is sent.

### The computer while it runs

The Web UI's *Manage* shows a running remote session as a local one is shown, and changes it the same way, over the SSH the computer already has for Bring back: no listener, no new service, nothing the instance can start. Each exchange runs one command on the instance, after the check Bring back makes (no other way in); with another way in, nothing is read or sent.

- **What it reads** is `live.json`, which the host rewrites every few seconds beside its state, out of the container's reach: the requests waiting as the request card shows them, with their fingerprints; the tool calls waiting; the grants; the monitor's status. Partly the container's text, so it is validated and capped on the computer.
- **What it sends** is one command, dropped in the host's `control/` directory (in memory, with the session's secrets) and applied by the host's main loop, the loop that applies the chat's answers: the first answer wins, the other side is told, and an answer carries the fingerprint of the version shown, as the chat's does with the Web UI. The computer is the user's, so its answers need no authenticator code, as a local session's Web UI's. *Always* is not offered: what it saves for the workspace would stay on the instance.
- **A change of access** is `Session.reconfigure`, as for a local session: the config made for the instance as at the start (the files it names sent under a prefix of their own), and a profile the instance has no source credentials for gets them exported on the computer and sent. Git keeps the start's files there: changing them would mean sending tokens again for little use.
- **Only with a chat**: a session without one refuses its requests at once, since nobody would know one waits; keeping them for the computer was weighed and dropped, as the computer is often off.

**The agent's login.** The instance gets a copy of the shared login, and a refresh token is good for one refresh. Claude Code refreshes on its own five minutes before the access token expires, so a session longer than the token's life refreshes on the instance, and whichever side refreshes second is refused as revoked. The login is therefore kept as a local workspace's is, best token wins on both sides (`login.sync_login`, with its checks on what the container wrote), whenever the computer reaches the instance: the schedule's runner (`cactus-ui`, `cactus schedule run`) compares them when the computer's copy changed, once the instance's token has reached its refresh time (then every few minutes until a newer one is seen: the CLI refreshes only during a turn), and every half hour. With the computer off, nothing compares them while the session runs, so its end keeps the newest login (the container's copy against the shared one) beside its state, out of the container's reach, on the disk only the user's key reads; Bring back and Continue take it back once the session has ended, before anything else is sent, and delete it there. Kept rather than deleted at the end, as the other secrets are: the computer's copy then holds a spent refresh token, and a token on a stopped instance's encrypted disk, reachable only with the session's SSH key, costs less than every later session signed out. The race remains only when the computer refreshed the same login meanwhile. Refreshing on the computer before a start, so the instance never needs to, was weighed: it would mean calling Claude Code's private token endpoint, which the [container's sign-in](container.md#signing-in-once) already declines.

### Commands in the cactus chat

`channel.commands` makes the cactus chat a remote control for the computer, read by the computer alone.

- **Long polling only:** the cactus bot's token stays on the computer; no webhook, Lambda or listener. With the computer off or asleep, the chat waits.
- **One reader at a time:** what one `getUpdates` reader acknowledges is gone for the others, so a lock shared with pairing and the making of session bots makes the commands skip a turn while another holds it.
- **By risk, as in a session's chat:** resuming a local session at its limit starts nothing new, so a button does it. Starting an instance costs money and sends it your credentials, so it needs an authenticator code, in reply to the plan the chat showed and approving that plan only. The code comes from an entry of its own, whose seed stays on the computer: every instance holds the sessions' seed and remembers only the codes it took itself, so a code typed in a session's chat would otherwise be good, for 30 seconds, to whoever holds the chat, in the cactus chat too. Without that entry it is refused; five wrong codes end it for that process.
- **The settings decide what starts:** the chat picks a remote session, a template and a task, never profiles, policies or permissions. What it shows of a session (an error, a folder's name) is untrusted text.

## Signing in on the mobile device

Before your credentials end, the session asks for an IAM Identity Center sign-in in the companion, the cactus bot's Mini App. It does what `aws sso login` does, and hands the instance the CLI's token cache.

### The phishing problem it avoids

A device-code sign-in started by the instance was weighed and dropped: the instance would send you a sign-in link with a code, exactly what device-code phishing sends, and approving it gives the token to whoever started it. Identity Center's device authorization is also not reachable from a web page (no CORS). The companion acts on no link it cannot authenticate, opens only the portal it was paired with, and starts the sign-in on the device; the code returns to the page that started it and is useless without its PKCE verifier. What remains is social, and the chat's rule, the deleted links and the phrase narrow it.

### The flow

1. **Pairing, once:** the companion scans the computer's QR code: a 32-byte key shared with this computer, and the AWS config's portals (start URL, region). It keeps them with your phrase in the cactus bot's SecureStorage (the device's keychain; DeviceStorage on a client without one), never in the page's own storage, which any bot opening the page would share.
2. **The request:** at launch the computer makes a request for the session's end, portal and session bot, with a nonce and an HMAC of the shared key. The cactus bot sends it as a *Sign in* button (the instance has no cactus bot token); the session's chat says where to tap and gives the request as text too. The instance gets only the session's sealing key, derived from the shared key and the nonce (HKDF).
3. **The sign-in:** the companion registers a public OAuth client and signs in with the authorization code and PKCE, the verifier never leaving the page. Such clients get only a loopback redirect, so the browser ends on `http://127.0.0.1/...` and you paste that address back.
4. **The reply:** the token cache, compressed and sealed (AES-256-GCM, the nonce as associated data), sent by you in the session bot's chat; the instance reads it and deletes the message.
5. **The instance** checks the portal and that the role credentials match the profiles' identities on the computer (GetCallerIdentity), or logs the token out. Then it behaves as the CLI: `credential_process` calls GetRoleCredentials and refreshes the token under a file lock, asking for a new sign-in when it can no longer renew. A new sign-in is checked before it replaces the old one; none is taken after a revoke. `/revoke` and the session's end log it out.

### Why the token goes to the instance

Identity Center's GetRoleCredentials refuses origins other than its own portal, so a page cannot turn the token into role credentials. The token is the CLI's (`sso:account:access`): every account and role you have in that Identity Center. It stays in the instance host's memory, out of the container.

### Whose Mini App

Only the cactus bot's buttons open the companion: its menu button in the paired chat, a pairing button, a sign-in button per session, all sent by the computer. That keeps the pairing key and phrase to the real page. A session bot, or anyone with its token, can open the same page or a look-alike, but with the session bot's own storage, which holds no pairing and no phrase. So one bot made by hand is enough.

### Its hosting

Telegram opens a Mini App only from an HTTPS address, so the page must be served, and whoever can change it reads the pairing at the next opening. It is one file, its script inline and allowed by hash in the content security policy (with Telegram's own script from `https://telegram.org`), in the `remote.profile` account (`templates/cactus-companion.yaml`): a private S3 bucket with Block Public Access and versioning, read only by CloudFront through an Origin Access Control, with headers that let only Telegram frame it.

Cactus records the SHA-256 and the bucket's version of the page it sends. Before any button that opens the companion, the computer fetches the page (no redirect) and compares:

- **An older release's page it sent** is replaced silently: an update of cactus.
- **Anything else** (other content, a newer bucket version, another address or one outside `cloudfront.net`) opens no button: it may have read the pairing, so you pair again with a new key. This includes this release's page in a newer version (another computer sharing the profile): what was served in between is unknown. The bucket refuses access points, so the sessions' deny on its ARN holds.
- **A new key** records the page only once made, so a pairing that fails half-way leaves the next check failing, not the old key trusted.

What remains: a principal allowed `s3:DeleteObjectVersion` can make the recorded version current again; the check is the computer's view at one moment, not what the phone is served; and a change between the check and the opening (the menu button, a *Sign in* tapped later) by a principal allowed to change the bucket or distribution (the agent's sessions are denied it). Restricting who can load the page would protect nothing: it holds no secret.

Hosts weighed:

- **Telegram Serverless** (`https://app<id>.tgcloud.ai/`) adds no party to trust, but is, as of this writing, a closed beta behind a waitlist. If it becomes generally available, it can be offered under the same check.
- **A public S3 bucket** named by the object's version, whose bytes S3 never changes: the strongest integrity, but a public bucket, which Block Public Access often forbids.
- **Chosen:** the private bucket behind CloudFront needs no new account to trust and costs cents; the per-button check bounds integrity to the window before opening.

## Not done, on purpose

- **No Lambda, queue or scheduler to wake a stopped instance** ([why](#carrying-a-session-on)): the computer's schedule continues it instead.
- **No network made by surprise:** only through Set up, which you confirm, and a NAT gateway kept only when ticked.
- **No Teams:** its bots need a public endpoint.
- **No cactus code anywhere but the computer and the instance:** no Lambda, webhook or hosting that runs logic; only the companion's static page is served. A bot Serverless hosts gets a Telegram webhook, which would stop the cactus bot's long polling: another reason the page is not hosted on the cactus bot.
- **No reply sent by the companion:** a Mini App can send data only to its own bot, which only the computer reads, and the computer may be off. So you paste the sealed reply.
