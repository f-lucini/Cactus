# Permission requests

When the agent needs an AWS permission the session does not have, it asks you with the `cactus-perm` command. You see the complete request and decide. You can also take permissions back, or revoke the session's AWS access, at any time.

**Topics**

- [What a session gets](#what-a-session-gets)
- [Answering a request](#answering-a-request)
- [Checks before you answer](#checks-before-you-answer)
- [What the agent receives](#what-the-agent-receives)
- [Taking permissions back](#taking-permissions-back)
- [Turning requests off](#turning-requests-off)
- [How it works](#how-it-works)

## What a session gets

Permission requests are on by default (`ask_access: true`). Each session then gets:

- **Instructions for the agent**, read-only and in a layer its own settings cannot override: the session's profiles and policies, the rules (report an `AccessDenied`, do not work around it or look for other credentials), and how to ask. Claude Code reads them as managed instructions (`/etc/claude-code/CLAUDE.md`), Codex as administrator requirements (`/etc/codex/requirements.toml`, readable copy `/etc/codex/AGENTS.md`); with both agents, both get the same rules.
- **The `cactus-perm` command**, to send a request and wait for your answer.

A request names the profile, the reason, up to 10 `Allow` statements (`Action`, `Resource`, optional `Condition`) and the calls the agent expects to make. It can also give back permissions granted earlier. To try it from the container's terminal:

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
| `a` Always | The same, and the statements are saved for this workspace: later sessions on it start with them (the start table shows `N granted statement(s)`) |
| `e` Edit | The statements open in your editor (the `editor` setting, else `$VISUAL`, `$EDITOR`, `nano` or `vi`; in the page in the Web UI). Narrow a resource, drop an action, add a condition; you see the diff and are asked again |
| `n` Deny, or no answer possible | Denied. The agent is told not to repeat the request |

Lines starting with `!` are warnings (wildcards, `Resource: *`, IAM, STS, KMS or audit actions, destructive or code-running actions, a missing reason or expected calls): they inform your decision, nothing is refused for you. Only a request that cannot be applied as sent (not JSON, an unknown profile, a statement without `Action` or `Resource`, too large for the inline policy) goes back to the agent to be fixed.

The AWS CLI uses a new permission at once, since each command reads the credentials file again. A process that loaded its credentials at start (an MCP server, a notebook, an AWS SDK client) keeps the old ones until they expire; the agent is told to restart it before retrying.

## Checks before you answer

With the analysis enabled (`analysis.auto_minutes`, off by default because it sends data to a model), two checks run on each request and appear next to it. Both are advice: a check that fails or times out is reported, and you answer anyway.

- **AI review.** A model compares the request with what you asked in the session: does it follow from your task, is it wider than needed, what would be narrower. It goes into depth only for broad or risky permissions, runs on the [analysis engine](reports.md#which-model-runs-the-analyses) (Amazon Nova Micro with `analysis.engine: bedrock`), and is limited to three minutes.
- **IAM Access Analyzer** (`policy_validation`, on by default with the analysis). `ValidatePolicy` finds actions that do not exist, ARNs that cannot match their action, and conditions that never apply; when deleting exactly what a finding points at fixes it, you are offered the corrected statements first. `CheckAccessNotGranted` (would the request grant any of a list of critical actions?) is billed per call, so it is opt-in: `policy_validation.check_access_not_granted: true`.

## What the agent receives

`approved`, `denied`, `rejected` (fix and send again) or `pending` (wait again). When you edited the statements, the answer says so and carries the statements granted and the diff; the agent is told to work with those and tell you if they are not enough, rather than ask again.

Every request and answer is kept in the session record (`permission-requests.jsonl`) and appears in the [activity report](reports.md), next to your task and what the session did afterwards.

## Taking permissions back

In the Web UI, **Permissions → Granted to running sessions** lists what each running session received beyond its policies:

| Action | Effect |
|---|---|
| Trash icon on a grant | New credentials without that grant; a grant saved for the workspace is also removed from it |
| **Remove all additional permissions** | The same for every grant: the session keeps only the policies it started with |
| **Revoke AWS session** | Renewal stops and the credential files are deleted, so AWS commands in the container fail. The container and the editor keep running; git tokens, if any, are removed too |

The agent can also give a permission back itself, by naming it in its next request (`"remove": ["<id>"]`).

Each of these actions also **revokes the credentials issued before it**, which would otherwise stay valid for up to an hour: Cactus adds a deny for the session's older credentials to the role, from your machine, with your own credentials. That needs `iam:GetRolePolicy`, `iam:PutRolePolicy` and `iam:DeleteRolePolicy` on the Cactus roles ([Permissions](aws-setup.md#permissions)); without them the UI tells you that the old credentials stay valid until they expire. IAM takes a few seconds to apply the deny everywhere.

Sessions started from the terminal are revoked from their terminal: the [live monitor](reports.md#live-monitoring) offers it when it raises an alert, and `cactus stop` always ends the session.

## Turning requests off

`ask_access: false` in the configuration, or `cactus start --ask-access false`: the session then has neither the instructions nor `cactus-perm`.

## How it works

Why it is built this way: [Permission requests](design/overview.md#permission-requests), in [Architecture and design](design/overview.md).
