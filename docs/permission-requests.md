# Permission requests

When the agent needs an AWS permission the session lacks, or a host the [network allowlist](egress.md) refuses, it asks you with `cactus-perm`. You see the whole request, decide, and can take permissions back at any time.

**In short:** requests appear where you started the session (terminal, Web UI or VS Code). Take grants back under *Permissions* in the Web UI.

## What a session gets

With `ask_access: true` (the default), each session gets:

- **Instructions for the agent**, which its own settings cannot override: its profiles and policies, how to ask, and the rules (report an `AccessDenied`; never work around it or look for other credentials). [Where each agent reads them](agents-and-editors.md#what-each-agent-is-told).
- **The `cactus-perm` command**, to send a request and wait for your answer.

A request names the profile, the reason, up to 10 `Allow` statements (`Action`, `Resource`, optional `Condition`) and the expected calls. To try one:

```bash
echo '{"reason": "test", "statements": [{"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "*"}], "expected_calls": ["aws s3 ls"]}' | cactus-perm request
cactus-perm wait <id>          # repeat while "pending"
```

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
| `e` Edit | Opens the statements in the Web UI or your editor (`editor`, else `$VISUAL`, `$EDITOR`, `nano`, `vi`) to narrow them. You see the diff and answer again |
| `n` Deny | Denied (also when nobody can answer); the agent is told not to ask again |

- **Warnings**: lines starting with `!` flag wildcards, `Resource: *`, IAM, STS, KMS or audit actions, destructive or code-running actions, or a missing reason or expected calls. Nothing is refused for you.
- **Rejected**: only a request Cactus cannot apply goes back to the agent: not JSON, an unknown profile, a statement without `Action` or `Resource`, or too large for the inline policy.
- **The session's own role**: a grant that would allow changing it also brings a deny on that, so the session cannot rewrite its role's denies.
- **Long-running tools**: the AWS CLI sees a grant at once, but a process that loaded credentials at start (an MCP server, a notebook, an SDK client) needs a restart; the agent is told so.

## Checks before you answer

With the analysis on (`analysis.auto_minutes`, off by default: it sends session data to a model), two checks advise you. If one fails or times out, you answer anyway.

- **AI review**: does the request follow from your task, and could it be narrower? In depth only for broad or risky permissions; on the [analysis engine](reports.md#which-model-runs-the-analyses) (Nova Micro with `bedrock`), three minutes at most.
- **IAM Access Analyzer** (`policy_validation`, on with the analysis): `ValidatePolicy` finds actions that do not exist, ARNs that cannot match their action and conditions that never apply, and offers corrected statements when deleting what it flags is enough. `CheckAccessNotGranted` (does it grant a critical action?) is billed per call, so opt in with `policy_validation.check_access_not_granted: true`.

## Requests for a host

With `egress: allowlist`, the agent can also ask for up to 10 hosts the proxy refuses, or `*.domain` patterns (warned about). You see the reason, expected calls, hosts and warnings.

`y` lets the hosts through at once, with nothing restarted. `a` also saves them for later sessions in `~/.cactus/workspaces/<hash>/egress-allow.json` (delete the file, or a line, to stop). `n` denies.

Nothing to edit: deny, and the agent can ask for a narrower host. Cactus sends a request back to the agent without asking you when:

- a host is on the deny list (only `egress.undeny` lifts it);
- a host is already allowed (the proxy's `403` gave the real reason, such as a private address or port);
- the network is open.

Approved hosts never reach private addresses; use `egress.allow`.

## Requests to push a branch

In [clone mode](git.md#clone-mode), the agent asks with the same command to push a branch to your repository.

## What the agent receives

`approved`, `denied`, `rejected` (fix and resend) or `pending` (wait again). After an edit it gets what you granted and the diff, and tells you if that is not enough. Every request and answer is kept in `permission-requests.jsonl` and shown in the [activity report](reports.md).

## Taking permissions back

*Permissions › Granted to running sessions*, in the Web UI:

| Action | Effect |
|---|---|
| Trash icon on a grant | New credentials without it; also removed from the workspace if saved there |
| **Remove all additional permissions** | The same for every grant: only the starting policies remain |
| **Revoke AWS session** | Credential files and git tokens are deleted and renewal stops. AWS commands fail; the container and editor keep running |

The agent can also give back its own grant in a request (`"remove": ["<id>"]`), which you approve as usual. It can name only grants, by request id, not session policies or [escalation guard](session-policies.md#escalation-guard) denies.

Each action also revokes credentials already issued (otherwise valid up to an hour), within seconds, cut off by AWS's clock, not your machine's. If the revocation does not stay in the role's policy (another writer keeps removing it), it is reported as failed. That needs `iam:GetRolePolicy`, `iam:PutRolePolicy` and `iam:DeleteRolePolicy` on the Cactus roles ([permissions](aws-setup.md#prerequisites-and-permissions)); without them, the UI warns.

In a terminal, [live monitoring](reports.md#live-monitoring) alerts offer to revoke; `cactus stop` always works.

## Turning requests off

`ask_access: false` or `--ask-access false`: no instructions and no `cactus-perm`.

## Security

- **A prompt injection can ask too**: check that the request follows from your task; narrow flagged statements with `e`.
- **`a` and `*.domain` reach further**: prefer `y` and exact hosts.
- **An allowed host is a way out for data**, as well as in.

## How it works

Design: [How the agent asks for permissions](design/overview.md#how-the-agent-asks-for-permissions), [Taking access back](design/overview.md#taking-access-back).
