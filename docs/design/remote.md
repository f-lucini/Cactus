# Remote sessions

How a session runs on an EC2 instance and reaches your phone, and why. The user guide is [Remote sessions](../remote.md).

## The host moves with the container

A session is two parts: the **host** decides (it assumes the roles, renews the credentials, answers the requests, keeps the journal), the **container** runs the agent, and everything it writes is hostile input. They talk through directories on one machine. Moving only the container would leave the host on a computer that sleeps, so the whole host moves: the instance runs the same `Session` code, with no editor, and the agent's CLI takes one turn per instruction (`claude -p --resume`, `codex exec resume`), under the same managed settings, hooks and `allowed_tools`. The editor never matters: with Cursor or Kiro the configured agent runs.

The computer decides before the instance exists: it loads the config, expands the profiles, takes the folder's snapshot, and sends the resolved config as JSON with its file paths replaced by the copies it sends.

## The account, the network, the instance

The instances run in the account of `remote.profile`, normally a sandbox account. Nothing has to be deployed there: the user names a private subnet and an instance profile with Systems Manager, and cactus makes its security group (no inbound rule; out on 443 and 80) at the first start. `cactus setup remote` can deploy them instead, a VPC included, whose NAT gateway cactus runs only while a remote instance exists (it is billed by the hour, used or not).

- **No public address, ever:** a user's subnet whose default route goes to an internet gateway is refused, as is a security group with an inbound rule.
- **No trust between accounts:** no role of the session's accounts trusts the instance; it gets the session's *source* credentials from the computer.
- **Spot by default:** a persistent request that stops the instance when interrupted, so its disk and work stay. The request is cancelled on every way out (before termination, or when the instance is found gone), or it would start a new one. The time limit and the metadata block are set again at every boot; a session whose process did not survive is finished by the next *Bring back* (`remotehost finalize`).
- **The metadata service:** IMDSv2 only, hop limit 1, and a `DOCKER-USER` rule: the containers never reach the instance role (which can only use Systems Manager anyway).

When the session itself uses a profile of the instances' account, its credentials could reach the instance's host from the container. Systems Manager runs commands in ways authorized against something else than the instance (an automation, an association, a maintenance window), so those profiles' session policy denies its ways to run anything in the whole account, with Instance Connect, and every EC2 action on whatever carries the `cactus:remote` tag (the instance, its volume, its network interface, the security group); the tags themselves cannot be changed.

## What the instance holds

| Where | What |
|---|---|
| Its home (encrypted EBS) | The cactus package, the session's config, the folder's snapshot, the session's records |
| `/run/cactus/<id>` (memory) | The source credentials and the AWS config that reads them, git tokens, the bot token, pairing and authenticator seed |
| The agent's home (EBS) | The agent's login, copied where the agent reads it, deleted at the end |

The source credentials are temporary only: a permission set's, a role's, or an IAM user's session token. The SSO login stays on the computer. The instance's profiles read them through `credential_process`. When they end, the agent goes on without AWS, unless `end_with_credentials`. Everything secret is deleted when the session ends, and the instance stops (clearing memory).

## Reaching it, and the files

SSH inside a Session Manager session (`AWS-StartSSHSession`), authenticated by AWS as `remote.profile`. EC2 Instance Connect pushes the session's key for 60 seconds before each connection. Every forwarding is refused, so the instance cannot reach back into the computer.

The folder moves by git through a shadow repository outside it: any folder works, and a repository is never touched. Secrets and large files are left out and listed. The result comes back as a commit on top of the snapshot. It is applied only where the folder has not changed the same files; otherwise it goes to a new folder. Git runs with no system, global or folder configuration, and no hooks.

To carry a local session on, the computer stops it and sends its newest transcript. The containers open the folder at the same path on both machines, so the transcript has the same place in the agent's home, and the first remote turn resumes it.

## The phone channel

Any service is a module with a pairing (two steps, shared by the terminal and the Web UI) and five operations: send, receive, acknowledge a button, clear buttons, delete. The connections are always opened by the host, so there is no listener and no webhook:

- **Telegram:** long polling.
- **Slack:** polling the direct conversation, with the Web API only. No Socket Mode, so no buttons: every message names its text commands, with `!` since Slack keeps `/` for its own. Slack's markup characters are always escaped.

The channel is a transport, not an authority:

- **Who is read:** only the paired account, in its private conversation.
- **Approvals by risk:** a low-risk request is approved by a button whose random nonce names the request as shown. A high-risk one only with an authenticator code, whose seed is made on the computer and never sent through the channel. Taking access away works from the channel alone.
- **The agent's words:** sanitized and marked: control characters out, every name with a dot and every IP defanged (any top-level domain, short links included), slashes made inert so nothing reads as a command, credentials masked. The agent is also told its replies go there. Requests to the service never follow a redirect, since they carry its token.
- **Retention:** bot chats are not end-to-end encrypted, so the replies can be left out (`agent_replies`).

**Voice messages** (`channel.voice`) are fetched only from the paired account, and only from the service's own host. They are transcribed on the instance by faster-whisper, whose model is installed at boot, so the audio goes to no other service. The text reaches the agent only after `/y`.

**`/renew`** (off by default) runs an IAM Identity Center device sign-in on the instance, asked with an authenticator code. Its token is used once for the permission sets' credentials, then signed out. The page is AWS's, so the defense against device-code phishing is the user's rule: open a link only right after your own `/renew`.

## Not done, on purpose

- **No Lambda or queue to wake a stopped instance:** it would need a public endpoint and the bot token in one more place, and a stopped instance has no secrets left to resume with.
- **No Teams:** its bots need a public endpoint.
