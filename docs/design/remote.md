# How remote sessions work

How a session runs on an EC2 instance and reaches the user's mobile device, and why. The user guide is [Remote sessions](../remote.md).

## The host moves with the container

A session has two parts. The **host** decides: it assumes the roles, renews the credentials, answers the requests and keeps the journal. The **container** runs the agent, and everything it writes is hostile input. They talk through directories on one machine.

Moving only the container would leave the host on a computer that sleeps, so the whole host moves. The instance runs the same `Session` code, with no editor. The agent's CLI takes one turn per instruction (`claude -p --resume`, `codex exec resume`), under the same managed settings, hooks and `allowed_tools`. With Cursor or Kiro and no agent, their own CLI runs instead, installed in the container at the start and signed in with an API key. Cactus does not see its tool calls, so the host keeps each instruction and reply in the session's records, and refuses `allowed_tools` it could not enforce.

The computer decides before the instance exists. It loads the config, expands the profiles, takes the folder's snapshot, and sends the resolved config as JSON, its file paths replaced by the copies it sends.

### The agent's permissions

Nobody is there to answer a prompt, and a CLI run without a terminal refuses what it would have asked. So each CLI gets a mode that never prompts, in its own terms: Claude Code's permission mode, Kiro's trusted tools, Cursor's `--force`. Codex never asks in a container it is told is its sandbox, so `edits` cannot hold it and is refused for Codex. `edits` allows file edits and `cactus-perm`; `all` allows every tool.

`ask` puts the user back where the prompt was, on the mobile device:

1. Every tool call already stops at the journal's hook (`cactus-record`), which waits for the host to record it.
2. For a call that would need a prompt, the host answers *hold*, and the hook waits up to 15 minutes while the host asks in the chat.
3. An *allow* comes back printed as Claude Code's own `permissionDecision`, which skips its prompt (its deny rules still apply). A refusal comes back with its reason, which the agent reads.
4. The hook refuses by itself before its own timeout, since a hook that times out lets the call through.

File edits need no answer, except outside the folder, into the agents' and editors' settings (`.claude`, `.codex`, `.git`, `.mcp.json`, `.vscode`, `.devcontainer`), or where the input does not tell: those settings' hooks and MCP servers run at a later turn, outside any tool call.

- **Read as the agent reads them:** a patch's file lines trimmed, as Codex does; a line that looks like one and is not means the target cannot be told.
- **Links:** the instance checks each part of the path in the folder: a symbolic link (one the repository holds, or a command made) or a `..` is asked about. Left over: a link made between the check and the write, by a process an earlier allowed command left running.
- **Long files:** the journal clips a long input, but keeps the file names uncut, so a long file in the folder is not asked about for its length. A clipped edit that is asked about can only be denied from the phone.
- **No *Always*** for these: one *Always Write*, for a file in `/tmp`, would let the next write change the settings unasked.

*Always* allows the tool, every call of it, for the rest of the session: one *Always* on a shell command allows every shell command. Allowing only the exact command was weighed: asking about each new command was more than anyone answers on a phone. The editors' CLIs run no hooks headless, so `ask` is refused for them. Whoever holds the chat can allow commands, as they can allow low-risk AWS requests; the container, the session policy and the egress allowlist stay the limits.

## The account, the network, the instance

The instances run in the account of `remote.profile`, best a sandbox of the user's own, in the user's subnet or a network Set up makes.

**Private by default.** Behind a NAT gateway nothing on the internet can reach the instance, whatever its security group allows. A public subnet (`remote.public_subnet`) gives it a public IPv4 address, never IPv6, and keeps the internet out twice. The security group is checked at every start to let in SSH from the endpoint's group and nothing else. A firewall rule set at every boot drops SSH from anywhere but the endpoint's subnet, since the endpoint connects from its own private address. So a security group someone opens later still does not expose sshd.

