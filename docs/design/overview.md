# How Cactus works

What happens inside, and why it is built this way.

- **What it is for.** Each developer controls their own sessions: the agent's AWS access, and what it may ask for, reach and spend. Cactus enforces no policy centrally: your organization's guardrails (SCPs, permission sets, managed settings) stay, and Cactus works alongside them. Nor does it review the code the agent writes: review it as any change.
- **Simple, but secure.** Host and container talk through files in two directories, not a service; the only listener added is the Web UI's, on loopback. The host decides, everything the container writes is hostile input, and what cannot be set up or checked fails closed.

<!-- cards -->
- 🔒 [Security invariants](#security-invariants): what Cactus promises, whatever the agent, editor or platform.
- 🪪 [AWS access](#aws-access): your own credentials scoped down, the guards, grants, and taking access back.
- 📜 [The journal](#the-journal): the host's own copy of the chat, recorded before each call runs.
- 🤖 [The analyses](#the-analyses): reports and live monitoring by a model that cannot act.
- 💰 [The budget](#the-budget): tokens from the journal, AWS spend from CloudTrail.
- 🔁 [Usage limits](#usage-limits): reading the limit, and resuming the agent.
- 🖥️ [The Web UI](#the-web-ui-and-its-tokens): a loopback server and its tokens.
- 🛡️ [Out of scope](#what-cactus-does-not-do): choices, not gaps.

See also [Container design](container.md), [Remote design](remote.md) and [Canaries design](canaries.md).

## Security invariants

What Cactus promises, whatever the agent, editor or platform. Breaking one is a bug; a way around one is a vulnerability ([SECURITY.md](../../SECURITY.md)).

- **Your credentials and configuration stay on the host.** Your `~/.aws`, the SSO token cache and Cactus's configuration are never mounted or copied into a container. Exceptions, copied: the agents' logins, and Kiro's own login (its token and the client registration it names, nothing else of the cache), since Kiro's AI runs in the container; it is scoped to Kiro, not to AWS accounts. The editor attaches over SSH and forwards nothing. What reaches the container are credentials scoped down from yours, never yours as they are. Not covered: with `attach: dev-container`, the SSH agent and credential helpers that VS Code's and Cursor's Dev Containers forward ([a known limit](container.md#editors)); the start lists what they reach.
- **Only session profiles, each with its policy, fail-closed.** Each profile the container sees is narrowed by a session policy resolved on the host, or gets no credentials. Credentials are renewed only while the session runs; a copy lives at most 30 minutes (on a cactus role, it is revoked in IAM when you take access back).
- **The host decides, you approve.** The container can only ask for a policy change; only you approve it. Checks and reviews advise. Cactus never approves or widens access on its own. It acts for you only as you set beforehand (`budget.enforce`, `resume.local`, `resume.remote`, a scheduled continuation, session or instruction) and on timeouts: a remote session's tool call unanswered in 15 minutes is denied, and a remote session [ends on its own](../remote.md#when-it-ends-and-bringing-the-work-back).
- **Everything the container writes is hostile input.** The workspace, the agent home, Kiro's login directory, the request directory and the journal's record directory are read without following symbolic links, with sizes capped.
- **The record comes first.** Every prompt and tool call runs only once the host holds its record; the analyses read that record, never the agent's transcript.
- **The container cannot change its own confinement.** Its configuration is out of its reach (on the host over SSH, the read-only `.devcontainer/` with Dev Containers), `.git/config` and `.git/hooks` are read-only; `commondir` and `config.worktree`, which git also reads, are reviewed at stop and at every live check. `.git` is a mount point, so it cannot be moved aside. No Docker socket, gpg-agent or display (`DISPLAY`, `WAYLAND_DISPLAY` lead nowhere). Git uses only the tokens you name, never your credentials or a forwarded SSH agent (other programs can reach what Dev Containers forwards). Nested workspaces never run together, so no other session's container can change it.
- **The agent's credentials are never Cactus's.** Revocation, pricing and the analyses use your profiles or the analysis profile.
- **Model calls on session data only in the sandbox, only when enabled.** The report, the request review and live monitoring run in the analysis sandbox or as one tool-less Bedrock call, only once you turned them on, with secret values and encoded blobs redacted first. A review the model refused, wholly or in part, is always said, never shown as a clean one. The help assistant runs the same way, with no session data.
- **No hopping.** The guard layers (on a cactus role, the session policy) always deny credentials of another kind: `sts:AssumeRo*` (AssumeRole, AssumeRoleWith*, AssumeRoot), and AWS Sign-In's tokens made from the session's credentials, which would outlive its renewals and revocation. Signing in from the container is refused on the network as well. No holder of the credentials can remove a layer or a session policy. A session policy that allows IAM escalation gets the `medium` guard offered.

## AWS access

```
your own permissions in the account (your permission set)  ∩  SCPs, resource policies
  └─ guard layer(s): Allow * minus Cactus's denies (escalation, exfiltration, deleting, mcp_only, new credentials)
       └─ session layer: the named policies, the inline file, the grants you approved (+ denies, when room is short)
```

### Why scoped credentials

A session policy used to narrow only credentials that `AssumeRole` issues, and IAM Identity Center hands out a permission set's credentials with no way to pass one: every account needed a role of Cactus's to assume. [`sts:GetScopedCredentials`](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetScopedCredentials.html) narrows credentials you already hold: Cactus calls it on your computer with your profile's temporary credentials and hands the container the result. Nothing is deployed or trusted: the session can do at most what you can. An IAM user's keys are not temporary: the host scopes a session token of them (`sts:GetSessionToken`), so the keys never reach a container or an instance; without MFA that token cannot call IAM, a limit the session inherits. Each layer after the first is added on the credentials of the one before, so no guard deny may cover `sts:GetScopedCredentials` (Cactus refuses one that does): it would refuse the host's own next call.

Each call adds its policy as a **layer**: the permissions are the intersection of yours and every layer's, and whoever holds the credentials can add a layer but never remove one (STS allows three, 2,048 characters each). Cactus uses up to three: one or two **guard layers**, an `Allow *` with the tool's denies, then the **session layer** with what you chose. An explicit deny counts the same in any layer, so the denies are packed biggest first where there is room, the guard layers before the session layer, and a long one is cut in two (denying A and B is denying A, then B): every combination of the start form's options fits, and the session layer keeps its room for grants unless the guard layers are full. A layer is inline only: a managed policy you name is read from IAM on your computer and its statements copied in, which is why `readonly` and `viewonly` are Cactus's own compact policies (AWS's ReadOnlyAccess is about 100,000 characters).

The always-on deny is `sts:AssumeRo*`, whose credentials would carry none of the layers, and `signin:Create*`, AWS Sign-In's tokens made from the session's credentials, which would outlive its renewals. The escalation guard's levels and the exfiltration guard sit beside it. The exfiltration guard is written for each profile's account (`aws:ResourceAccount` must be that account to write, or at `org` the resource's `aws:ResourceOrgID` the session's `${aws:PrincipalOrgID}`): a deny can only be compact by naming the few actions that move or share data, so it is a mitigation next to the network allowlist, not a data perimeter, which belongs in SCPs and resource control policies. It is on by default with the allowlist, because it closes the way out the proxy cannot see. Both keys sit in one condition, so they are ANDed and a missing one never opens it: IAM matches a negated condition on a key the request lacks, and a variable with no value matches nothing, so a session or a resource outside any organization falls back to `account`. Only writes differ by level: no condition key says whom a bucket policy or a snapshot permission grants, so sharing stays denied at both.

When the session policy allows IAM escalation actions (`admin`, typically), the `medium` guard is offered (applied without a terminal): read from the policy alone, since your own permissions, the ceiling, are not Cactus's to read.

The deletion guard (`destructive_guard`) is a deny like the others. Its `own` level lets a delete through only for what the agent provably created, a proof IAM checks and the agent cannot forge on someone else's resource. A **name** with the workspace's marker, matched in the resource's ARN with `NotResource` (IAM matches it as a glob over the whole ARN, and a call with no ARN never matches): names are given at creation and, in the services trusted with it, never change; RDS and IAM users can be renamed, so they are left to CloudFormation, and the two ARNs where the agent's name sits on someone else's resource (S3 access points, Lambda aliases) are denied. A **tag** given at creation, for EC2, ELB, EFS and VPC Lattice, whose ARNs hold ids: only there does IAM tell a tag given at creation from one added later (`<service>:CreateAction`; S3 Files has it too but does not fit the largest combination of guards), and adding the tag afterwards is denied. And what **CloudFormation** deletes with the session's credentials (`aws:CalledViaFirst`, set by AWS on forward access sessions) while changing a stack named with the marker, with import and refactoring, which would pull other resources into it, denied. A tag elsewhere would not do: the call that tags a new resource also tags an existing one. Besides deletes it denies the actions that take a working resource apart without deleting it (disable, disassociate, detach, release, remove, deregister, where a service has them), and it stays a check on top: IAM takes no wildcard in a service prefix, so only the services named are covered.

On scoped credentials every guard's deny is cut to what the session layer can allow (`fit_denies`): layers intersect, so a deny of an action no Allow of the session layer matches changes nothing and only takes room. Whether an action can match both a deny's pattern and an allow's is decided exactly, on the patterns alone, never by a model; a session layer with `Allow *` or a `NotAction` Allow keeps every deny. The layers are recomposed at every grant and give-back, so a grant that allows a destructive action brings its deny back, and one whose denies no longer fit is refused. The deletion guard's extra services (those a role always gets) are then added only as far as the guard layers have room left, sized with every deny whole and checked against the real packing, so they never take the session layer's room: free room in a guard layer costs the grants nothing, while a deny in the session layer would. A cactus role is left whole: its named policies go by ARN, Cactus's stand-ins for them are narrower than AWS's, and its denies have layers of their own.

### Why a role is still optional

Scoped credentials are the default because they need nothing deployed and nothing trusted. A ceiling of the user's own fits them (`ceiling:`: the first guard layer allows only it, plus the call that adds the next layer, and layers intersect), and so does the deletion guard. What they cannot give, a role can: a ceiling set by whoever deploys it rather than by the user; revocation of one session without touching yours (a deny on the role for that role session's name and issue time, written with your credentials into the role's inline policy, which the role itself may not change); an identity of the agent's own in CloudTrail, with you as source identity; managed policies by ARN in the session policy; every service, since a role session's credentials are ordinary ones; and IAM calls from an IAM user's profile, which a session token without MFA cannot make. So `role_name` and `roles` choose, per profile, `AssumeRole` instead of scoping: the same session policy, guards included, goes to `AssumeRole` as one inline policy beside the named policies' ARNs. When the guards do not fit that inline policy's 2,048 characters, they are scoped onto the role's session instead (the inline policy then allows that one call, and the last layer denies it again): the role's session name, source identity and issue time carry over, so revocation and the report are unchanged, but the services that refuse scoped credentials are then out of reach, which the start says. The role is deployed by its owners from a template; Cactus does not deploy it, and assumes it only from your own credentials, on your computer.

### Who the agent is in CloudTrail

Scoped credentials keep the identity of the session they come from: the agent's calls carry your principal, as your own work does. What tells them apart is the access key, which Cactus records for every credential it issues (`meta.json`, written on the host); the report finds the session's events by those keys. Who you are comes from the `GetScopedCredentials` event that issued them: its `userIdentity` is the session STS authenticated, its response holds the key, and nothing in the container can change either. Its description, the session's id, only helps find it: the caller writes it. The same event's `onBehalfOf`, when CloudTrail records one (IAM Identity Center's user id; with trusted identity propagation's simplified experience or a federation set up for it, the user name and its issuer), is the person AWS asserted from the sign-in: scoped credentials keep it and nobody can set it, so the report names that person, and two different ones recorded by the same Identity Center (or issuer) behind one session are a conflict while one person behind roles of different names in different accounts is not. Two organizations' Identity Centers give one person two user ids, which proves nothing either way: across them the callers decide, as without it. A cactus role's `AssumeRole` does not carry it on without the simplified experience: there the source identity names you. Keys are the whole method, so the agent must not get one Cactus did not issue: the session layer, the last, denies `sts:GetScopedCredentials` (with a broad session policy the agent could otherwise call it on its own credentials, with a duration alone, which adds no layer, and get a key nobody recorded), role assumption is always denied, and the escalation guard's `low` denies IAM access keys. On a cactus role the `AssumeRole` event serves the same way (with guards scoped onto the role's session, its key is recorded too, and the scoping calls the role session itself made are not taken for the issuer). The agent's calls carry the role session (`session-<id>`, a name that identifies the session and never the user, since the caller picks it) with you as source identity, which only a principal the trust policy allows can set. Since revocation matches that name, a session takes one profile per role.

### How credentials reach the container

- **One `credential_process` per profile**, in a session directory mounted read-only as the container's `~/.aws`, listing only the session's profiles. No HTTP server, no token to steal, no `~/.aws/credentials`: the AWS CLI v2, SDKs, Terraform, CDK and SDK-based MCP servers work; tools needing a static credentials file do not, by design.
- **Half an hour each, renewed every 15 minutes**, each file written atomically, never past your own credentials' end, on STS's regional endpoint (the global one refuses the call). Short, because taking access back cannot be faster (below).
- **SSO reminders.** Half an hour before the SSO sign-in behind a profile ends (and again if it ends), the terminal, the Web UI and the VS Code extension name the `aws sso login` to run, and offer **Sign in**: the server runs `aws sso login --no-browser` on the host for the profile and hands the page the address to approve, nothing else; a new sign-in is noticed within half a minute and the credentials renewed at once, through the container's files as at any renewal. A profile's credentials resolve as the `aws` CLI's do, the role credentials it cached included (`~/.aws/cli/cache`, read and written on the host only): Cactus keeps working as long as the CLI does.
- **AWS Credential Daemon as the source.** A profile whose `credential_process` runs `creds get` is resolved like any other, so nothing new runs on the host and no socket is opened by Cactus; its own CLI is asked, with the profile's options, for the two things only the daemon knows. Its boundary, and a `--policy`, are scoped layers on what it serves, and STS stops at three: Cactus counts them at the start and keeps its guards to the rest, at every grant too, rather than meeting a refusal in the middle of a session. A short parent (an `aws login` credential, 15 minutes) bounds the session's credentials, which are then renewed halfway through their life: a fixed threshold longer than their life would make every tick a renewal. When its sign-in can no longer renew itself is the daemon's to say (`creds list`): read every five minutes, told once per change. Its socket is the door to every credential it seals, so the places it lives can never be mounted, as `~/.aws` cannot.
- **AWS through MCP only is a deny, not a filter** (`mcp_only`). The AWS MCP Server marks the requests it forwards (`aws:ViaAWSMCPService`), so the guard layer can refuse every other one where AWS decides, for any agent and any tool on the session's profiles (the agent's own Bedrock sign-in is scoped down to calling models instead). Two requests without the mark pass: the server's check of its own action, and what a service does for the session after a request through the server. The server's own tools are not filtered, and what they may do is the rest of the session policy. Filtering commands in a hook would be the agent's to bypass, and the server now runs scripts rather than single commands.

### How the agent asks for permissions

1. `cactus-perm`, in the container, writes the request as a file in the session's request directory, the only one it can write.
2. The host reads it with size limits, strips control characters and shows it to you as data. It writes the answer where the container can only read.
3. A granted statement becomes an `Allow` in the profile's session layer. Cactus scopes new credentials with it at once, never beyond your own permissions or past a deny.

Access Analyzer and the AI review are advice shown next to the request.

Access Troubleshooter is advice too, read on the host. The agent passes on only the authorization ID of its `AccessDenied`; the host reads the denial with the user's credentials and shows it to the user. The details name policies, SCPs included, that the agent has no reason to know, so the host never writes them where the container reads; the agent is told not to fetch them itself, which only a session policy allowing `iam:GetRequestAuthorization*` would let it do (no AWS-managed read-only policy is narrowed to exclude it: a deny there would cost every session a guard layer). They serve two things the user cannot see from the request: the exact action and resource to grant, and whether a grant can help at all, since a grant widens only the session layer.

A request that only gives permissions back is applied without asking: it can only narrow the session, so the user has no decision to make, and waiting for an answer would keep the permission longer. What the user decided for later sessions stays theirs: a grant saved for the workspace leaves the session only, and its saved copy is removed by the user alone.

**Changing the access while the session runs.** A session's AWS access lives on the host (the policies it scopes with, the credential files it writes, renewed every few minutes anyway), so the profiles, their credentials, session policies, ceiling and region, and the guards can change without touching the container: the new layers are resolved and every new credential issued first, and only then are the files replaced, so a refusal changes nothing. What the container was built and started with (agents, editor, image, mounts, the network allowlist's proxy, git, the analyses, the budget) stays until the next start; so does `mcp_only`, whose MCP server the agents load when they start. Loosening is the user's decision, made in the Web UI as at a start; tightening has the same limit as taking a grant back (below).

### Taking access back

STS cannot cancel credentials, and scoped ones share the issue time of the session they come from, so they cannot be revoked apart from it. Removing a grant or revoking a session writes new, narrower credentials (or none) at once and deletes the old files; a copy someone took keeps working until it expires, at most 30 minutes, and Cactus says until when: the reason for the short lifetime. Revoking your own session in IAM would revoke the scoped copies too, but an Identity Center role belongs to Identity Center, and it would end your own work. On a cactus role the old credentials are denied in IAM as well (`aws:userid` of that role session, `aws:TokenIssueTime` before the cutoff), in an inline policy of the role that drops entries once they can match nothing; the cutoff comes from STS's own clock (the expiration less the duration asked for), so a host clock that is off neither spares the old credentials nor denies the new.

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
| **Analysis sandbox** | A throw-away, read-only container with no capabilities and only the prompt mounted, optionally limited to the model's API (`egress.analysis`). It runs the sessions' agent CLI, signed in as they are (the shared login, or on Bedrock the agent profile's temporary credentials scoped down to calling models, as every session container gets them). Claude's tools are removed by one switch; Codex's are turned off by name, pinned to the version that list was checked against. |
| **Amazon Nova on Bedrock** | One call without tools, from the host, with a profile no container sees. |

The engine and the agent's sign-in are separate choices.

- **Data, not instructions.** Session data is wrapped in markers made of a random value; a copy planted in the data is removed and raises an alert. Instructions in the data are reported, never followed, and the answer must match a fixed schema.
- **Deterministic findings.** Cactus, not the model, finds high-impact actions, denied access and identity conflicts.
- **A refusal is a finding, not a failure.** Session data can be written to make the model refuse (a context bomb, or a hijacked agent blinding its own review), so a refusal is recognised per engine (the Claude CLI's `refusal` stop, Codex's flagged-prompt errors, Bedrock's `content_filtered` and `guardrail_intervened`, an answer that only declines) and alerts by itself. Cactus then narrows down which part caused it with a few more calls, a fixed number per kind of review, reviews the rest, and lists the part left by time and tool, never sending it again: silently falling back to the deterministic checks would hand the attacker exactly the blind spot it wanted.
- **Only what the review needs.** Secret values, environment dumps and long encoded blobs are replaced in code, before any model call, by their length and a short fingerprint: the reviewer judges actions, not data, and those values are what a context bomb is made of.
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
- **A scheduled session is a start made later, not a new path.** Its options are the start form's, kept in the schedule on your computer and read with the same parser when it runs, so a start's checks apply on the configuration of then. A local one starts in the Web UI's server, where its permission requests are answered; its first instruction goes to the agent's CLI like a resume, in a new conversation.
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

Each key lives on the page of its area; Settings keeps what belongs to no page. A page's most-changed keys sit in a bar. A choice there changes the next sessions started from the page, not the file: a default is a decision of its own, made in *Configure* or with **Save as default**, so trying a value for one session never changes every later one. The bar's choices reach a start as the form's fields or the `-s` items they stand for, shown in its command. Other changes wait for **Save**, which checks the whole file. Nothing is written without your click. What is chosen per start (profiles, workspace) stays in the start's form, never a bar that would make it everyone's default.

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
- **No wall between sessions beyond their containers**: what one session pushes, writes to AWS or leaves in the agent's home can reach another. Cactus flags it ([Sessions side by side](container.md#sessions-side-by-side)) and refuses only nested workspaces.
