# Remote sessions

How a session runs on an EC2 instance and reaches your phone, and why. The user guide is [Remote sessions](../remote.md).

## The host moves with the container

A session is two parts: the **host** decides (it assumes the roles, renews the credentials, answers the requests, keeps the journal), the **container** runs the agent, and everything it writes is hostile input. They talk through directories on one machine. Moving only the container would leave the host on a computer that sleeps, so the whole host moves: the instance runs the same `Session` code, with no editor, and the agent's CLI takes one turn per instruction (`claude -p --resume`, `codex exec resume`), under the same managed settings, hooks and `allowed_tools`. With Cursor or Kiro and no agent, their own CLI runs instead, installed in the container at the start and signed in with an API key. Cactus does not see its tool calls, so the host keeps each instruction and reply in the session's records, and refuses `allowed_tools` it could not enforce.

The computer decides before the instance exists: it loads the config, expands the profiles, takes the folder's snapshot, and sends the resolved config as JSON with its file paths replaced by the copies it sends.

## The account, the network, the instance

The instances run in the account of `remote.profile`, normally a sandbox account, in the subnet the user names: cactus creates no network. The subnet needs a way out (its NAT gateway); the user also names an instance profile with Systems Manager, and cactus makes its security group (no inbound rule; out on 443 and 80) at the first start. `cactus setup remote` can deploy a role for the instances, dedicated to cactus.

- **No public address, ever:** a user's subnet whose default route goes to an internet gateway is refused, as is a security group with an inbound rule.
- **The credentials, three ways.** The user way: no role of the session's accounts trusts the instance; it gets the user's temporary *source* credentials from the computer, and they end with the user's session. The phone way: the user signs in to IAM Identity Center on the phone when the session asks, and the instance gets a token of its own (see *Signing in from the phone*). The role way: the cactus role of each account trusts the instances' role (a separate statement of its trust policy, `claude-*` sessions with a source identity only, SetSourceIdentity apart), so the instance's host assumes it with its own credentials, renewed by the metadata service, and nothing of the user's leaves. The source identity is what the computer stated at the start: anything on the instance's host could state another, which is why that role must be cactus's alone. The trust is set up by whoever deploys the cactus role: in the same plan, the instances' role first (IAM refuses a trust in a role that does not exist), or later, by updating only that parameter of the stacks and StackSets found by their parameters, each one confirmed; a StackSet's own stack in a member account is never updated, since the StackSet would undo it. The instances' role has a name the user gives (`PROFILE=ROLE`) and keeps it, since the trusts name it; it keeps the list of cactus role names it may assume, so separate setups add to it instead of replacing it.
- **Spot by default:** a persistent request that stops the instance when interrupted, so its disk and work stay. The request is cancelled on every way out (before termination, or when the instance is found gone), or it would start a new one. The time limit and the metadata block are set again at every boot; a session whose process did not survive is finished by the next *Bring back* (`remotehost finalize`).
- **The metadata service:** IMDSv2 only, hop limit 1, and a `DOCKER-USER` rule: the containers never reach the instance role (which can only use Systems Manager anyway).

When the session itself uses a profile of the instances' account, its credentials could reach the instance's host from the container. Systems Manager runs commands in ways authorized against something else than the instance (an automation, an association, a maintenance window), so those profiles' session policy denies its ways to run anything in the whole account, with Instance Connect, and every EC2 action on whatever carries the `cactus:remote` tag (the instance, its volume, its network interface, the security group); the tags themselves cannot be changed.

## What the instance holds

| Where | What |
|---|---|
| Its home (encrypted EBS) | The cactus package, the session's config, the folder's snapshot, the session's records |
| `/run/cactus/<id>` (memory) | The user way's source credentials and the AWS config that reads them; the phone way's sealing key, then its token and the role credentials it gave; git tokens, an editor CLI's API key, the bot token, pairing and authenticator seed |
| The agent's home (EBS) | The agent's login, copied where the agent reads it, deleted at the end |

The user way's source credentials are temporary only: a permission set's, a role's, or an IAM user's session token. The SSO login stays on the computer. The instance's profiles read them through `credential_process`. When they end, the agent goes on without AWS, unless `end_with_credentials`. Everything secret is deleted when the session ends, and the instance stops (clearing memory).

## Reaching it, and the files

SSH inside a Session Manager session (`AWS-StartSSHSession`), authenticated by AWS as `remote.profile`. EC2 Instance Connect pushes the session's key for 60 seconds before each connection. Every forwarding is refused, so the instance cannot reach back into the computer.

The folder moves by git through a shadow repository outside it: any folder works, and a repository is never touched. Secrets and large files are left out and listed. The result comes back as a commit on top of the snapshot. It is applied only where the folder has not changed the same files; otherwise it goes to a new folder. Git runs with no system, global or folder configuration, and no hooks.

To carry a local session on, the computer stops it and sends its newest transcript. The containers open the folder at the same path on both machines, so the transcript has the same place in the agent's home, and the first remote turn resumes it.

## The phone channel

Telegram, through a module with a pairing (two steps, shared by the terminal and the Web UI) and five operations: send, receive, acknowledge a button, clear buttons, delete. The host always opens the connection (long polling), so there is no listener and no webhook, on the computer or on the instance. Slack was tried and dropped: one service is enough for the user to follow a session, and Slack without Socket Mode had no buttons.