**At the first start** cactus makes and keeps the instances' security group (out on 443 and 80; in, SSH from the endpoint's group only) and the VPC's EC2 Instance Connect Endpoint (one per VPC, free). A VPC's own endpoint is used as it is. When none of its groups lets SSH out to the instances (to their group, or a range holding their subnet), that rule is added to its first group and recorded in the session's state. A later session that finds it holds it too; it goes with the last instance that needs it, or with a start that fails.

### Set up

Set up (`remotesetup.py`) makes once what a first start would make. Free things are kept. What costs is the user's choice, unticked by default, and otherwise made per session.

- **A network,** only from its advanced part: a VPC with one subnet in a zone that offers the instance type, public or private (a NAT gateway). Its subnet and kind are written to the settings, so the config says where the instances go, as for a subnet of the user's.
- **The NAT gateway,** per session: deleted once no session of the computer needs a way out, that is when its work is back or its instance is gone (fetching needs only the endpoint).
- **The disk key,** per session: scheduled for deletion with its instance. A key pending deletion is not billed.
- **The image:** an instance given nothing of the user's installs the packages and builds the tools images. It is cleaned (cactus's files, every SSH key, host keys, cloud-init's state, the machine id), powers off, is imaged, and is terminated whatever happened. Its snapshot uses the account's EBS key: it holds nothing secret and must outlive the sessions' keys. Each instance's disk is encrypted again with its session's key at launch.

Instances from the image still run their own user data (cloud-init goes off at their first boot), with their own key and the same checks; the installs are skipped when the image's marker is there. The image's id is kept on the computer, never looked up by name, so an image someone else registers is not used.

### Clean up, stopping, spot

- **Clean up** finds what carries the `cactus:remote` tag, in the current profile's account and region only. It forgets a rule or key only once removed, and terminates no instance whose spot request it could not cancel. It keeps an instance with work not back, and the endpoint and groups of its VPC. The next session remakes what was removed: the endpoint in minutes, a key at once. It schedules a key's deletion at the minimum, seven days, and deletes its alias at once, so the next session makes a new key rather than adopt one in deletion. Nothing is removed until the user has seen the list and its costs.
- **Stopping:** a session that ends by itself commits its work and stops the instance, leaving only the disk to pay. Stopped from the computer, the instance keeps running while the computer fetches the work through it, then the computer stops it. The fetch's own one-hour limit covers a computer that went away; it is set only once the fetch goes ahead, so a session left running keeps its own limits.
- **Spot:** a persistent request that stops the instance when interrupted, so its disk and work stay. Only EC2 restarts it, when capacity returns; *Bring back* and *Continue* refuse until then. The request is cancelled on every way out, or it would start a new instance. The time limit and the metadata block are set again at every boot. A session whose process did not survive is finished by the next *Bring back* (`remotehost finalize`).
- **Failed starts:** the time limit comes first in the user data; an instance that fails before anything was sent is terminated at once. A start killed on the computer is told by its lock: the next start, Clean up or the Web UI's remote list marks it failed and frees its bot, endpoint rule, NAT gateway and key.
- **The metadata service:** IMDSv2 only, hop limit 1, and a `DOCKER-USER` rule, so the containers never reach the instance's role.

## The credentials

**The user's** (default): no role of the session's accounts trusts the instance. It gets the user's temporary *source* credentials from the computer (a permission set's, a role's, or an IAM user's session token), read through `credential_process`. The SSO login stays on the computer.

