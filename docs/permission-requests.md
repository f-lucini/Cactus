# Permission requests

When the agent needs an AWS permission or a host the [allowlist](egress.md) refuses, it asks you with `cactus-perm`: access just in time, taken back at any time.

<!-- cards -->
- 🙋 [Just-in-time access](#answering-a-request): the agent asks for exact statements and says why; you approve, edit or deny.
- 🎯 [Least privilege](#least-privilege-drafts-with-iam-policy-autopilot): the agent drafts its request from code with IAM Policy Autopilot.
- 🔍 [Automatic checks](#checks-before-you-answer): Access Troubleshooter, IAM Access Analyzer and an AI review advise.
- ⏱️ [Take it back](#taking-permissions-back): remove a grant or revoke the session, effective at once.

**In short:** requests appear where you started the session (terminal, Web UI or VS Code). Take grants back under *Permissions* in the Web UI.

![The agent asks with cactus-perm, checks advise, you approve, new credentials arrive at once](images/cactus-request.png)

## What a session gets

With `ask_access: true` (the default) the agent, or the editor's own AI with Cursor and Kiro, gets `cactus-perm` and [managed instructions](agents-and-editors.md#what-each-agent-is-told) it cannot override: its profiles and policies, how to ask, and the rules (report an `AccessDenied`; never work around it or look for other credentials).

A request names the profile, the reason, up to 10 `Allow` statements (`Action`, `Resource`, optional `Condition`) and the expected calls:

```bash
echo '{"reason": "test", "statements": [{"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "*"}], "expected_calls": ["aws s3 ls"]}' | cactus-perm request
cactus-perm wait <id>          # repeat while "pending"
```

When the `AccessDenied` gives an authorization ID, the agent adds it (`"authorization_id"`, and `"region"` of the denied call) and may leave the statements out: see [Access Troubleshooter](#checks-before-you-answer).

## Least-privilege drafts with IAM Policy Autopilot

The agent is told to ask for exact actions, drafted with `iam-policy-autopilot` (AWS open source, in the container) from boto3 code or a Terraform plan. It needs no credentials and changes nothing, but downloads AWS service data.

```bash
iam-policy-autopilot generate-policies lambda/handler.py --pretty     # Python files, not a directory
terraform plan -out=plan.tfplan && terraform show -json plan.tfplan > plan.json
iam-policy-autopilot generate-policies plan.json --tf-dir ./infrastructure --pretty
```

The draft is generous: the agent trims it to the task and fills in real ARNs before asking. It is told to avoid `--upload-policies` and `fix-access-denied`, which can create IAM policies.

## Answering a request

In the Web UI (*Permissions*, or the session's details), with the checks' findings when they ran:

![A pending request in the Web UI: the reason, the expected calls, the permission it gives back, the AI review and Access Analyzer, the statements and the answers (made-up data)](images/ui-permission-request.png)

In the terminal that started the session:

![The same request in the terminal: profile and account, reason, expected calls, statements, the size of the session policy, Access Analyzer, and the prompt (made-up data)](images/ui-request-terminal.png)

As text:

```
PERMISSION REQUEST 1726560000123  (profile default, account 111122223333)
Reason:
  Task: upload the build report. Needs s3:PutObject on the reports prefix.
Expected calls:
  - aws s3 cp ./report.json s3://example-bucket/reports/report.json
Statements to add to the session policy (never beyond your own permissions):
  [{"Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["arn:aws:s3:::example-bucket/reports/*"]}]
Session policy after approval: 412/2048 characters.
Grant it? [y] yes, this session  [a] always on this workspace  [e] edit the statements first  [N] no:
```

| Answer | Effect |
|---|---|
| `y` Approve | Added to the profile's session policy, with new credentials at once. It cannot give more than the profile itself can do: a grant your permission set lacks stays denied |
| `a` Always | The same, saved for this workspace: every later session there gets it on top of its session policy, a narrower one too (`N granted statement(s)` in the start table; the Web UI's start panel says so under **AWS profiles**). Review and remove them under *Permissions › Saved for workspaces* |
| `e` Edit | Opens the statements in the Web UI or your editor (`editor`, else `$VISUAL`, `$EDITOR`, `nano`, `vi`) to narrow them; you see the diff and answer again |
| `n` Deny | Denied (also when nobody can answer); the agent is told not to ask again |

- **Warnings** (`!` lines) flag wildcards, `Resource: *`, IAM, STS, KMS or audit actions, destructive or code-running actions, a missing reason or expected calls. Nothing is refused for you.
- **Rejected** back to the agent: only what cannot be applied (not JSON, unknown profile, no `Action` or `Resource`, too large: the named policies, the inline file and the grants share 2,048 characters).
- **Long-running tools** (an MCP server, a notebook, an SDK client) need a restart to see a grant (the AWS CLI sees it at once); the agent is told so.

## Checks before you answer

**Access Troubleshooter**, whenever the request carries the authorization ID of the `AccessDenied` behind it (no setting: it is a free, read-only IAM call). Cactus calls `GetRequestAuthorizationDetails` with your own credentials (it needs `iam:GetRequestAuthorizationDetails`) and adds to the warnings:

- what was denied, exactly: the action and the resource, and by what (this session's policy, your own permissions or boundary, an SCP or RCP, the resource's policy), with the policies' names; an SCP or RCP is read level by level, as AWS does: a root, organizational unit or account whose own policies do not allow the call is named, even when another level allows it. Only what IAM's details show is named: SCPs and RCPs only when one of them took part in the decision;
- **which layer is not known** when IAM's details name no policy for the denial (seen for calls a service such as CloudFormation makes on your behalf): approving helps only if it was this session's policy;
- **approving changes nothing** when what denied the call is not this session's policy: a grant widens only that, never an SCP or your permission set;
- whether the statements cover the denied call, or are wider than it; with no statements, the request asks for exactly what was denied (`statements built by the host from the denied call`).

The details stay on your computer: the agent sees only your answer (and, when Cactus built them, the statements granted). If the details are not found (recorded a few seconds after the denial, kept 24 hours, read in the denied call's region), the warning says so and you answer anyway.

With `analysis.auto_minutes` set (off by default: it sends session data to a model), two more checks advise; if one fails or times out, you answer anyway.

- **AI review**: does the request follow from your task, could it be narrower? In depth only for broad or risky permissions; on the [analysis engine](reports.md#which-model-runs-the-analyses), three minutes at most.
- **IAM Access Analyzer** (`policy_validation`, on with the analysis): `ValidatePolicy` finds unknown actions, ARNs that cannot match and conditions that never apply, and offers corrected statements when deleting what it flags is enough. `CheckAccessNotGranted` (critical actions) is billed per call: `policy_validation.check_access_not_granted: true`.

## Requests for a host

With `egress: allowlist`, the agent can ask for up to 10 hosts, or `*.domain` patterns (warned about). `y` lets them through at once; `a` also saves them in `~/.cactus/workspaces/<hash>/egress-allow.json` (delete a line to stop); `n` denies, and the agent can ask for a narrower host. There is nothing to edit.

Sent back without asking you: hosts on the deny list (only `egress.undeny` lifts it), hosts already allowed (the proxy's `403` gave the real reason), and any request while the network is open. Approved hosts never reach private addresses; use `egress.allow`.

## Requests to push a branch

In [clone mode](git.md#clone-mode), the agent asks with the same command to push a branch to your repository.

## What the agent receives

`approved`, `denied`, `rejected` (fix and resend) or `pending`; after an edit, what you granted and the diff; for statements Cactus built from a denial, the statements. Never what Access Troubleshooter found. Every request and answer is kept in `permission-requests.jsonl`, on the [timeline](ui.md#session-timeline) and in the [report](reports.md).

## Taking permissions back

*Permissions › Requests › Granted to running sessions*, in the Web UI:

| Action | Effect |
|---|---|
| Trash icon on a grant | New credentials without it; also removed from the workspace if saved there |
| **Remove all additional permissions** | The same for every grant: only the starting policies remain |
| **Revoke AWS session** | Credential files and git tokens are deleted and renewal stops. AWS commands fail; the container and editor keep running |

![Granted to running sessions: a grant with its trash icon, Remove all additional permissions, Revoke AWS session, and what the agent gave back, struck through (made-up data)](images/ui-given-back.png)

*Permissions › Saved for workspaces* lists what was approved with `a` (Always), by workspace and profile, also when no session runs: remove one statement or all of a profile's, and later sessions there no longer get it. A session running on the workspace keeps it until you take it back above.

![Saved for workspaces: each workspace and profile with its saved statements, Remove all and a trash icon per statement (made-up data)](images/ui-saved-for-workspaces.png)

**The agent gives back** its own grants with `"remove": ["<id>"]` in a request, never session policies or [guard](session-policies.md#escalation-guard) denies:

- **Only giving back** (`remove` and no `statements`): applied at once, without asking you, since it can only narrow the session. It shows under the session's grants as **Given back by the agent** (struck through) and on the timeline as *Permission given back by the agent* (`given_back` in the log), never as a pending request or a notification.
- **Together with new statements**: the request card says *new permissions, and gives back #id*; what it gives back is taken away only if you approve.
- **A permission saved for the workspace** leaves the session only: it stays saved for later sessions, until you remove it under *Saved for workspaces*.

Each action writes new credentials at once and deletes the old files, but STS cannot cancel scoped credentials: a copy taken before keeps working until it expires, at most 30 minutes later, and Cactus says until when ([why](design/overview.md#taking-access-back)). On a [cactus role](aws-setup.md#a-cactus-role) the earlier credentials are revoked in IAM instead, for a give-back by the agent as for your removal. In a terminal, [live monitoring](reports.md#live-monitoring) alerts offer to revoke; `cactus stop` always works.

## Turning requests off

`ask_access: false` or `--ask-access false`: no instructions and no `cactus-perm`.

## Security

- **A prompt injection can ask too**: check that the request follows from your task; narrow flagged statements with `e`.
- **A review the model refused** (**AI REVIEW REFUSED** or **PARTIAL**) means something in the request or the chat made it decline, possibly on purpose: read the request yourself, and the chat the line points at, before you answer ([When the model refuses](reports.md#when-the-model-refuses)).
- **`a` and `*.domain` reach further**: prefer `y` and exact hosts.
- **An allowed host is a way out for data**, as well as in.

*How it works and why:* [How the agent asks for permissions](design/overview.md#how-the-agent-asks-for-permissions), [Taking access back](design/overview.md#taking-access-back).