The channel is a transport, not an authority:

- **Who is read:** only the paired account, in its private conversation.
- **Approvals by risk:** a low-risk request is approved by a button whose random nonce names the request as shown. A high-risk one only with an authenticator code, whose seed is made on the computer and never sent through the channel. Taking access away works from the channel alone.
- **The agent's words:** sanitized and marked: control characters out, every name with a dot and every IP defanged (any top-level domain, short links included), slashes made inert so nothing reads as a command, credentials masked. The agent is also told its replies go there. Requests to the service never follow a redirect, since they carry its token.
- **Retention:** bot chats are not end-to-end encrypted, so the replies can be left out (`agent_replies`).

**Voice messages** (`channel.voice`) are fetched only from the paired account, and only from the service's own host. They are transcribed on the instance by faster-whisper, whose model is installed at boot, so the audio goes to no other service. The text reaches the agent only after `/y`.


## Signing in from the phone

A remote session that has no credentials of the user's (`remote.credentials: phone`) asks for an IAM Identity Center sign-in on the phone. The user signs in in the *companion*, a Telegram Mini App the user hosts (`companion/`), which does what `aws sso login` does on a computer and hands the instance the CLI's token cache.

**The phishing problem it avoids.** A renewal by device sign-in, started by the instance and approved on the phone, was tried and dropped. The instance would send the user a sign-in link with a code, which is exactly what device-code phishing sends: the user could not tell the real request from a forged one, and approving it is enough to give the token to whoever started it. Identity Center's device authorization is also not reachable from a web page (no CORS). The companion instead never acts on a link it cannot authenticate, opens only the portal it was paired with, and the sign-in it makes starts on the phone.

**The flow:**

1. **Pairing**, once: the computer shows a QR code and the companion scans it with Telegram's own scanner. It holds a 32-byte key shared with this computer, the portals of the AWS config (start URL, region) and the session chat's bot. It never goes through a chat. The companion keeps it in Telegram's SecureStorage (the device's keychain), with the phrase the user chose.
2. **The request:** at launch the computer draws a nonce for the session and makes a request for its end and its portal. A Mini App link carries 64 characters at most, so the request is authenticated with an HMAC of the shared key rather than a signature. The computer derives the session's sealing key from the shared key and the nonce (HKDF), and sends the instance only that key.
3. **The sign-in, on the phone:** the companion registers a public OAuth client and signs in with the authorization code and PKCE (the verifier never leaves the page). Identity Center allows such clients a loopback redirect only, so the browser ends on `http://127.0.0.1/...` and the user pastes that address back. Then the companion takes the token.
4. **The reply:** the token cache, compressed and sealed (AES-256-GCM, the nonce as associated data). The user sends it to the session's chat, and the instance reads it over its own connection: nothing comes in.
5. **The instance:** it opens the reply and checks its portal. Then it checks that the role credentials it gives are the identities the profiles had on the computer (GetCallerIdentity); otherwise the token is logged out. From then on it behaves as the CLI: `credential_process` asks GetRoleCredentials and refreshes the token near its end, under a file lock. When the sign-in can no longer be renewed, the chat is asked for a new one. `/revoke` and the session's end log it out (Logout), which ends its refresh token too.

**Why the token goes to the instance:** Identity Center's portal API (GetRoleCredentials) refuses origins other than its own portal, so a page cannot turn the token into role credentials. The token is the CLI's (`sso:account:access`, every account and role the user has in that Identity Center). It stays on the instance's host, in memory, out of the container. The role way avoids it.

**Two bots:** the session chat's bot token is on every instance, and a bot's token can make the bot open any page as its Mini App, where SecureStorage (per bot) would be readable. The companion is the Mini App of a second bot whose token nobody uses, so only the user, from BotFather, chooses its page.

**Against phishing**, the device code's weakness is that approving is enough: the token goes to whoever started the sign-in, and the user cannot tell who did. In the companion's flow the code goes back to the page that started it, and is useless without that page's PKCE verifier; the page acts only on requests made with the computer's key, opens only the paired portal, and seals what it gets for one session. What a phisher can still try is social: make the user sign in from the phisher's own link and hand over the address the sign-in ends on. Three things narrow it. The bot never sends AWS sign-in links and says so (the chat rule, at pairing, in `/help`, with each request). A sign-in address or an AWS sign-in link pasted in the chat is deleted at once, with a warning. And the companion says that address goes nowhere but into it. A look-alike Mini App cannot show the user's phrase, kept in the companion bot's SecureStorage on the device (per bot, not in Telegram's cloud).

**What it rests on:** the hosted page, whoever can change it can change what it does with the sign-in; Telegram's apps, which hold the pairing; and the account that runs the instance, since whoever may use Session Manager, Instance Connect or its volume there can read the token while the session runs.

## Not done, on purpose

- **No Lambda or queue to wake a stopped instance:** it would need a public endpoint and the bot token in one more place, and a stopped instance has no secrets left to resume with.
- **No network of cactus's:** no VPC or NAT gateway is made; the instance goes in the user's subnet.
- **No Teams:** its bots need a public endpoint.