**Renewed from the mobile device:** the session gets an Identity Center token of its own ([Signing in on the mobile device](#signing-in-on-the-mobile-device)). `credential_process` then gives that token's role credentials, and the computer's until there is one.

**The instances' role:** the cactus role of each account trusts it in statements of its own. They allow AssumeRole only for `session-*` sessions with a source identity, and SetSourceIdentity in a statement apart. The instance's host assumes the cactus role with the instances' role's credentials, renewed by the metadata service; the session policy still applies, within the role's ceiling. Only this way gives the instance a role. Bedrock's `agent_profile` is the exception: it still goes as the user's temporary credentials and ends with them, and the plan says so.

- **The source identity is stated, not proven:** anything on the instance's host could state another, so the role must be cactus's alone. The report marks such a source identity as stated until the instances' account's CloudTrail shows the same user launched the instance (RunInstances, read with `remote.profile`). A different launcher is a conflict. It fails closed: an instance id in any caller ARN, principal id or the host's recorded callers makes the name a claim, even in a cross-account AssumeRole with no caller ARN.
- **Deploying the trust:** in the same plan, the instances' role first (IAM refuses a trust in a role that does not exist); or later, updating only that parameter of the stacks and StackSets found, each confirmed. A StackSet's stack in a member account is never updated, since the StackSet would undo it.
- **The role's name** is the user's (`PROFILE=ROLE`), since the trusts name it. The instances' role keeps the list of cactus role names it may assume, so separate setups add to it.

## Keeping the instance to the user

### No Systems Manager

Systems Manager authenticates with IAM alone, with no second factor to add. Anyone the account allows Session Manager, Run Command or an automation on an instance could read what it holds. So the instance has none. Weighed and dropped: just-in-time node access adds approvals only once standing permissions are removed, for sessions only, at the organization's level; WorkSpaces has a login of its own, but its directory's administrators can reset it.

### A key as the second factor

The computer reaches the instance by SSH through the EC2 Instance Connect Endpoint: IAM authorizes the tunnel to port 22, and sshd accepts only the key made for the session (its public half in the user data).

- **Debian, not Ubuntu:** Ubuntu's image has a Systems Manager agent. In a test account whose Quick Setup attaches an instance profile, it registered two seconds after boot and received the account's commands before the user data could remove it.
- **No other way in:** the first boot removes any agent and any EC2 Instance Connect key lookup an image brings, and the computer checks over SSH that none is left, nor any other key, before sending anything. If one is, it sends nothing and says so.
- **The host key** is trusted on first use, through a tunnel only AWS authorizes. Every forwarding is refused, so the instance cannot reach back into the computer.

### The disk key

The disk is encrypted with a KMS key of the user's own (`diskkey.py`), whose policy has three statements:

- **The owner,** every action: the principal whose ARN matches the user's role and, in a permission set, whose `aws:userid` ends with the user's session name.
- **EC2's Spot service,** what EC2 needs to restart an interrupted instance, only with `remote.spot`.
- **The account,** through IAM: reading the key and scheduling or cancelling its deletion. Never using, granting or changing it.

The principal is `*`, narrowed by conditions on the ARN's text. A named principal would be stored as the id of the permission set's role, which Identity Center may make again. The conditions also need no IAM permission on the user's side. Starting an instance with such a volume needs `kms:CreateGrant`. So nobody else can start it with other user data, or attach or copy the volume.

**The spot residual.** The Spot service's access cannot be scoped to one instance: a snapshot keeps the volume's encryption context, so KMS cannot tell "restart this volume" from "read a snapshot of it". So a principal allowed to run spot instances could have the Spot service read the disk. On demand needs no such access, and the owner's own StartInstances brings the instance back. Either way, the account's admins cannot:

- use the key directly;
- create a volume with it;
- launch an on-demand instance with it.

They can snapshot the live volume, through EC2's grant, but not read the snapshot.

### User data, the alias, what is left to the account

- **User data someone else changes:** whoever may stop the instance may change its user data, which cloud-init runs as root at boot. So the first boot disables cloud-init for later boots. Before every restart the computer checks the user data's SHA-256 against the launch's, and after it checks again that no other way in appeared.
- **The key's alias** is made from the user's name, which anyone in the account could make first, on their own key with a grant no later policy removes. So the computer remembers the keys it made and refuses an alias whose key it did not make.
- **Left to the account, on purpose:** stopping, terminating and deleting the key. A user who is cut off must not leave costs running, and none of these reads anything: stopping clears the memory, and the disk is unreadable without the key.
- **A session profile in the instances' account** could otherwise stop its host, open its security group, delete the endpoint, schedule the key's deletion, change the companion's page, or pass the instances' role to an instance of its own. Its session policy denies EC2, EC2 Instance Connect (keys pushed to an instance or its serial console), KMS and CloudFront on what carries the `cactus:remote` tag, changes to that tag, S3 and CloudFormation on the companion's bucket and stack, and `iam:PassRole` on the instances' role. Local sessions get them too, in every account this computer's records show running instances or hosting the companion. The statements are merged to leave room in the 2048-character inline policy. Left over: CloudFront's response-headers policy and origin access control cannot be tagged; and an instance profile known only by its ARN is taken to hold a role of the same name, so a role named otherwise is not covered by the `iam:PassRole` deny.

## What the instance holds

| Where | What |
|---|---|
| Its home (EBS, the user's key) | The cactus package, the session's config, the folder's snapshot, the records |
| `/run/cactus/<id>` (memory) | The source credentials and the AWS config that reads them; the mobile sign-in's sealing key, token and role credentials; git tokens, an editor CLI's API key, the session bot's token, the pairing and the authenticator seed |
| The agent's home (EBS) | The agent's login, deleted at the end |

## The files

What comes back is hostile input. The records are unpacked into a new directory and only then put in place, so a link left in an old session's directory is never written through. A session id the computer already has is refused, sizes are capped, and text shown on the terminal loses its control characters.

The folder moves by git, through a shadow repository outside it, so any folder works and a repository is never touched. On the instance, git's data stays beside the folder (`repo.git`, not mounted in the container): the agent gets files with no `.git` it could rewrite, committed from outside at the end, and is told its changes come back as files. The result comes back as a commit on top of the snapshot. Applying it is a conflict, and goes to a new folder, when it would put a directory where the folder has a file never sent or a link. Git runs with no system, global or folder configuration, and no hooks.

To carry a local session on, the computer runs the plan's checks, asks, and only then stops it and sends its newest transcript. Only the workspace's latest session can be carried on. The containers open the folder at the same path on both machines, so the transcript has the same place in the agent's home and the first remote turn resumes it.

## Templates and new folders

A session on a new folder sends nothing of the computer's: its snapshot is an empty commit, and the folder exists on the computer only once the work is back.

- **Repositories are cloned on the instance, outside the container,** by the host's git: no system or global configuration, no hooks, no submodules, HTTPS only, a `git.credentials` token only for its own host and the repositories its `remotes` name. Only the files go into the folder, as for any folder, so the agent never gets a `.git` to rewrite and a repository's hooks never run. The clones make the session's base snapshot: what comes back is the agent's work on them.
- **Back on the computer,** each repository is cloned again with the user's own git, at the commit the instance cloned (hooks off, no local transports), and git writes the agent's changes over it, refusing a path through a symbolic link. The user reviews them as uncommitted changes of a repository they know. A clone that fails leaves the files without git, never a half-made repository.
- **Images of the account's own only:** a template's `base` is Debian's public parameter, or an image checked at every start to be owned by the instances' account and of the instance's architecture. An image shared with the account or made public is refused whatever its id, as Set up's image is used only by the id the computer recorded. The first boot and the computer's check that no other way in is left apply to it as to Debian's.
- **No repository in an image:** Set up's image for a template holds its base and tools images, nothing of the user's. An image outlives the sessions, under the account's EBS key: code or tokens baked in would outlive them too.
- **The setup command** runs in the container, as the agent's user: no more reach than the agent. Its failure is told, not fatal.

## Usage limits and carrying a session on

### Waiting on the instance

A remote session whose agent reaches its usage limit waits for the reset on its running instance, its idle end held, rather than stopping and starting again. The usual limit is a 5-hour window, so the wait costs a few hours of the instance at most. And the instance holds the session's secrets in memory only (credentials, tokens, the bot's token): a stop wipes them, and only the computer can send them again. Past `remote.max_hours` it does not wait: the time limit holds whatever happens, and the session ends as usual, to be carried on later.

The limit is read from the journal's transcript copies, as for a local session ([Usage limits](overview.md#usage-limits)), and from the failed turn's own output for an agent whose transcript says nothing.

### Carrying a session on

A run that ended leaves its work and conversation on the stopped instance. Continuing it is a start without the folder: the computer starts the instance, checks it as Bring back does (the user data's digest, no other way in), and sends what a start sends, new: the credentials, the session bot's re-keyed token, the logins, its time limit. Each run is a session of its own on the instance, which keeps their list, so Bring back brings every run's records.

A continuation at a time is the computer's to start, from its schedule (`~/.cactus/schedule.json`), run by the Web UI's server or `cactus schedule run`, one per computer by a lock. A job up to a day late runs and says so; later it is missed, since what the user wanted then may no longer hold. Nothing is decided at run time that the user did not decide when scheduling: the plan is the settings', and the checks run all the same.

Starting it from AWS was weighed and dropped:

- **EventBridge Scheduler, or a Lambda,** would start the instance. Whoever creates the schedule needs credentials in the instances' account that the instance never gets. The scheduler's role would need a grant on the disk key, which answers only to the user (the [spot residual](#the-disk-key) aside): a second principal able to start the instance, the very thing the key rules out.
- **A stopped instance has no secrets left** to resume with: credentials, tokens and pairing lived in memory, and only the computer can send them again. Hibernation would keep them, by writing the memory to the disk.
- **Spot's "valid from"** applies to a new request only: it cannot start an existing stopped instance later.

## The mobile channel

Telegram, through a module with a two-step pairing (shared by the terminal and the Web UI) and five operations: send, receive, acknowledge a button, clear buttons, delete. The host always opens the connection (long polling), so there is no listener or webhook anywhere. Slack was weighed and dropped: one service is enough, and Slack without Socket Mode had no buttons.

### Two kinds of bot

A bot's token is all it takes to act as the bot: read and write its chats, and open any page as its Mini App, where that bot's device storage (SecureStorage, DeviceStorage: per bot, not per page) is readable. So what reaches an instance must be worth little elsewhere, and what protects the sign-in stays on the computer.

- **The cactus bot,** made by the user, with Bot Management Mode on. Its token never leaves the computer. It sends local notifications, is the companion, and manages the session bots.
- **Session bots** (Telegram's managed bots), one per remote session, whose token alone goes to the instance. Made by a tap in the cactus chat when no free one is left: Telegram's own window asks the user to confirm. Kept in a pool, since the Bot API can make and re-key managed bots but not delete them.

Before every session, the computer replaces the bot's token, resets what an old token could set (webhook, menu button, name, description) and restricts the bot to its owner. When the work is back, or the instance gone, the token is replaced again. A bot whose session is no longer open is free, so a missed release costs only a later rotation.

A session bot's token gives access to that session's chat while it runs. It gives no page that can read the companion's storage: any page the session bot opens gets that bot's own, empty storage. Each session has its own chat because a bot's updates have one reader at a time. Bots other Telegram users make through the management link are ignored: only bots the paired account made join the pool.

### A transport, not an authority

- **Who is read:** only the paired account, in its private chat.
- **Approvals by risk:** a low-risk request by a button whose random nonce names the request as shown. A high-risk one only with an authenticator code, whose seed is made on the computer and never sent through the channel, and only until five wrong codes, or whoever holds the chat could try codes until one matches.
- **One code, one request:** the code is sent in reply to the request's message, or with its short name (`r1`, never reused), so it cannot approve a request that arrived meanwhile. The authenticator is on as soon as it is set up. Taking access away works from the channel alone.
- **Codes leave the chat:** one seed serves every remote session, so a code is single-use only within its own; every message carrying one is deleted. A missing or reused code does not count as wrong.
- **Short messages:** each names its subject in its first line (`r1`, `t2`, the folder's name). What an answer applies to comes first (profile, statements or hosts, warnings, findings), one statement per line; the agent's reason and calls follow, cut to 300 characters each. An approval applies to what was shown, so what still does not fit, or what a credential mask hides (a key's BEGIN line masks all that follows, which the agent can place), can only be denied from the phone. `NotAction` and `NotResource` are shown as such (*NOT actions*). Times are the computer's time zone, which the Bot API does not tell about the phone.
- **The agent's words:** control characters (line and paragraph separators too) removed, every dotted name and IP defanged (any top-level domain, short links included), slashes made inert so nothing reads as a command, credentials masked. The agent is told its replies go there.
- **Commands** live in `/help` and the buttons.
- **No redirects:** requests to Telegram never follow one, since they carry the token.
- **Sign-in links:** a sign-in address or AWS sign-in link sent to the chat is deleted at once, with a warning.

**Voice messages** are fetched only from the paired account and Telegram's own host, and transcribed on the instance by faster-whisper, installed at boot, so the audio goes to no other service.

### Commands in the cactus chat

`channel.commands` makes the cactus chat a remote control for the computer, read by the computer alone.

- **Long polling only:** the cactus bot's token stays on the computer; there is no webhook, Lambda or listener. With the computer off or asleep, the chat waits.
- **One reader at a time:** Telegram answers one `getUpdates` at a time, and what one reader acknowledges is gone for the others. A lock in the channel's directory, shared with pairing and the making of session bots, keeps the commands from taking their updates: the commands skip a turn while another holds it.
- **By risk, as in a session's chat:** resuming a local session at its limit starts nothing new, so a button does it. Starting an instance costs money and sends it the user's credentials, so it needs an authenticator code, sent in reply to the plan the chat showed and approving that plan only. Without an authenticator it is refused; five wrong codes end it for that process.
- **The settings decide what starts:** the chat picks a remote session, a template and a task, never profiles, policies or permissions. What it shows of a session (an error, a folder's name) is shown as untrusted text.

## Signing in on the mobile device

Before the user's credentials end, the session asks for an IAM Identity Center sign-in in the companion, the cactus bot's Mini App. It does what `aws sso login` does, and hands the instance the CLI's token cache.

### The phishing problem it avoids

A device-code sign-in started by the instance was weighed and dropped. The instance would send the user a sign-in link with a code, exactly what device-code phishing sends, and approving it gives the token to whoever started it. Identity Center's device authorization is also not reachable from a web page (no CORS). The companion acts on no link it cannot authenticate, opens only the portal it was paired with, and starts the sign-in on the device; the code returns to the page that started it and is useless without its PKCE verifier. What remains is social, and the chat's rule, the deleted links and the phrase narrow it.

### The flow

1. **Pairing, once:** the companion scans the computer's QR code with Telegram's scanner. It holds a 32-byte key shared with this computer, and the portals of the AWS config (start URL, region). The companion keeps it with the user's phrase in the cactus bot's SecureStorage (the device's keychain), or DeviceStorage on a client without one, never in the page's own storage, which any bot opening the page would share.
2. **The request:** at launch the computer draws a nonce and makes a request for the session's end, portal and session bot, authenticated with an HMAC of the shared key. The cactus bot sends it as a *Sign in* button's address; the instance cannot, having no cactus bot token. The session's chat says where to tap and gives the request as text too. The computer derives the session's sealing key from the shared key and the nonce (HKDF) and sends the instance only that.
3. **The sign-in:** the companion registers a public OAuth client and signs in with the authorization code and PKCE, the verifier never leaving the page. Identity Center allows such clients only a loopback redirect, so the browser ends on `http://127.0.0.1/...` and the user pastes that address back.
4. **The reply:** the token cache, compressed and sealed (AES-256-GCM, the nonce as associated data). The companion opens the session bot's chat the request named, the user sends it there, and the instance reads it over its own connection and deletes the message.
5. **The instance** checks the portal, then that the role credentials match the identities the profiles had on the computer (GetCallerIdentity), or logs the token out. It then behaves as the CLI: `credential_process` calls GetRoleCredentials and refreshes the token near its end, under a file lock. When it can no longer renew, it asks for a new sign-in. A new sign-in is checked before it replaces the old one, and none is taken after a revoke. `/revoke` and the session's end log it out, ending its refresh token.

### Why the token goes to the instance

Identity Center's GetRoleCredentials refuses origins other than its own portal, so a page cannot turn the token into role credentials. The token is the CLI's (`sso:account:access`): every account and role the user has in that Identity Center. It stays in the instance host's memory, out of the container. The role way avoids it.

### Whose Mini App

Only the cactus bot's buttons open the companion: its menu button in the paired chat, a pairing button, a sign-in button per session, all sent by the computer. That keeps the pairing key and phrase to the real page. A session bot, or anyone with its token, can open the same page or a look-alike, but with the session bot's own storage, which holds no pairing and no phrase. So one bot made by hand is enough.

### Its hosting

Telegram opens a Mini App only from an HTTPS address, so the page must be served, and whoever can change it reads the pairing at the next opening. The page is one file, its script inline and allowed by its hash in the content security policy. The policy also allows Telegram's own script, from `https://telegram.org` (its Mini App script). It lives in the `remote.profile` account (`templates/cactus-companion.yaml`, `deploy.py`): a private S3 bucket with Block Public Access and every version kept, readable only by CloudFront through an Origin Access Control. CloudFront serves it over HTTPS with security headers that let only Telegram frame it.

Cactus records the SHA-256 and the bucket's version of the page it sends. Before any button that opens the companion, the computer fetches the page (no redirect) and compares:

- **An older release's page it sent** is replaced silently: an update of cactus.
- **Anything else** (other content, a newer bucket version, an address other than the paired one or outside `cloudfront.net`) opens no button: it may have read the pairing, so the user pairs again with a new key. The bucket refuses access points, so the sessions' deny on its ARN holds.
- **This release's page in a newer version** (another computer sharing the profile, after its update or new key) is said so plainly, but still needs a new key: what was served in between is unknown.
- **A new key** records the page only after the key is made, so a pairing that fails half-way leaves the next check failing, not the old key trusted.

What remains:

- **The version check can be reset:** a principal allowed `s3:DeleteObjectVersion` on the bucket can delete newer versions, so the recorded one is current again.
- **The check is the computer's view at one moment,** not what the phone is served.
- **A change between the check and the opening** (the menu button set at pairing, a *Sign in* tapped later), by a principal allowed to change the bucket or distribution: the agent's sessions there are denied it, and the account-only-yours rule keeps the rest out.

Restricting who can load the page would protect nothing: it holds no secret.

Hosts weighed:

- **Telegram Serverless** (`https://app<id>.tgcloud.ai/`) adds no party to trust, but is, as of this writing, a closed beta behind a waitlist. If it becomes generally available, it can be offered under the same check.
- **A public S3 bucket** named by the object's version, whose bytes S3 never changes: the strongest integrity, but a public bucket, which Block Public Access often forbids.
- **Chosen:** the private bucket behind CloudFront needs no new account to trust and costs cents; the per-button check bounds integrity to the window before opening.

## Not done, on purpose

- **No Lambda, queue or scheduler to wake a stopped instance:** it would need credentials and a grant on the disk key that the user alone holds, the bot token in one more place, and a stopped instance has no secrets left to resume with. The computer's schedule continues it instead ([Carrying a session on](#carrying-a-session-on)).
- **No network made by surprise:** only through Set up, which the user confirms, and a NAT gateway kept only when ticked.
- **No Teams:** its bots need a public endpoint.
- **No cactus code anywhere but the computer and the instance:** no Lambda, webhook or hosting that runs logic; only the companion's static page is served. A bot Serverless hosts gets a Telegram webhook, which would stop the cactus bot's long polling: another reason the page is not hosted on the cactus bot.
- **No reply sent by the companion:** a Mini App can send data only to its own bot, which only the computer reads, and the computer may be off. So the user pastes the sealed reply.
