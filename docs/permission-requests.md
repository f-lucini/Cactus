# Permission requests

When the agent needs an AWS permission the session lacks, or a host the [network allowlist](egress.md) refuses, it asks you with `cactus-perm`. You see the whole request, decide, and can take permissions back at any time.

**Topics**

- [What a session gets](#what-a-session-gets)
- [Answering a request](#answering-a-request)
- [Checks before you answer](#checks-before-you-answer)
- [Requests for a host](#requests-for-a-host)
- [Requests to push a branch](#requests-to-push-a-branch)
- [What the agent receives](#what-the-agent-receives)
- [Taking permissions back](#taking-permissions-back)
- [Turning requests off](#turning-requests-off)
- [How it works](#how-it-works)

## What a session gets

Requests are on by default (`ask_access: true`), and give each session:

- **Instructions for the agent**, which its own settings cannot override: its profiles and policies, how to ask, and the rules (report an `AccessDenied`; never work around it or look for other credentials). Claude Code reads them from `/etc/claude-code/CLAUDE.md`, Codex from `/etc/codex/requirements.toml` (readable copy: `/etc/codex/AGENTS.md`).
- **The `cactus-perm` command**, to send a request and wait for your answer.

A request names the profile, the reason, up to 10 `Allow` statements (`Action`, `Resource`, optional `Condition`) and the expected calls. To try it in the container:

```bash
echo '{"reason": "test", "statements": [{"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "*"}], "expected_calls": ["aws s3 ls"]}' | cactus-perm request
cactus-perm wait <id>          # repeat while "pending"
```

## Answering a request

It appears where you started the session (terminal, Web UI or VS Code):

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
| `y` Approve | Added to the profile's inline session policy for this session, with new credentials at once |
| `a` Always | The same, and saved for this workspace: later sessions start with them (the start table shows `N granted statement(s)`) |
| `e` Edit | Opens the statements to narrow them, in your editor (`editor` setting, else `$VISUAL`, `$EDITOR`, `nano` or `vi`) or the Web UI. You see the diff and answer again |
| `n` Deny, or no answer possible | Denied; the agent is told not to ask again |

Lines starting with `!` warn about wildcards, `Resource: *`, IAM, STS, KMS or audit actions, destructive or code-running actions, or a missing reason or expected calls. Nothing is refused for you. Only a request Cactus cannot apply goes back to the agent: not JSON, an unknown profile, a statement without `Action` or `Resource`, or too large for the inline policy.

A new permission works at once in the AWS CLI, but a process that loaded credentials at start (an MCP server, a notebook, an SDK client) keeps the old ones until they expire, so the agent is told to restart it.

## Checks before you answer

When the analysis is on (`analysis.auto_minutes`, off by default because it sends session data to a model), two checks run on each request. Both are advice, never a decision: if one fails or times out, you answer anyway.

- **AI review.** A model checks whether the request follows from your task and could be narrower, in depth only for broad or risky permissions. It runs on the [analysis engine](reports.md#which-model-runs-the-analyses) (Amazon Nova Micro with `analysis.engine: bedrock`), for three minutes at most.
- **IAM Access Analyzer**, an AWS policy checker (`policy_validation`, on by default with the analysis). `ValidatePolicy` finds actions that do not exist, ARNs that cannot match their action, and conditions that never apply, and offers corrected statements when deleting what it flags is enough. `CheckAccessNotGranted` (does the request grant any of a list of critical actions?) is billed per call, so it is opt-in: `policy_validation.check_access_not_granted: true`.

## Requests for a host

With `egress: allowlist`, the agent can also ask for a host the proxy refuses. It appears in the same places:

```
============================================================
NETWORK REQUEST 1726560000456  (egress allowlist, HTTPS on port 443)
============================================================
Reason:
  Task: install the dependencies. The build downloads from the vendor's registry.
Expected calls:
  - npm install --registry https://registry.example.com
Hosts to allow:
  - registry.example.com
Warnings:
  ! an allowed host is a way out for data as well as in: approve the hosts the task needs, ...
Allow these hosts? [y] yes, this session  [a] always on this workspace  [N] no:
```

| Answer | Effect |
|---|---|
| `y` Approve | The proxy lets the hosts through at once, for this session; nothing restarts |
| `a` Always | The same, and saved for this workspace (`~/.cactus/workspaces/<hash>/egress-allow.json`): later sessions start with them. Delete the file, or a line of it, to stop |
| `n` Deny | Denied; the agent is told not to ask again |

A request names up to 10 host names, or `*.domain` patterns (warned about). There is nothing to edit: deny, and the agent can ask for a narrower host. A request goes back to the agent, unasked, when its host is on the deny list (only `egress.undeny` in your configuration lifts it), when every host is already allowed (the proxy's `403` said why: a private address, a port other than 443), or when the session's network is open. Approved hosts never reach private addresses; for those, use `egress.allow`.

## Requests to push a branch

In [clone mode](git.md#clone-mode), the agent asks with the same command for a branch of its copy to be pushed to your repository. You see its commits and diff and answer `y` or `n`; there is nothing to edit or save for later.

## What the agent receives

`approved`, `denied`, `rejected` (fix and send again) or `pending` (wait again). After an edit, the answer carries what you granted and the diff; the agent is told to work with that and tell you if it is not enough.

Every request and answer is kept in `permission-requests.jsonl` and shown in the [activity report](reports.md).

## Taking permissions back

In the Web UI, **Permissions → Granted to running sessions** lists each session's grants beyond its policies:

| Action | Effect |
|---|---|
| Trash icon on a grant | New credentials without that grant; it is also removed from the workspace if saved there |
| **Remove all additional permissions** | The same for every grant: only the starting policies remain |
| **Revoke AWS session** | Credential files and git tokens are deleted and renewal stops: AWS commands fail, the container and editor keep running |

The agent can also give back one of its own grants in its next request (`"remove": ["<id>"]`), which you approve like any request. It can name only grants, by their request id: the session policies and the [escalation guard](session-policies.md#escalation-guard)'s denies are decided on your machine and are not grants.

Each action also **revokes the credentials issued before it**, which would otherwise stay valid for up to an hour: Cactus adds a deny for them to the role, with your credentials. That needs `iam:GetRolePolicy`, `iam:PutRolePolicy` and `iam:DeleteRolePolicy` on the Cactus roles ([Prerequisites and permissions](aws-setup.md#prerequisites-and-permissions)); without them, the UI warns that old credentials stay valid until they expire. The deny takes a few seconds to apply.

In a terminal session, [live monitoring](reports.md#live-monitoring) alerts offer to revoke, and `cactus stop` always ends it.

## Turning requests off

Set `ask_access: false`, or use `cactus start --ask-access false`: the session then has neither the instructions nor `cactus-perm`.

## How it works

Why it is built this way: [How the agent asks for permissions](design/overview.md#how-the-agent-asks-for-permissions) and [Taking access back](design/overview.md#taking-access-back), in [Architecture and design](design/overview.md).
