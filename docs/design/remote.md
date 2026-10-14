# How remote sessions work

How a session runs on an EC2 instance and reaches the user's mobile device, and why. The user guide is [Remote sessions](../remote.md).

## The host moves with the container

A session is two parts: the **host** decides (it assumes the roles, renews the credentials, answers the requests, keeps the journal), the **container** runs the agent, and everything it writes is hostile input. They talk through directories on one machine. Moving only the container would leave the host on a computer that sleeps, so the whole host moves: the instance runs the same `Session` code, with no editor, and the agent's CLI takes one turn per instruction (`claude -p --resume`, `codex exec resume`), under the same managed settings, hooks and `allowed_tools`. With Cursor or Kiro and no agent, their own CLI runs instead, installed in the container at the start and signed in with an API key. Cactus does not see its tool calls, so the host keeps each instruction and reply in the session's records, and refuses `allowed_tools` it could not enforce.

**The agent's permissions** (`remote.agent_permissions`) are a setting of their own because nobody is there to answer a prompt. Locally the agent asks in the editor; a CLI run without a terminal refuses what it would have asked. So each CLI gets a mode that never prompts: file edits and `cactus-perm` (`edits`), or every tool (`all`), in each CLI's own terms (Claude Code's permission mode, Kiro's trusted tools, Cursor's `--force`; Codex never asks in a container it is told is its sandbox).

`ask` puts the user back where the prompt was, on the mobile device. Every tool call already stops at the journal's hook (`cactus-record`), which waits for the host to record it; for a call that would need a prompt, the host answers *hold* instead, and the hook waits up to 15 minutes. The host asks in the chat; the answer comes back to the hook as an *allow*, printed as Claude Code's own `permissionDecision` (which skips its prompt; its deny rules still apply), or as a refusal with its reason, which the agent reads. The hook refuses by itself before its own timeout, since a hook that times out lets the call through. *Always* allows the tool, every call of it (every shell command, say), for the rest of the session: it first allowed the same exact command only, and asking again about each new command was more than anyone answers on a phone. The editors' CLIs run no hooks headless, so `ask` is refused for them. Anyone holding the chat can allow commands in the container, as they can allow low-risk AWS requests by a button: the container, the session policy and the egress allowlist stay the limits.

The computer decides before the instance exists: it loads the config, expands the profiles, takes the folder's snapshot, and sends the resolved config as JSON with its file paths replaced by the copies it sends.

## The account, the network, the instance

The instances run in the account of `remote.profile`, best a sandbox account of the user's own, in the subnet the user names: cactus creates no network. The subnet needs a way out (its NAT gateway); a subnet whose default route goes to an internet gateway is refused unless the user allows it (`remote.public_subnet`, off by default). Behind a NAT nothing can reach the instance from the internet whatever its security group allows, which is why private is the default. In a public subnet the instance gets a public IPv4 address (never an IPv6 one), and the internet is kept out twice: by the security group, checked at every start to let in SSH from the endpoint's group and nothing else, and by a firewall rule on the instance, set at every boot, that drops SSH from anywhere but the endpoint's subnet (the endpoint connects from its own private address), so a security group someone opens later still does not expose sshd. At the first start cactus makes, and keeps, the instances' security group (out on 443 and 80; in, SSH from the endpoint's group only), the VPC's EC2 Instance Connect Endpoint (one per VPC, free) and the user's disk key. A VPC's own endpoint is used as it is; when none of its groups lets SSH out to the instances (to their group, or to a range holding their subnet), that one rule is added to its first group for the session, recorded in the session's state, and removed when the instance is terminated, unless another session of the computer still needs it.

**What is kept, and Clean up.** The endpoint takes minutes to make and costs nothing, and the groups cost nothing: they stay for the next sessions. The disk key costs about a dollar a month. Clean up lists what carries the `cactus:remote` tag in the account and region, and removes it only when nothing needs it: never an instance this computer has work on or did not start, never the endpoint or the groups of a VPC where such an instance remains, and the key only when no disk is encrypted with it (another computer of the user's may have a stopped instance), its deletion scheduled at the minimum, seven days, with its alias deleted at once so the next session makes a new key rather than adopt one in deletion. Nothing is removed by itself: the user sees the list, with the costs, first.

- **Stopping:** a session ends by itself (idle, its time limit, `/stop`) by committing its work and stopping the instance, so only its disk is left to pay. Stopped from the computer, it does not stop the instance: the computer is fetching the work through it, and it stops the instance itself once everything is back (the fetch's own time limit, an hour, covers a computer that went away).
- **Spot by default:** a persistent request that stops the instance when interrupted, so its disk and work stay. The request is cancelled on every way out (before termination, or when the instance is found gone), or it would start a new one. The time limit and the metadata block are set again at every boot; a session whose process did not survive is finished by the next *Bring back* (`remotehost finalize`).
- **The metadata service:** IMDSv2 only, hop limit 1, and a `DOCKER-USER` rule: the containers never reach the instance's role, when it has one.

## The credentials

**The user's** (default): no role of the session's accounts trusts the instance. It gets the user's temporary *source* credentials from the computer (a permission set's, a role's, or an IAM user's session token; the SSO login stays on the computer), read through `credential_process`, and they end with the user's session.

**Renewed from the mobile device** (`remote.mobile_signin`, off by default: the safer way is a long enough permission set session, signed in before the start, since this sign-in reaches every account of the user's Identity Center): before those end, the session asks for an IAM Identity Center sign-in on the user's mobile device and gets a token of its own (see *Signing in on the mobile device*). `credential_process` then gives that token's role credentials, and the computer's until there is one.

**The instances' role:** the cactus role of each account trusts the instances' role (a separate statement of its trust policy, `session-*` sessions with a source identity only, SetSourceIdentity apart), so the instance's host assumes it with its own credentials, renewed by the metadata service, and nothing of the user's leaves. The source identity is what the computer stated at the start: anything on the instance's host could state another, which is why that role must be cactus's alone, and why the report marks a source identity whose AssumeRole caller is an instance's role as stated, not proven. The trust is set up by whoever deploys the cactus role: in the same plan, the instances' role first (IAM refuses a trust in a role that does not exist), or later, by updating only that parameter of the stacks and StackSets found by their parameters, each one confirmed; a StackSet's own stack in a member account is never updated, since the StackSet would undo it. The role keeps the name the user gives (`PROFILE=ROLE`), since the trusts name it, and the list of cactus role names it may assume, so separate setups add to it. Only this way gives the instance a role.

## Keeping the instance to the user

**No Systems Manager.** Systems Manager authenticates with IAM alone: there is no second factor to add, and anyone the account allows Session Manager, Run Command or an automation on an instance could read what it holds. Just-in-time node access adds approvals only once the standing permissions are taken away, for sessions only, at the organization's level; WorkSpaces has a login of its own, but its directory's administrators can reset it. So the instance has no Systems Manager at all.

**A key as the second factor.** The computer reaches the instance by SSH, with a key made for the session (the public half in the user data), through the VPC's EC2 Instance Connect Endpoint: IAM authorizes the tunnel to port 22, and sshd accepts only that key. The instance runs Debian, whose image has no Systems Manager agent. Ubuntu's has one: in a test account whose Quick Setup attaches an instance profile to new instances, it registered two seconds after boot and received the account's commands before the user data could remove it. Nothing of the user's was there yet, but a command in that window could have left something behind. The first boot still removes any agent and any EC2 Instance Connect key lookup an image would bring, and the computer checks over SSH that none is left, nor any other key, before it sends anything. The host key is trusted on first use, through a tunnel only AWS authorizes. Every forwarding is refused, so the instance cannot reach back into the computer.

**The disk** is encrypted with a KMS key of the user's own (diskkey.py). Its policy has three statements:
- **the owner**, every action: the principal whose ARN matches the user's role and, in a permission set, whose `aws:userid` ends with the user's session name, so others with the same permission set are kept out;
- **EC2's Spot service**, the actions EC2 needs, to restart an interrupted instance;
- **the account**, through IAM, reading the key and scheduling (or cancelling) its deletion only: never using it, granting it or changing its policy.

The principal is `*` narrowed by conditions on the ARN's text rather than the role itself: a principal would keep the id of a permission set's role that Identity Center makes again, and the policy needs no IAM permission on the user's side. Starting an instance with such a volume needs `kms:CreateGrant` on the key, so another principal can neither start the stopped instance with other user data, nor attach or copy the volume.

**User data someone else changes.** Whoever may stop the instance may also change its user data, which cloud-init runs at boot, as root; the owner's own start (Bring back), or the Spot service's after an interruption, would then run it. So the first boot disables cloud-init for every later boot, and the computer checks, before it starts the instance again, that its user data is still the one it launched with (a SHA-256 kept in the session's state); after the start, it checks again that no other way in appeared before it reads anything.

**The key's alias.** The computer looks for the key under an alias made from the user's name, which anyone in the account could make first, on a key of their own with a grant of their own that no later policy removes. So the computer remembers the keys it made, and refuses an alias whose key it did not make, rather than adopt it.

**What is left to the account, on purpose.** Stopping and terminating the instance, and deleting the key, stay with whoever the account allows. A user who is cut off (a login lost, a permission set removed) must not leave costs running, and none of these reads anything: stopping clears the memory where the secrets are, and the disk cannot be read without the key. Whoever ends it cancels the persistent spot request first, or it starts a new instance.

**A session profile in the instances' account** lets the agent act in the account of its own host. Nothing there lets it in, but its session could stop or terminate the host, open its security group, delete the endpoint the computer comes back through, or schedule the deletion of the user's key. So those profiles' session policy denies every EC2 and KMS action on what carries the `cactus:remote` tag, and changes to that tag; the agent's other work in the account is untouched.

## What the instance holds

| Where | What |
|---|---|
| Its home (EBS, the user's key) | The cactus package, the session's config, the folder's snapshot, the session's records |
| `/run/cactus/<id>` (memory) | The user's source credentials and the AWS config that reads them; the mobile sign-in's sealing key, then its token and the role credentials it gave; git tokens, an editor CLI's API key, the bot token, pairing and authenticator seed |
| The agent's home (EBS) | The agent's login, copied where the agent reads it, deleted at the end |

Everything secret is deleted when the session ends, and the instance stops (clearing memory).

## The files

**What comes back** is hostile input like everything the container wrote. The session's records are unpacked into a new directory and only then put in place, so a link left in an old session's directory is never written through; a session id the computer already has is refused, the sizes are capped, and the text shown on the terminal loses its control characters.

The folder moves by git through a shadow repository outside it: any folder works, and a repository is never touched. Secrets and large files are left out and listed. The result comes back as a commit on top of the snapshot. It is applied only where the folder has not changed the same files; otherwise it goes to a new folder. Git runs with no system, global or folder configuration, and no hooks.

To carry a local session on, the computer stops it and sends its newest transcript. The containers open the folder at the same path on both machines, so the transcript has the same place in the agent's home, and the first remote turn resumes it.

## The mobile channel

Telegram, through a module with a pairing (two steps, shared by the terminal and the Web UI) and five operations: send, receive, acknowledge a button, clear buttons, delete. The host always opens the connection (long polling), so there is no listener and no webhook, on the computer or on the instance. Slack was tried and dropped: one service is enough to follow a session, and Slack without Socket Mode had no buttons.

The channel is a transport, not an authority:

- **Who is read:** only the paired account, in its private conversation.
- **Approvals by risk:** a low-risk request is approved by a button whose random nonce names the request as shown. A high-risk one only with an authenticator code, whose seed is made on the computer and never sent through the channel, and only until five wrong codes: whoever holds the chat could otherwise try codes until one matches. The code is sent in reply to the request's own message, which names the request (the app says which message a reply answers), or with the request's short name (`r1`, numbered in the order shown and never reused): a code typed for one request cannot approve another that arrived meanwhile. The authenticator is on as soon as it is set up. Taking access away works from the channel alone.
- **Short messages:** each says what it is about in its first line (`r1`, `t2`, the folder's name), and the commands live in `/help` and in the buttons; the full request is still shown, one statement per line, since an approval applies to what was shown. Times are the computer's time zone, sent with the session: the phone's is not something the Bot API tells.
- **The agent's words:** sanitized and marked: control characters out, every name with a dot and every IP defanged (any top-level domain, short links included), slashes made inert so nothing reads as a command, credentials masked. The agent is also told its replies go there. Requests to the service never follow a redirect, since they carry its token.
- **What it never asks for:** the bot says, at pairing, in `/help` and with each sign-in request, that it never asks in the chat for a password, a sign-in or MFA code, and never sends an AWS sign-in link. A sign-in address or an AWS sign-in link sent to the chat is deleted at once, with a warning.
- **Retention:** bot chats are not end-to-end encrypted, so the replies can be left out (`agent_replies`).

**Voice messages** (`channel.voice`) are fetched only from the paired account, and only from the service's own host. They are transcribed on the instance by faster-whisper, whose model is installed at boot, so the audio goes to no other service. The text reaches the agent only after `/y`.

## Signing in on the mobile device

Before the user's credentials end, the session asks for an IAM Identity Center sign-in in the *companion*, a Telegram Mini App the user hosts, which does what `aws sso login` does on a computer and hands the instance the CLI's token cache.

**The phishing problem it avoids.** A renewal by device sign-in, started by the instance and approved on the device, was tried and dropped: the instance would send the user a sign-in link with a code, which is exactly what device-code phishing sends, and approving it is enough to give the token to whoever started it. Identity Center's device authorization is also not reachable from a web page (no CORS). The companion never acts on a link it cannot authenticate, opens only the portal it was paired with, and starts the sign-in on the device; the code goes back to the page that started it and is useless without its PKCE verifier. What a phisher can still try is social (make the user sign in from the phisher's link and hand over the address it ends on), which the chat's rule, the deletion of sign-in links and the user's phrase narrow.

**The flow:**

1. **Pairing**, once: the computer shows a QR code and the companion scans it with Telegram's own scanner. It holds a 32-byte key shared with this computer, the portals of the AWS config (start URL, region) and the session chat's bot, and never goes through a chat. The companion keeps it in Telegram's SecureStorage (the device's keychain, per bot, not in Telegram's cloud), with the phrase the user chose.
2. **The request:** at launch the computer draws a nonce for the session and makes a request for its end and its portal. A Mini App link carries 64 characters at most, so the request is authenticated with an HMAC of the shared key rather than a signature. The computer derives the session's sealing key from the shared key and the nonce (HKDF), and sends the instance only that key.
3. **The sign-in:** the companion registers a public OAuth client and signs in with the authorization code and PKCE (the verifier never leaves the page). Identity Center allows such clients a loopback redirect only, so the browser ends on `http://127.0.0.1/...` and the user pastes that address back. Then the companion takes the token.
4. **The reply:** the token cache, compressed and sealed (AES-256-GCM, the nonce as associated data). The user sends it to the session's chat, and the instance reads it over its own connection: nothing comes in.
5. **The instance** opens the reply and checks its portal, then that the role credentials it gives are the identities the profiles had on the computer (GetCallerIdentity); otherwise the token is logged out. From then on it behaves as the CLI: `credential_process` asks GetRoleCredentials and refreshes the token near its end, under a file lock. When the sign-in can no longer be renewed, the chat is asked for a new one. `/revoke` and the session's end log it out, which ends its refresh token too.

**Why the token goes to the instance:** Identity Center's portal API (GetRoleCredentials) refuses origins other than its own portal, so a page cannot turn the token into role credentials. The token is the CLI's (`sso:account:access`, every account and role the user has in that Identity Center); it stays on the instance's host, in memory, out of the container. The role way avoids it.

**Two bots:** the session chat's bot token is on every instance, and a bot's token can make the bot open any page as its Mini App, where SecureStorage (per bot) would be readable. The companion is the Mini App of a second bot whose token nobody uses, so only the user, from BotFather, chooses its page; a companion link of the chat's own bot is refused. A sign-in is checked apart before it replaces the one before, and none is taken once the session's access was revoked.

**Its hosting:** Telegram opens a Mini App from an HTTPS address, never from files on the device, so the page has to be served. `cactus setup remote --companion` serves it from a private bucket of the user's account, read only by a CloudFront distribution, with the page's content security policy as a header and every version of its files kept. Restricting who can load it would protect nothing: anyone who opens the companion's bot loads it, the page holds no secret, and its pairing lives on the device. What it rests on is who can change it: the user's account, and Telegram's script, which it loads.

## Not done, on purpose

- **No Lambda or queue to wake a stopped instance:** it would need a public endpoint and the bot token in one more place, and a stopped instance has no secrets left to resume with.
- **No network of cactus's:** no VPC or NAT gateway is made; the instance goes in the user's subnet.
- **No Teams:** its bots need a public endpoint.
