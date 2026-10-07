# Remote sessions and the phone

How a session runs on an EC2 instance and reaches your phone, and why it is built this way. The user guide is [Remote sessions and your phone](../remote.md).

## The host moves with the container

Cactus splits a session in two. The **host** decides: it assumes the roles, renews the credentials every 45 minutes, answers the permission requests and keeps the journal. The **container** is where the agent runs, and everything it writes is hostile input. When the computer sleeps, the host sleeps with it. The credentials stop renewing and lapse within the hour, nobody answers the requests, and the journal's hooks refuse every tool call after 20 seconds.

Moving only the container (an ECS task, say) would not help: the host would still be on the computer. It would also break the channels between the two, which are directories on one machine: the credential files, the requests, the journal. So the whole host moves. A remote session runs the same `Session` code on an Ubuntu instance, with Docker and the Dev Containers CLI, and with no editor. On that machine the host and the container keep their relationship and their invariants unchanged.

The computer still decides before the instance exists. It loads the config and expands the profiles, the user confirms the policies, and it takes the folder's snapshot. Then it sends the session's resolved config, as JSON, with its file paths replaced by the copies it sends.

## An account of its own, no trust between accounts

The instances run in the account of `remote.profile`, normally a sandbox account. `cactus remote setup` deploys there:

- **an instance role** with `AmazonSSMManagedInstanceCore`: it can register with Systems Manager and do nothing else;
- **a security group** with no inbound rule, and outbound HTTPS and HTTP only (the package archive);
- **the network**, unless the user names a private subnet of theirs: a VPC whose instances live in a private subnet. An instance never has a public address: its way in is Session Manager, its way out a NAT gateway in a public subnet of its own. A NAT gateway is billed by the hour, used or not, so it is not part of the stack: cactus creates it when a session starts and deletes it, with its address, when the last remote instance of the VPC is terminated. A subnet of the user's must be private (no default route to an internet gateway) and have a way out.

No role in the session's accounts trusts the instance. The instance gets the session's *source* credentials from the computer. A cross-account trust would have let the instance assume a role whenever it liked, and it would have needed a change in every account the sessions use.

## What the instance holds, and for how long

| Where | What |
|---|---|
| Its home directory (encrypted EBS) | The cactus package, the session's config, inline policy files, the folder's snapshot and the session's records |
| `/run/cactus/<id>` (tmpfs, memory only) | The source credentials of each session profile, the agent's login, git tokens, the channel's token, pairing and authenticator seed |

The **source credentials are temporary credentials only:**

- an Identity Center permission set's (its session duration, 1 to 12 hours);
- a role's;
- for an IAM user, a session token of its keys. The keys themselves never leave the computer.

The SSO login stays on the computer. The instance's own profiles read the source credentials through `credential_process`, so renewing one is rewriting a file. The `~/.aws` of the instance's host is never mounted in the container, as on a computer.

When the session ends, the secrets are deleted and the instance stops, which clears the tmpfs anyway. If it is broken into while running, the attacker gets what the session had: its credentials until they expire, and the logins and tokens it was given. The SSO login, your other accounts and long-term keys stay out of reach.

The instance uses IMDSv2 only, with a hop limit of 1, and a `DOCKER-USER` rule drops the containers' traffic to the metadata service. A container never reaches the instance role, even though that role can do almost nothing.

When the session itself works in the instances' account, its credentials could reach the instance's host from inside the container (a command through Systems Manager, an SSH key, a snapshot of its disk). The computer compares the accounts before the start, and the profiles of that account get a deny in their session policy on every instance tagged `cactus:remote`, the tag included, whatever else their policy allows.

## Reaching the instance

The instance has no open port and no key pair:

1. The computer opens SSH inside a Session Manager session (`AWS-StartSSHSession`), authenticated by AWS as `remote.profile`'s identity.
2. Before each connection, EC2 Instance Connect pushes the session's own public key for 60 seconds, so no key stays on the instance.
3. ssh refuses agent forwarding and every port forwarding (`ClearAllForwardings`), so the instance can never reach back into the computer.

The work moves by git over that channel: the snapshot is pushed, the result fetched.

## The shadow repository

Git's data for the folder is kept outside it, in `~/.cactus/remote/shadow/<hash>.git`, and git runs with that directory and the folder as its work tree. The folder needs to be no repository, and if it is one, its history and index are never touched.

A snapshot is the folder's files as they are. What looks like a secret and files over 50 MB are listed to the user and left out.

The result is the folder on the instance, committed on top of the snapshot. It is applied only where the user's folder has not changed the same files since; otherwise all of it goes to a new folder. Git writes the files, and it refuses a path through a symbolic link. Deletions happen only inside the folder.

Git runs with no system or global configuration, no hooks and no fsmonitor. It reads only the shadow repository's configuration, never the folder's.

