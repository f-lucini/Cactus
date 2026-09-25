# Permission requests

When the agent needs an AWS permission the session does not have, it asks you with the `cactus-perm` command. You see the complete request and decide. You can also take permissions back, or revoke the session's AWS access, at any time.

**Topics**

- [How it works](#how-it-works)
- [Answering a request](#answering-a-request)
- [Checks before you answer](#checks-before-you-answer)
- [What the agent receives](#what-the-agent-receives)
- [Taking permissions back](#taking-permissions-back)
- [Turning requests off](#turning-requests-off)
- [Design notes](#design-notes)

## How it works

Permission requests are on by default (`ask_access: true`). Each session then gets:

- **Instructions for the agent**: a read-only `CLAUDE.md` loaded by Claude Code as managed instructions, with the session's profiles and policies, the rules (report an `AccessDenied`, do not work around it or look for other credentials), and how to ask. Check it in the container with `cat /etc/claude-code/CLAUDE.md`.
- **The `cactus-perm` command**, which the agent uses to send a request and wait for your answer.

A request names the profile, the reason, the statements (up to 10 `Allow` statements with `Action`, `Resource` and an optional `Condition`), and the calls the agent expects to make. It can also give back permissions granted earlier.

You can try it from the container's terminal:

```bash
echo '{"reason": "test", "statements": [{"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "*"}], "expected_calls": ["aws s3 ls"]}' | cactus-perm request
cactus-perm wait <id>          # repeat while "pending"
```

## Answering a request

The request appears on the terminal that started the session, and in the Web UI and VS Code for sessions started there:

```
============================================================
PERMISSION REQUEST 1726560000123  (profile default, account 111122223333)
============================================================
Reason:
  Task: upload the build report. Needs s3:PutObject on the reports prefix.
Expected calls:
  - aws s3 cp ./report.json s3://example-bucket/reports/report.json
Statements to add to the inline session policy (within the role's ceiling):
[
  {"Sid": "Grant1726560000123", "Effect": "Allow",
   "Action": ["s3:PutObject"], "Resource": ["arn:aws:s3:::example-bucket/reports/*"]}
]
Inline session policy after approval: 412/2048 characters.
Grant it? [y] yes, this session  [a] always on this workspace  [e] edit the statements first  [N] no:
```

| Answer | Effect |
|---|---|
| `y` Approve | The statements are added to the profile's inline session policy for this session; new credentials are issued at once |
| `a` Always | The same, and the statements are saved for this workspace: every later session on it starts with them (the start table shows `N granted statement(s)`) |
| `e` Edit | The statements open in your editor (the `editor` setting, else `$VISUAL`, `$EDITOR`, `nano` or `vi`; in the Web UI, in the page). Narrow a resource, drop an action, add a condition; you see the diff and are asked again |
| `n` Deny, or no answer possible | Denied. The agent is told not to repeat the request |

Lines starting with `!` are warnings: wildcards, `Resource: *`, IAM, STS, KMS or audit actions, destructive or code-running actions, a missing reason or expected calls. They inform your decision; nothing is refused on your behalf. Only a request that cannot be applied as sent (not JSON, an unknown profile, a statement without `Action` or `Resource`, a result too large for the inline policy) goes back to the agent to be fixed and sent again.

The AWS CLI uses a new permission immediately: each command is a new process and reads the session's credentials file again. A process that resolved its credentials when it started, such as an MCP server, a notebook or anything holding an AWS SDK client, keeps the old session in memory until it expires; the agent is told to restart it before retrying, rather than report the grant as not working.

## Checks before you answer

With the analysis enabled (`analysis.auto_minutes`, off by default because it sends data to a model), two checks run on each request and appear next to it:

- **AI review.** A model compares the request with what you actually asked in the session, and says whether it follows from your task, whether it is wider than needed, and what a narrower alternative would be. It goes into depth only for broad or risky permissions. It runs in the analysis sandbox, or on Amazon Nova Micro with `analysis.engine: bedrock` ([Analyses on Bedrock](reports.md#analyses-on-bedrock-instead-of-claude)), and is limited to three minutes.
- **IAM Access Analyzer** (`policy_validation`, on by default when the analysis is on). `ValidatePolicy` finds actions that do not exist, ARNs that cannot match their action, and conditions that never apply. When a finding can be fixed by deleting exactly what it points at, you are offered the corrected statements first. `CheckAccessNotGranted`, which asks whether the request would grant any of a list of critical actions, is billed per call, so it is opt-in (`policy_validation.check_access_not_granted: true`).

Both are advice. A check that fails or times out is reported, and you answer anyway.

## What the agent receives

The agent gets `approved`, `denied`, `rejected` (fix and send again) or `pending` (wait again). When you edited the statements, the answer says so and carries the statements actually granted and the diff; the agent is told to work with those and to tell you if they are not enough, rather than ask again.

Every request and answer is logged in the session record (`permission-requests.jsonl`) and appears in the [activity report](reports.md), which compares each request with your task and with what the session did afterwards.

## Taking permissions back

In the Web UI, **Permissions → Granted to running sessions** lists what each running session received beyond its policies:

| Action | Effect |
|---|---|
| Trash icon on a grant | New credentials without that grant; a grant saved for the workspace is also removed from it |
| **Remove all additional permissions** | The same for every grant: the session keeps only the policies it started with |
| **Revoke AWS session** | Renewal stops and the credential files are deleted: AWS commands in the container fail from then on. The container and VS Code keep running. Git tokens, if any, are removed too |

The agent can also give a permission back itself, by naming it in its next request (`"remove": ["<id>"]`).

New credentials alone would leave the old ones valid for up to an hour, so each of these actions also **revokes the credentials issued before it**: Cactus adds a deny for this session's older credentials to the role, from your machine, with your own credentials. Your permission set needs `iam:GetRolePolicy`, `iam:PutRolePolicy` and `iam:DeleteRolePolicy` on the Cactus roles ([Permissions](aws-setup.md#permissions)); without them the action still applies to new credentials, and the UI tells you that the old ones stay valid until they expire. IAM takes a few seconds to apply the deny everywhere.

Sessions started from the terminal are revoked from their terminal: the [live monitor](reports.md#live-monitoring) offers it when it raises an alert, and `cactus stop` always ends the session.

## Turning requests off

```yaml
ask_access: false          # or: cactus start --ask-access false
```

The session then has neither the instructions nor `cactus-perm`.

## Design notes

- **Files, not a network endpoint.** Requests go through two directories shared with the container, one for requests and one, read-only, for answers. Nothing listens on a port, and it works the same on every platform.
- **Everything from the container is untrusted.** Requests are size-limited, checked field by field, stripped of control characters before they are printed, and never followed through symbolic links. The request text was written by the agent, and is shown to you as data.
- **Grants cannot exceed the ceiling.** A grant is an `Allow` in the inline session policy: it cannot go beyond the role's policy or lift a deny.
