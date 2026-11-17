# How Cactus works

What happens inside, and why it is built this way.

- **What it is for.** Each developer controls their own sessions: the agent's AWS access, and what it may ask for, reach and spend. Cactus enforces no policy centrally: your organization's guardrails (SCPs, permission sets, managed settings) stay, and Cactus works alongside them. Nor does it review the code the agent writes: review it as any change.
- **Simple, but secure.** Host and container talk through files in two directories, not a service; the only listener added is the Web UI's, on loopback. The host decides, everything the container writes is hostile input, and what cannot be set up or checked fails closed.

<!-- cards -->
- 🔒 [Security invariants](#security-invariants): what Cactus promises, whatever the agent, editor or platform.
- 🪪 [AWS access](#aws-access): a dedicated role, a session policy, grants, and taking access back.
- 📜 [The journal](#the-journal): the host's own copy of the chat, recorded before each call runs.
- 🤖 [The analyses](#the-analyses): reports and live monitoring by a model that cannot act.
- 💰 [The budget](#the-budget): tokens from the journal, AWS spend from CloudTrail.
- 🔁 [Usage limits](#usage-limits): reading the limit, and resuming the agent.
- 🖥️ [The Web UI](#the-web-ui-and-its-tokens): a loopback server and its tokens.
- 🛡️ [Out of scope](#what-cactus-does-not-do): choices, not gaps.

See also [Container design](container.md) and [Remote design](remote.md).

## Security invariants

What Cactus promises, whatever the agent, editor or platform. Breaking one is a bug; a way around one is a vulnerability ([SECURITY.md](../../SECURITY.md)).

- **Your credentials and configuration stay on the host.** Your `~/.aws`, the SSO token cache and Cactus's configuration are never mounted or copied into a container. Exceptions, copied: the agents' logins, and Kiro's own login (its token and the client registration it names, nothing else of the cache), since Kiro's AI runs in the container; it is scoped to Kiro, not to AWS accounts. The editor attaches over SSH and forwards nothing. One exception you choose, always discouraged: without the cactus role (`-n`, `/n`), a profile with no role to assume (SSO) hands the container its own temporary credentials, never its configuration or the SSO token ([why](#without-the-cactus-role)). Not covered: with `attach: dev-container`, the SSH agent and credential helpers that VS Code's and Cursor's Dev Containers forward ([a known limit](container.md#editors)); the start lists what they reach.
- **Only session profiles, each with its policy, fail-closed.** Each profile the container sees is narrowed by a session policy resolved on the host, or gets no credentials; a profile on its own credentials, the exception above, has none, and the start says so. Credentials exist only while the session runs.
- **The host decides, you approve.** The container can only ask for a policy change; only you approve it. Checks and reviews advise. Cactus never approves or widens access on its own. It acts for you only as you set beforehand (`budget.enforce`, `resume.local`, `resume.remote`, a scheduled continuation, session or instruction) and on timeouts: a remote session's tool call unanswered in 15 minutes is denied, a remote session [ends on its own](../remote.md#when-it-ends-and-bringing-the-work-back). A resume or continuation gives the agent a turn with your instruction, within the same session's limits.
- **Everything the container writes is hostile input.** The workspace, the agent home, Kiro's login directory, the request directory and the journal's record directory are read without following symbolic links, with sizes capped.
- **The record comes first.** Every prompt and tool call runs only once the host holds its record; the analyses read that record, never the agent's transcript.
- **The container cannot change its own confinement.** Its configuration is out of its reach (on the host over SSH, the read-only `.devcontainer/` with Dev Containers), `.git/config` and `.git/hooks` are read-only; `commondir` and `config.worktree`, which git also reads, are reviewed at stop and at every live check. `.git` is a mount point, so it cannot be moved aside. No Docker socket, gpg-agent or display (`DISPLAY`, `WAYLAND_DISPLAY` lead nowhere). Git uses only the tokens you name, never your credentials or a forwarded SSH agent (other programs can reach what Dev Containers forwards). Nested workspaces never run together, so no other session's container can change it.
- **The agent's credentials are never Cactus's.** Revocation, pricing and the analyses use your profiles or the analysis profile.
- **Model calls on session data only in the sandbox, only when enabled.** The report, the request review and live monitoring run in the analysis sandbox or as one tool-less Bedrock call, only once you turned them on. The help assistant runs the same way, with no session data.
- **No hopping, no self-escalation.** The role always denies `sts:AssumeRole*`, `sts:AssumeRoot` and changes to itself or its managed policies (a new policy version). The session policy repeats the AssumeRole deny unless the policy simulator shows the role already denies assuming any role (the shipped template does). A session whose role and policy both allow IAM escalation, or that is granted such changes, gets a deny on changing its own role, whatever the guard level.

## AWS access

```
the role's policy (the boundary, also its IAM permissions boundary)  ∩  SCPs, resource policies
  └─ session policy (per session and profile)
       └─ grants you approved (added to the session policy)
```

### Why a dedicated role

A session policy narrows only credentials that `AssumeRole` issues, and IAM Identity Center hands out a permission set's credentials with no way to pass one. So Cactus assumes a dedicated role from your sign-in, with the session's policy, and the agent gets a CloudTrail identity of its own. The role denies `sts:AssumeRole*`, its own included, so a session cannot hop. The escalation guard's other denies sit in the session policy, sized to its 2,048-character limit. So do the exfiltration guard's, written for each profile's account (`aws:ResourceAccount` must be that account to write, or at `org` the resource's `aws:ResourceOrgID` the session's `${aws:PrincipalOrgID}`): a deny can only be compact by naming the few actions that move or share data, so it is a mitigation next to the network allowlist, not a data perimeter, which belongs in SCPs and resource control policies. It is a setting of the network section, on by default with the allowlist, because it closes the way out the proxy cannot see. Both keys sit in one condition, so they are ANDed and a missing one never opens it: IAM matches a negated condition on a key the request lacks, and a variable with no value matches nothing, so a session or a resource outside any organization falls back to `account`. Only writes differ by level: no condition key says whom a bucket policy or a snapshot permission grants, so sharing stays denied at both.

At start, IAM's policy simulator checks whether the role already denies `sts:AssumeRole*` (on itself and across accounts) and changes to itself and its deny policy. If so, the session policy leaves that deny out, keeping room for your statements; otherwise (another or older role, a profile's own role, a profile not allowed the check) it carries it. When policy and role both allow IAM escalation, or a grant allows changing the role, the session also gets a deny on changing its own role: rewriting the role's policies would drop its denies, the revocation deny included.

### Your user name on the agent's role

The session name in CloudTrail (`session-<session id>`) proves nothing: the caller of `AssumeRole` chooses it. Who started a session comes from the **source identity**.

- **Stamped by STS.** Cactus passes your user name to `AssumeRole`; STS stamps it on every event of the session, unchangeable even by a further role assumption.
- **Checked by the trust policy.** By default it allows only the caller's own user name: an Identity Center session's `aws:userid` ends with `:<user name>`, compared with `${sts:SourceIdentity}`.
- **A statement of its own** for `sts:SetSourceIdentity`: the `sts:RoleSessionName` key the other statement checks is absent when AWS authorizes it.
- **Without one**, the report falls back to the `AssumeRole` event that issued the keys. `require_source_identity` refuses such sessions.

### The boundary is also the IAM permissions boundary

Revoking needs `iam:PutRolePolicy`, which could also add an `Allow`. So the role's policy is also set as its IAM permissions boundary, and the deny against hopping is a managed policy `PutRolePolicy` cannot replace: an added inline policy can only take access away.

### How credentials reach the container

- **One `credential_process` per profile**, in a session directory mounted read-only as the container's `~/.aws`, listing only the session's profiles. No HTTP server, no token to steal, no `~/.aws/credentials`: the AWS CLI v2, SDKs, Terraform, CDK and SDK-based MCP servers work; tools needing a static credentials file do not, by design.
- **Renewed every 45 minutes**, each file written atomically, since role chaining caps credentials at one hour.
- **SSO reminders.** Half an hour before the SSO sign-in behind a profile ends, the terminal and Web UI name the `aws sso login` to run; a new sign-in is noticed within half a minute and the credentials renewed at once. A profile's credentials resolve as the `aws` CLI's do, the role credentials it cached included (`~/.aws/cli/cache`, read and written on the host only): Cactus keeps working as long as the CLI does.
- **AWS through MCP only is a deny, not a filter** (`mcp_only`). The AWS MCP Server marks the requests it forwards (`aws:ViaAWSMCPService`), so the session policy can refuse every other one where AWS decides, for any agent and any tool on the session's profiles (the agent's own Bedrock sign-in has no session policy). Two requests without the mark pass: the server's check of its own action, and what a service does for the session after a request through the server. The server's own tools are not filtered, and what they may do is the rest of the session policy. Filtering commands in a hook would be the agent's to bypass, and the server now runs scripts rather than single commands.

### How the agent asks for permissions

1. `cactus-perm`, in the container, writes the request as a file in the session's request directory, the only one it can write.
2. The host reads it with size limits, strips control characters and shows it to you as data. It writes the answer where the container can only read.
3. A granted statement becomes an `Allow` in the profile's inline session policy. Cactus assumes the role again with it: new credentials at once, never beyond the boundary or past a deny.

Access Analyzer and the AI review are advice shown next to the request.

### Taking access back

STS credentials cannot be cancelled: an issued copy stays valid up to an hour. So removing a grant or revoking a session leaves it out of the next credentials and adds a deny to the role, with your credentials. The deny covers that session's credentials issued before a cutoff (`aws:TokenIssueTime`, scoped by `aws:userid`), names only that session, and is removed once they have expired.

- **STS's clock, not the host's,** which can drift (WSL after a sleep): a removed grant cuts off at the new credentials' issue time, a revocation at the later of the host's time and just past the latest issue time.
- **In turn, then read back.** `CactusRevokedSessions` is written whole, so two writers can undo each other: a lock per role on one computer (`~/.cactus/locks/`); across computers, the write is read back and repeated until it stays, else reported as failed.

### Without the cactus role

**One switch, two outcomes.** `-n` and `/n` mean "not the cactus role"; what a profile gets instead follows from the profile, read from `~/.aws/config` before anything is confirmed: the role it switches to, or a role named for it, with the session policy; with neither, its own credentials. One switch, rather than a second spelling for the credentials, because the user's intent is the same and only the profile decides what is possible; the plan names the outcome per profile, and a policy given for a profile that ends up on its own credentials is refused, so nothing is narrower than shown.

**The profile's own credentials.** Asked for by users with a permission set and no role to assume: a session policy needs an AssumeRole, which Identity Center does not offer, so the only way left is the credentials themselves. Cactus resolves the profile on the host as any AWS tool would and writes the resulting temporary credentials, renewed by the same rotation (a new session each time, so an SSO permission set's are fetched again with the host's login). The configuration and the SSO token stay on the host, and long-term keys are refused, so what the container holds still expires. What a role gives is missing, and the start, the Web UI and the report say so: no session policy (so no guard, and a policy given for the profile is refused rather than ignored), no permission requests (nothing to grant into; `cactus-perm` is left out when every profile is on its own credentials), no revocation (Cactus cannot change a permission set's role; revoking deletes the files and states until when a copy stays valid), and no source identity (the report takes the user from the host's record and finds the events by access key).

**On remote sessions, the user way only, confirmed.** The computer works out each profile's outcome before anything is sent: a role's source profile goes as its temporary credentials, and the instance's AWS config names the role and that source, so the session there assumes it with the session policy as a local one would; a profile with no role goes as its own credentials. The role way refuses it: its instance holds no credential of the user's to assume another role from, and making every administrator role trust the instances' role would widen who can reach them. Because an unattended instance with no boundary, or with credentials that cannot be revoked, is where a boundary matters most, the start asks for the word `yes` in the terminal and a ticked confirmation in the Web UI (checked by the server, and given at scheduling time for a scheduled start).

**An administrator role.** With `/n` on a profile (`no_role`), Cactus makes the AssumeRole a `role_arn` profile would make (from its `source_profile`, or from `@SOURCE`, the profile's account naming the role's ARN) and adds the session policy. Its own IAM calls on that role (revoking, the pre-start checks) run on the host as the same role without the session policy; the container never sees them. Revocation writes the same `CactusRevokedSessions` policy. Nothing caps the session but that role's policy: a deployed role stays the recommendation.

## The journal

The container can write the agent's transcript, so the host keeps its own copy, never mounted.

- **A hook before every call.** Agents write a tool call to the transcript before its hook runs, and hook every prompt. The managed hook, `cactus-record`, waits until the host has copied that far, so every command is on your machine before it runs. A timed-out hook or a full journal refuses the call.
- **Checked as it grows.** About once a second the host copies new transcript lines (sessions, subagents, rollouts, prompt history) and records a file that shrank or changed, with what it lost (`journal/hidden/`); `events.jsonl` holds the hooks' records and the changes.
- **Why not a read-only file.** Tools run as the agent's user and can write what it can; append-only files need a capability and file system not every platform has.

Limits:

- **Forged records.** The hook runs as the agent's user, so a record forged in its directory looks real. The agent can add to the record, not remove from it.
- **A killed hook.** Killing `cactus-record` while it waits lets the call through; it reaches the journal a second later from the transcript, marked as not recorded by the hook.
- **Codex's hosted tools** (web search) run at OpenAI: only the transcript shows them.

## The analyses

Off until you turn them on, and the model **cannot act**.

| Engine | Confinement |
|---|---|
| **Analysis sandbox** | A throw-away, read-only container with no capabilities and only the prompt mounted, optionally limited to the model's API (`egress.analysis`). It runs the sessions' agent CLI, signed in as they are (the shared login, or on Bedrock the agent profile's temporary credentials every session container already gets). Claude's tools are removed by one switch; Codex's are turned off by name, pinned to the version that list was checked against. |
| **Amazon Nova on Bedrock** | One call without tools, from the host, with a profile no container sees. |

The engine and the agent's sign-in are separate choices.

- **Data, not instructions.** Session data is wrapped in markers made of a random value; a copy planted in the data is removed and raises an alert. Instructions in the data are reported, never followed, and the answer must match a fixed schema.
- **Deterministic findings.** Cactus, not the model, finds high-impact actions, denied access and identity conflicts.
- **Fewer calls.** Monitoring skips quiet windows; the final report reuses earlier verdicts.
- **One report file**, `report.md`, which the Web UI renders as it is (no second copy that could disagree), the container's text escaped.
- **Timing.** In the sandbox images (`cactus-analyzer`, `cactus-analyzer-codex`) a report takes half a minute to a few minutes; on Nova, seconds.

## The budget

Counted on the host, like everything that decides something. Tokens come from the journal's copy of the transcripts, which the container cannot rewrite. Billing data comes hours late, so the AWS spend is built from CloudTrail:

| Priced by the host, from its create to its delete event | Examples |
|---|---|
| EC2 instances (Linux, shared tenancy) | `RunInstances`/`StartInstances` to `StopInstances`/`TerminateInstances` |
| EBS volumes, NAT gateways, public IPv4 addresses, interface endpoints, load balancers | `CreateVolume`, `CreateNatGateway`, `AllocateAddress`… to the matching `Delete…`/`Release…` |
| RDS, DocumentDB, Neptune, ElastiCache, Redshift, OpenSearch, EKS control planes | `CreateDBInstance`, `CreateCluster`, `CreateDomain`… to the matching stop, pause or delete |
| KMS keys, Secrets Manager secrets, Route 53 hosted zones (monthly fee, per hour) | `CreateKey`, `CreateSecret`, `CreateHostedZone` to `ScheduleKeyDeletion`, `DeleteSecret`, `DeleteHostedZone` |

- **Prices** come from the AWS Price List on a host profile (never the agent's credentials), or for EC2 from AWS's public pricing data; otherwise the model estimates them, and it checks the host's figures too. Cached a week in `~/.cactus/pricing-cache.json`.
- **Everything else** (resources the session did not create, other calls) is estimated by live monitoring's model in its existing review, with no tool or web access. Costly commitments are flagged deterministically, whatever the budget.
- **Only with `budget.enforce`** does Cactus act on its own, and only as you could: stopping the session or revoking its AWS credentials.

User guide: [Session budget](../budget.md).

## Usage limits

When Claude Code or Codex reaches its plan's usage limit, the host reads it as it counts the budget, from the journal's transcript copies, with no model call: Claude Code writes an error line with its reset time, Codex an error event after rate-limit windows that carry theirs.

- **A forged limit gains nothing.** The agent could fake one, but that only gets it the turn it would have had, later, with your instruction, inside the same session and limits. A reset long past, or further away than a weekly limit could be, is not believed.
- **The resume runs the agent's CLI in the container,** on the same conversation, as a remote session does: an editor cannot be given a turn from outside, and nobody may be at it. So the CLI never prompts, limited by `resume.permissions` to file edits and `cactus-perm` unless you chose every tool.
- **You are told, and decide.** Resuming by itself is a setting you turn on (`resume.local`), movable and cancellable. A conversation that goes on in the editor first cancels it.
- **An answer is a file, not a call:** the Web UI, `cactus start --continue` and the phone write it to the session's directory, where the session's own process reads it. An instruction scheduled for a running session is the same file with your words: its process holds it, whoever started the session.
- **A scheduled session is a start made later, not a new path.** Its options are the start form's, kept in the schedule on your computer and read with the same parser when it runs, so the checks of a start by hand apply on the configuration of then. A local one starts in the Web UI's server, where its permission requests are answered; its first instruction goes to the agent's CLI like a resume, in a new conversation.
- **The editors' own AI:** remotely, their CLIs print the limit; their credits return with the month or a top-up, so nothing retries without a reset in sight. In the editor nothing tells cactus (their hooks report an error without its cause, their chat stays outside the container); guessing from undocumented files was weighed and dropped.

User guide: [Limits and scheduling](../usage-limits.md).

## The Web UI and its tokens

The Web UI and the VS Code extension are front ends to `cactus-ui`, which runs sessions with the same code as `cactus start`, on `127.0.0.1` only. A container can reach that address on some engines (Docker Desktop, colima), so every call needs a token.

- **The API token.** 32 random bytes in `~/.cactus/api-token`, new at every server start, readable by you only. The extension and `cactus-ui --stop` send it only after the server proves it holds it (an HMAC challenge), so a program posing as the server never gets it.
- **A one-time sign-in code for the browser.** A page cannot read your files, so the launcher opens it with a code after the `#` (`#/?login=…`), never in a request line. Valid once, for five minutes, it is traded for the token, kept in the origin's local storage: a cookie would also reach every other port on `127.0.0.1`.
- **A new page address at every start**, apart from the API's, so a page or service worker left on an old address never sees the token.
- **Its own page only.** The server refuses a non-local `Host` and other origins, even one forwarded from a container. The page runs only its own scripts and cannot be framed.

Not covered: programs running as you can read the token, as they can your SSO cache. On a shared Linux machine, another user can glimpse the one-time code on a browser's command line: mount `/proc` with `hidepid=2`, or skip the Web UI there.

### Where each setting is

Each key lives on the page of its area (Remote's on Remote, the network's on Guardrails); Settings keeps what belongs to no page. A page's most-changed keys sit in a bar. A choice there changes the next sessions started from the page, not the file: a default is a decision of its own, made in *Configure* or with **Save as default**, so trying a value for one session never changes every later one. The bar's choices reach a start as the form's fields or the `-s` items they stand for, shown in its command. Other changes wait for **Save**, which checks the whole file. Nothing is written without your click. What is chosen per start (profiles, workspace) stays in the start's form, never a bar that would make it everyone's default.

## Updates

- **The check**: one anonymous request a day to GitHub's API, with no version or identifier; nothing waits for it. The untrusted answer becomes plain text, its links rebuilt from the repository and the tag.
- **The update**: `./install.sh --update`, run by you. A release is a git tag signed by a key in `.github/release-signers` **of the version you have**: whoever could alter the repository could alter the new list too. Trust goes from release to release, from the clone you reviewed; a key change comes in a release signed with the old key.
- **Safe to apply.** Never under a running session (an editable install: the files are the code) or over local changes. Your branch only moves forward; the Web UI's dependencies come from the lock file.
- **Security fixes** are ordinary releases with a `Security` section, shown as such ([SECURITY.md](../../SECURITY.md)).

## The help assistant

The Web UI's assistant answers on the analyses' engine (Claude Sonnet unless `assistant_model` says otherwise), with no tools. Its prompt holds the pages' index and the few sections a keyword search finds, not the whole guide, plus the question and the last turns, wrapped as data, never session data. With `assistant_code` the same search adds a few excerpts of Cactus's own source, read from the checkout's tracked files rather than fetched from GitHub: the same code at the installed version, with no network call and nothing of the user's. The host keeps only sources and links that exist.

## What Cactus does not do

Choices, not gaps: each would make Cactus bigger or take a decision away from you.

- **Nothing runs in AWS for it**: no Lambda, CloudWatch pipeline, scheduler or IAM Roles Anywhere. The optional Athena table reads logs your organization already keeps. A remote instance is the session's host moved to an account you chose, living and dying with the session; a stopped one is continued from your computer's schedule ([Carrying a session on](remote.md#carrying-a-session-on)). The mobile sign-in adds one static page in S3 behind CloudFront, running no logic.
- **No proxy that re-signs AWS requests**: the session policy, applied by STS, is the limit.
- **No listener on the network**: the Web UI listens on `127.0.0.1` only. The one listener a container reaches is its session's egress proxy, on the session's internal network.
- **No automatic update**: learning of a release runs on its own; installing it (`./install.sh --update`) never does.
- **No decision on your behalf**, except those you make beforehand: `budget.enforce`, an agent resumed after its usage limit (`resume.local`, `resume.remote`), or a continuation you scheduled.
- **No wall between sessions beyond their containers**: what one session pushes, writes to AWS or leaves in the agent's home can reach another. Cactus lists and flags it ([Sessions side by side](container.md#sessions-side-by-side)), and refuses only nested workspaces.
