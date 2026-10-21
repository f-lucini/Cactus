# Permission requests

When the agent needs an AWS permission or a host the [allowlist](egress.md) refuses, it asks you with `cactus-perm`: access just in time, taken back at any time.

<!-- cards -->
- 🙋 [Just-in-time access](#answering-a-request): the agent asks for exact statements and says why; you approve, edit or deny.
- 🎯 [Least privilege by default](#least-privilege-drafts-with-iam-policy-autopilot): the agent drafts its request from code with IAM Policy Autopilot.
- 🔍 [Checks before you answer](#checks-before-you-answer): IAM Access Analyzer and an AI review advise.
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

## Least-privilege drafts with IAM Policy Autopilot

The agent is told to ask for exact actions, drafted with `iam-policy-autopilot` (AWS open source, in the container) from boto3 code or a Terraform plan. It needs no credentials and changes nothing, but downloads AWS service data.

```bash
iam-policy-autopilot generate-policies lambda/handler.py --pretty     # Python files, not a directory
terraform plan -out=plan.tfplan && terraform show -json plan.tfplan > plan.json
iam-policy-autopilot generate-policies plan.json --tf-dir ./infrastructure --pretty
```

The draft is generous: the agent trims it to the task and fills in real ARNs before asking. It is told to avoid `--upload-policies` and `fix-access-denied`, which call AWS and can create IAM policies.

## Answering a request

```
PERMISSION REQUEST 1726560000123  (profile default, account 111122223333)
Reason:
  Task: upload the build report. Needs s3:PutObject on the reports prefix.
Expected calls:
  - aws s3 cp ./report.json s3://example-bucket/reports/report.json
Statements to add to the inline session policy (within the role's ceiling):
  [{"Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["arn:aws:s3:::example-bucket/reports/*"]}]
Inline session policy after approval: 412/2048 characters.
Grant it? [y] yes, this session  [a] always on this workspace  [e] edit the statements first  [N] no:
```

| Answer | Effect |
|---|---|
| `y` Approve | Added to the profile's inline session policy, with new credentials at once |
| `a` Always | The same, and saved for this workspace: later sessions start with it (`N granted statement(s)` in the start table) |
| `e` Edit | Opens the statements in the Web UI or your editor (`editor`, else `$VISUAL`, `$EDITOR`, `nano`, `vi`) to narrow them; you see the diff and answer again |
| `n` Deny | Denied (also when nobody can answer); the agent is told not to ask again |

- **Warnings** (`!` lines) flag wildcards, `Resource: *`, IAM, STS, KMS or audit actions, destructive or code-running actions, a missing reason or expected calls. Nothing is refused for you.
- **Rejected** back to the agent: only what cannot be applied (not JSON, unknown profile, no `Action` or `Resource`, too large).
- **The session's own role**: a grant allowing changes to it brings a deny on that, so the session cannot rewrite its role's denies.
- **Long-running tools** (an MCP server, a notebook, an SDK client) need a restart to see a grant (the AWS CLI sees it at once); the agent is told so.

## Checks before you answer

With `analysis.auto_minutes` set (off by default: it sends session data to a model), two checks advise; if one fails or times out, you answer anyway.

- **AI review**: does the request follow from your task, could it be narrower? In depth only for broad or risky permissions; on the [analysis engine](reports.md#which-model-runs-the-analyses), three minutes at most.
- **IAM Access Analyzer** (`policy_validation`, on with the analysis): `ValidatePolicy` finds unknown actions, ARNs that cannot match and conditions that never apply, and offers corrected statements when deleting what it flags is enough. `CheckAccessNotGranted` (critical actions) is billed per call: `policy_validation.check_access_not_granted: true`.

## Requests for a host

With `egress: allowlist`, the agent can ask for up to 10 hosts, or `*.domain` patterns (warned about). `y` lets them through at once; `a` also saves them in `~/.cactus/workspaces/<hash>/egress-allow.json` (delete a line to stop); `n` denies. Nothing to edit: deny, and the agent can ask for a narrower host.

Sent back without asking you: hosts on the deny list (only `egress.undeny` lifts it), hosts already allowed (the proxy's `403` gave the real reason), and any request while the network is open. Approved hosts never reach private addresses; use `egress.allow`.

## Requests to push a branch

In [clone mode](git.md#clone-mode), the agent asks with the same command to push a branch to your repository.

## What the agent receives

`approved`, `denied`, `rejected` (fix and resend) or `pending`; after an edit, what you granted and the diff. Every request and answer is kept in `permission-requests.jsonl` and in the [report](reports.md).

## Taking permissions back

*Permissions › Granted to running sessions*, in the Web UI:

| Action | Effect |
|---|---|
| Trash icon on a grant | New credentials without it; also removed from the workspace if saved there |
| **Remove all additional permissions** | The same for every grant: only the starting policies remain |
| **Revoke AWS session** | Credential files and git tokens are deleted and renewal stops. AWS commands fail; the container and editor keep running |

The agent can give back its own grants (`"remove": ["<id>"]` in a request), never session policies or [guard](session-policies.md#escalation-guard) denies.

Each action also revokes credentials already issued (otherwise valid up to an hour), within seconds, by AWS's clock; one that does not stay in the role's policy is reported as failed. It needs `iam:GetRolePolicy`, `iam:PutRolePolicy` and `iam:DeleteRolePolicy` on the Cactus roles ([permissions](aws-setup.md#prerequisites-and-permissions)); without them, the UI warns. In a terminal, [live monitoring](reports.md#live-monitoring) alerts offer to revoke; `cactus stop` always works.

## Turning requests off

`ask_access: false` or `--ask-access false`: no instructions and no `cactus-perm`.

## Security

- **A prompt injection can ask too**: check that the request follows from your task; narrow flagged statements with `e`.
- **`a` and `*.domain` reach further**: prefer `y` and exact hosts.
- **An allowed host is a way out for data**, as well as in.

## How it works

Design: [How the agent asks for permissions](design/overview.md#how-the-agent-asks-for-permissions), [Taking access back](design/overview.md#taking-access-back).
