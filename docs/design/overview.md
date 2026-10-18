# How Cactus works

What happens inside, and why it is built this way. This is the part the user guide leaves out.

- **What it is for.** Cactus gives each developer control over their own sessions: the agent's AWS access, what it may ask for, what it can reach and what it may spend.
- **What it is not.** It does not enforce policies centrally for an organization, neither in AWS nor in the agents' configuration. Your organization's guardrails (SCPs, permission sets, the agents' managed settings) stay where they are. Cactus works alongside them, not instead of them.
- **Keep it simple, but secure.** Every choice below follows that rule. Host and container talk through files in two directories, not through a service. The only listener Cactus adds is the Web UI's, on loopback.
- **The host decides.** Everything the container writes is hostile input. What cannot be set up or checked fails closed.

There are three design pages: this one (AWS access and the session's records), [The container and the platforms](container.md) and [How remote sessions work](remote.md).

## Security invariants

What Cactus promises, whatever the agent, editor or platform. A change that breaks one of them is a bug. A way around one is a vulnerability ([SECURITY.md](../../SECURITY.md)).

- **Your credentials and configuration stay on the host.** Your `~/.aws`, the SSO token cache and Cactus's configuration are never mounted or copied into a container. Two exceptions are shared by copying: the agents' logins, and with Kiro, Kiro's own login. Kiro's login is only its token and the client registration it names, nothing else of the cache. It is needed because Kiro's AI runs in the container, and it is scoped to Kiro, not to AWS accounts.
- **Only session profiles, each with its policy, fail-closed.** The container sees only the session's profiles. Each is narrowed by a session policy resolved on the host. A profile whose policy cannot be resolved gets no credentials. Credentials exist only while the session runs.
- **The host decides, you approve.** Session policies are decided on the host. The container can only ask for a change, and only you approve it. Checks and reviews advise. The one decision Cactus takes for you is the one you set beforehand, `budget.enforce`.
- **Everything the container writes is hostile input.** The container shares these paths with the host: the workspace, its own agent home, Kiro's login directory (with Kiro), the request directory and the journal's record directory. The host reads them without following symbolic links, with sizes capped.
- **The record comes first.** The analyses read the host's journal of the chat, never the agent's own transcript. Every prompt and tool call runs only once the host holds its record.
- **The container cannot change its own confinement.** `.devcontainer/`, `.git/config` and `.git/hooks` are read-only. Git also reads `commondir` and `config.worktree`, which the container can create: they are reviewed at stop and at every check of live monitoring. The container gets no Docker socket, gpg-agent or X11 socket. Git uses neither your git credentials nor an SSH agent the editor forwards, only the tokens you name. Another session's container cannot change it either, because workspaces that nest never run at the same time.
- **The agent's credentials are never Cactus's.** Revocation, pricing and the analyses use your profiles or the analysis profile, never the session's.
- **Model calls on session data only in the sandbox, only when enabled.** The report, the review of a request and live monitoring run in the analysis sandbox or as one tool-less Bedrock call. They run only when you turned them on. The help assistant runs the same way and is sent no session data.
- **No hopping, no self-escalation.** The role always denies `sts:AssumeRole*` and changes to itself. The session policy repeats the AssumeRole deny, unless the policy simulator shows that the role already denies it. A session whose role and policy both allow IAM escalation gets a deny on changing its own role, whatever the guard level.

## AWS access

Three layers limit what a session can do:

```
the role's policy (ceiling and permissions boundary)  ∩  SCPs, resource policies
  └─ session policy (per session and profile)
       └─ grants you approved (added to the session policy)
```

### Why a dedicated role

- **Session policies need `AssumeRole`.** A session policy narrows credentials only when `AssumeRole` issues them. IAM Identity Center hands out a permission set's credentials as they are, with no way to pass one.
- **So Cactus assumes a role of its own.** It assumes a dedicated role from your sign-in, with the session's policy. The agent gets a CloudTrail identity of its own, separate from yours.
- **No hopping.** The role denies `sts:AssumeRole*`, its own included, so a session cannot hop to another role.
- **The other denies live in the session policy.** The escalation guard's denies belong to the session policy, sized to fit its 2,048-character limit.

### Your user name on the agent's role

The session name in CloudTrail (`session-<session id>`) proves nothing: whoever calls `AssumeRole` chooses it. Who started a session comes from the **source identity** instead.

- **Stamped by STS.** Cactus passes your user name to `AssumeRole` as the source identity. STS stamps it on every event of the session. Nobody can change it afterwards, not even by a further role assumption.
- **Checked by the trust policy.** The role's trust policy decides who may set it. By default it allows a source identity only when it equals the caller's own user name. An Identity Center session's `aws:userid` ends with `:<user name>`, and the trust policy compares it with `${sts:SourceIdentity}`. So a session cannot claim to be someone else.
- **A statement of its own.** `sts:SetSourceIdentity` sits in a separate statement. The `sts:RoleSessionName` key the other statement checks is not present when AWS authorizes it.
- **Without a source identity.** The report falls back to the `AssumeRole` event that issued the session's keys. `require_source_identity` refuses such sessions altogether.

### The ceiling is also the permissions boundary

Revoking a session needs the right to add an inline policy to the role (`iam:PutRolePolicy`). That right could also be used to add an `Allow`. So the role's ceiling is also its permissions boundary. The deny against hopping is a managed policy, which `PutRolePolicy` cannot replace. Whatever inline policy is added, it can only take access away.

### How credentials reach the container

- **One `credential_process` per profile.** The entries sit in a session directory mounted read-only as the container's `~/.aws`. Its config lists only the session's profiles.
- **Nothing to steal.** There is no HTTP server, no token and no `~/.aws/credentials`.
- **Standard tools work.** `credential_process` is part of the standard credential chain of the AWS CLI v2 and current SDKs. Terraform, CDK and SDK-based MCP servers work inside the container. Tools that need a static credentials file do not, by design.
- **Renewed every 45 minutes.** Role chaining caps credentials at one hour. The host renews them every 45 minutes and writes each file atomically.
- **SSO sign-in reminders.** Half an hour before the SSO sign-in behind a profile ends, the terminal and the Web UI say which `aws sso login` to run. Cactus notices a new sign-in within half a minute and renews the credentials at once.

### How the agent asks for permissions

1. `cactus-perm`, in the container, writes the request as a file in the session's request directory, the only one it can write.
2. The host reads it with size limits, strips control characters and shows it to you as data.
3. The host writes the answer where the container can only read.
4. A granted statement becomes an `Allow` in the profile's inline session policy. Cactus applies it by assuming the role again with that policy. The new credentials arrive at once. They never go beyond the ceiling or past a deny.

Access Analyzer and the AI review are advice shown next to the request.

### Taking access back

STS credentials cannot be cancelled. A copy already issued stays valid until it expires, up to an hour. So removing a grant or revoking a session does two things:

- **The next credentials leave it out.**
- **A deny covers the old ones.** Cactus adds a deny to the role, with your credentials, for that session's credentials issued before now (`aws:TokenIssueTime`, scoped to the session by `aws:userid`). The deny names only that session. It is removed once those credentials have expired.

## The journal

The container can write the agent's transcript. So the host keeps its own copy, which is never mounted.

- **A hook before every call.** Agents write a tool call to the transcript before its hook runs, and hook every prompt. The managed hook, `cactus-record`, waits until the host has copied that far. So every command is on your machine before it runs. A timed-out hook or a full journal refuses the call.
- **Checked as it grows.** The host copies new lines about once a second. It records a file that shrank or changed, with what it lost (`journal/hidden/`). `events.jsonl` holds the hooks' records and the changes.
- **Why not a read-only file.** Tools run as the agent's user and can write what it can. Append-only files need a capability and a file system that not every platform has.

Limits:

- **Forged records.** The hook runs as the agent's user, so a record forged in its directory looks real. The agent can add to the record, not remove from it.
- **A killed hook.** A process that kills `cactus-record` while it waits lets the call through. The call still reaches the journal with the transcript a second later, marked as not recorded by the hook.
- **Codex's hosted tools.** They (web search) run at OpenAI and appear only in the transcript.

## The analyses

The report, the review of a request and live monitoring run only when you turn them on. The model **cannot act**. Two engines run them:

| Engine | How it is confined |
|---|---|
| **The analysis sandbox** | A throw-away, read-only container with no capabilities and only the prompt mounted. Optionally limited to the model's API (`egress.analysis`). It runs the sessions' agent CLI, signed in as they are: their shared login, or on Bedrock the agent profile's temporary credentials, which every session container already gets. Claude has its tools removed by one switch. Codex has each tool turned off by name, pinned to the version that list was checked against. |
| **Amazon Nova on Bedrock** | One call without tools, from the host, with a profile no container sees. |

Which engine runs the analyses and how the agent signs in are separate choices.

- **Data, not instructions.** Session data is wrapped in markers made of a random value. A copy of the marker planted in the data is removed and raises an alert. Instructions in the data are reported and never followed. The answer must match a fixed schema.
- **Facts found by Cactus.** Cactus, not the model, finds high-impact actions, denied access and identity conflicts.
- **Fewer calls.** Monitoring skips quiet windows. The final report reuses earlier verdicts.
- **One report file.** The report is one Markdown file, `report.md`: the record, readable anywhere. The Web UI reads that same file back into a page to scan (verdict, counts, what to review, sections, filterable tables). It keeps no second, structured copy that could disagree with it. A report it cannot fully read is still shown, section by section.
- **Container text stays text.** What the container wrote stays escaped and is only ever rendered as text.

## The budget

The budget is counted on the host, like everything that decides something.

- **Tokens** come from the journal's copy of the transcripts. The agent's own files are not used, because the container could rewrite them.
- **AWS spend** cannot be read from any log in time: AWS's billing data comes hours later. So the host builds it from CloudTrail:

| Priced by the host | Started by | Ended by |
|---|---|---|
| EC2 instances (Linux, shared tenancy) | `RunInstances`, `StartInstances` | `StopInstances`, `TerminateInstances` |
| EBS volumes, NAT gateways, public IPv4 addresses, interface endpoints, load balancers | `CreateVolume`, `CreateNatGateway`, `AllocateAddress`, `CreateVpcEndpoint`, `CreateLoadBalancer` | The matching `Delete…` or `Release…` |
| RDS, DocumentDB, Neptune, ElastiCache, Redshift, OpenSearch, EKS control planes | `CreateDBInstance`, `CreateCacheCluster`, `CreateCluster`, `CreateDomain`… | The matching stop, pause or delete |
| KMS keys, Secrets Manager secrets, Route 53 hosted zones (monthly fee, per hour) | `CreateKey`, `CreateSecret`, `CreateHostedZone` | `ScheduleKeyDeletion`, `DeleteSecret`, `DeleteHostedZone` |

- **Prices.** The on-demand price comes from the AWS Price List, on a host profile that may call it. The agent's credentials are never used for it. For EC2, it can also come from the public data that AWS's pricing pages load.
- **Everything else.** A resource the session did not create, and every other call, is estimated by live monitoring's model. It does so in the review it already makes, with no tool and no web access.
- **Costly commitments** are flagged deterministically, whatever the budget.
- **Acting on its own.** Cactus acts only with `budget.enforce`, and then only as you could: it stops the session or revokes its AWS credentials.

## The Web UI and its tokens

The Web UI and the VS Code extension are front ends to `cactus-ui`. It runs sessions with the same code as `cactus start`. It is the one listener Cactus adds, on `127.0.0.1` only. A container can reach that address on some engines (Docker Desktop, colima), so every call needs a token.

- **The API token.** 32 random bytes, written to `~/.cactus/api-token` at every server start and readable by you only. The extension and `cactus-ui --stop` send it only after the server proves it holds it, with an HMAC challenge. A program posing as the server on that port never gets it.
- **A one-time sign-in code for the browser.** A page cannot read your files, so the launcher opens it with a code in the address (`#/?login=…`). The code sits after the `#`, so it is never sent in a request line. It is valid once, for five minutes, and is traded for the token.
- **Token in local storage, not a cookie.** The page keeps the token in that origin's local storage. A cookie would also be sent to every other port on `127.0.0.1`.
- **A new page address at every start**, apart from the API's. A page or service worker another program left on an earlier address never sees the token.
- **Its own page only.** The server refuses a non-local `Host` and calls from any other origin, even one the editor forwarded from a container. The page runs only its own scripts and cannot be framed.

Not covered:

- **Programs running as you** can read the token, as they can your SSO cache.
- **Other users on a shared Linux machine** can glimpse the one-time code on a browser's command line. Mount `/proc` with `hidepid=2`, or do not run the Web UI there.

## Updates

Knowing that a release exists and installing it are kept apart. The first can run on its own. The second never does.

- **The check.** One anonymous request a day to GitHub's API, from the Web UI's server or in the background of `cactus start`. No version or identifier is sent, and nothing waits for the answer.
- **The answer is untrusted.** It is reduced to plain text, and its links are rebuilt from the repository and the tag. It is cached in `~/.cactus`, so the terminal and the page read it without a network call. Turn the check off with `update_check: false`.
- **The update is `cactus update`, run by you.** A release is a git tag signed with an SSH key. The keys that may sign are listed in the repository, in `.github/release-signers`.
- **Trust goes from release to release.** The signer list that counts is the one of the version you already have, read from your checkout before anything changes. Whoever could alter the repository or its tags could alter that list in the new version too. So trust starts with the clone you reviewed. A key change is announced by a release signed with the old key.
- **Nothing is replaced under a running session.** The package is installed in editable mode, so the files are the code. A checkout with local changes is left alone.
- **No rewritten history.** The update moves your branch forward to the tag and never rewrites it. The Web UI's dependencies are installed from the lock file (`npm ci`).
- **Security fixes** are releases like the others. A `Security` section in their notes marks them, and the banner and the terminal show them as such. Vulnerabilities are reported privately first ([SECURITY.md](../../SECURITY.md)).

## The help assistant

- **Engine.** The Web UI's assistant answers on the analyses' engine and their cheapest model, with no tools.
- **What it knows.** The host puts the documentation in its prompt: the pages' index and the few sections a keyword search finds for the question. That is a few thousand tokens instead of the whole guide.
- **What it is sent.** The question and the last turns, never session data. The question and the documentation are wrapped as data.
- **Checked links.** The host keeps only the sources and links that exist.

## What Cactus does not do

Choices, not gaps: each would make Cactus bigger or take a decision away from you.

- **Nothing runs in AWS for it.** No Lambda, no CloudWatch pipeline, no IAM Roles Anywhere. The optional Athena table only reads logs your organization already keeps. A remote session's instance is the session's host moved to an account you chose. It starts and terminates with the session, and nothing runs there between sessions.
- **No proxy that re-signs AWS requests.** The session policy, applied by STS, is the limit.
- **No listener on the network.** The Web UI's server listens on `127.0.0.1` only. The one listener a container reaches is its own session's egress proxy, on the session's internal network.
- **No automatic update.** Cactus says a release exists. You install it with `cactus update`.
- **No decision on your behalf.** Checks and reviews advise, you answer. The exception is the one you make beforehand, `budget.enforce`.
- **No wall between sessions beyond their containers.** What one session pushes, writes to AWS or leaves in the agent's home reaches another through the server, the resource or the next start. Cactus lists and flags it ([Sessions side by side](container.md#sessions-side-by-side)). It refuses only workspaces that nest.