## A local session carried on

The containers open the folder at the same path on the computer and on the instance (`/workspaces/<name>`), so the agent's transcript has the same place in its home on both. To carry a session on, the computer stops it, sends its newest transcript with the folder, and the instance's first turn resumes that conversation by its id with the user's next instruction.

## The agent with no editor

Each turn is one run of the agent's CLI in the container (`claude -p --resume`, `codex exec resume`), with the text on stdin. The managed settings, the journal's hooks and `allowed_tools` apply as in the editor.

Nobody is there to answer a tool prompt, so `remote.agent_permissions` says beforehand what the agent may do: file edits and `cactus-perm`, or every tool. The boundaries are those of every session: the container, the session policy, the egress allowlist. Codex already runs with full access inside the container in a local session.

## The channel is a transport, any service

Everything the host needs of a messaging service is five operations on one paired conversation: send, receive, acknowledge a button, clear a message's buttons, delete a message (`Messenger`, channel.py). A service is a module that implements them and its pairing (channel_telegram.py). Every message also names its text commands, so a service without buttons works too. Slack would be a module of the same kind, reached in Socket Mode (outbound, no endpoint); Microsoft Teams needs a public endpoint for its bots, which this design does not have.

## How the channel is trusted

The host talks to Telegram over HTTPS it opens itself (long polling), with no webhook and no listener. That fits Cactus's rule of no listener reachable from the network. Who wrote a message is what Telegram says, and only the account paired by `cactus channel setup`, in its private chat with the bot, is listened to.

Whoever holds that account, the bot's token or the service can still write as the user. So the channel never decides alone:

| Risk | How it is answered from the phone |
|---|---|
| Takes access away (`/stop`, `/revoke`, deny) | From the channel |
| Low (no warning; the checks ran and found nothing) | A button. Each button holds a random nonce the host maps to the request. What it approves is what was shown, even if the agent rewrites the request file afterwards. |
| High | Only with a code from an authenticator app. The seed is made on the computer and shown there, never sent through the channel. Each code is accepted once. |

Text the container wrote is the agent's words on the way to a person, and it gets the same treatment as on the computer:

- control and direction-changing characters are removed;
- links and mentions are defanged, so the app does not make them tappable;
- every line is marked, and only the host's own messages carry buttons;
- the message has no markup mode, so nothing the agent writes becomes formatting.

Telegram allows one reader per bot, so only a remote session reads it, and a local session only sends. The connections are encrypted, but bot chats are not end-to-end encrypted: the service reads and keeps them. So, with `channel.agent_replies` on, the agent's managed instructions say where its replies go and what to keep out of them, and the host masks what looks like a credential before sending. Neither catches everything, which is why the replies can be left out.

## Renewal by device sign-in

Beyond the permission set's session duration, someone has to sign in again. Keeping the SSO login on the instance would have put every account the user can reach on a machine in the cloud. `/renew` instead runs an IAM Identity Center device sign-in on the instance, in five steps:

1. **Before it starts:** `/renew` must come in the credentials' last hour, with a valid authenticator code.
2. **The link:** the instance registers a client, starts the device authorization and sends its link and code, as the answer to that `/renew` only.
3. **The sign-in:** the user signs in on the phone.
4. **One use:** the instance gets the token, calls `GetRoleCredentials` for the session's permission sets, then signs it out (`Logout`).
5. **What stays:** the token is gone within seconds, with no refresh token and no cache on disk.

Device-code phishing works by sending someone a real sign-in link with the attacker's code, so the page's address proves nothing. What protects the user is the rule that a link is opened only right after their own `/renew`. The agent cannot send a tappable link, but someone holding the user's Telegram account or the bot's token could answer a `/renew` with their own. That residual risk is why renewal is off by default and needs the authenticator to start.

## Why no Lambda or queue to wake the instance

A stopped instance could be started again by a message from the phone: a webhook (an API Gateway or Lambda function URL) holding the bot's token, starting the instance and queuing the message in SQS. That was left out:

- **It needs a public endpoint**, and the bot's token in one more place.
- **A stopped instance has nothing left to resume with.** Its secrets were in memory, so a restarted session would have no credentials unless it renewed them (`/renew`) or they were stored on disk, which defeats the point.
- **Keeping the instance running costs little.** It waits for `remote.idle_minutes` and stops itself, and the price of an idle hour is small next to these components.

The instance's account is a sandbox of its own, so such components would not touch the session's accounts. They remain an option if long waits for a reply become common.

## What is not covered

- The tools image is built on the instance at each session's first start: several minutes.
- The agent's login travels to the instance and may be refreshed there; the computer's copy may then need a new sign-in.
- One remote session at a time may use the channel.
- Local sessions do not take answers from the phone.
