"""
The instructions file Claude reads inside the container (`ask_access`).

Written to `sessions/<id>/context/CLAUDE.md` and mounted read-only at
`/etc/claude-code/CLAUDE.md`, the managed-policy location Claude Code loads
before user and project instructions and that no setting can exclude. It is
context, not enforcement: the restrictions it describes are enforced by AWS.
It comes with the `claude-perm` command, so it also says how to ask for more.
"""

from typing import Any

from .devcontainer import PERM_COMMAND
from .policies import describe_inline, describe_managed


def render_context(session_id: str, states: list[Any]) -> str:
    """
    Args:
        states: the session's ProfileState objects (name, account_id, params.role_arn, policy).
    """
    lines = [
        "# Sandbox session (claude-session)",
        "",
        f"This devcontainer was started by `claude-session` (session `{session_id}`). It holds temporary AWS "
        "credentials (one hour, renewed automatically by the host) restricted by a session policy per profile. "
        "The restrictions below are enforced by AWS on the credentials themselves, not by this file.",
        "",
        "## AWS access",
        "",
        "| Profile | Account | Role | Session policies (managed) | Inline |",
        "|---|---|---|---|---|",
    ]
    for state in states:
        role = state.params.role_arn.rsplit("/", 1)[-1]
        managed = ", ".join(describe_managed(a) for a in state.policy.managed_arns) or "-"
        lines.append(f"| `{state.name}` | {state.account_id} | {role} | {managed} | {describe_inline(state.policy)} |")
    first = states[0].name if states else "default"
    lines += [
        "",
        f"- `{first}` is the `[default]` profile; the others are selected with `--profile <name>` or `AWS_PROFILE`.",
        "- Effective permissions = the role's own policy in that account, intersected with the session policies "
        "above, minus explicit denies (role assumption, standalone credential/identity minting, audit tampering, "
        "and - at higher escalation-guard levels - iam:PassRole and IAM policy edits). An explicit deny cannot be "
        "granted back.",
        "- The AWS CLI (`aws`) and every AWS SDK pick the credentials up from `~/.aws/config` automatically; "
        "MCP servers must run inside this container to use them.",
        "",
        "## Rules",
        "",
        "- An `AccessDenied` means the action is outside this session's policy. Report it to the user with the "
        "exact action and resource; do not work around it.",
        "- Do not look for other credentials (environment variables, files, the instance metadata service, other "
        "profiles or accounts) and do not retry a denied action through another tool, SDK, region or profile.",
        "- Do not try to assume roles, create IAM users, keys or roles, or change the delivery of credentials "
        "(`~/.aws` and `.devcontainer/` are read-only on purpose).",
        "",
        "## Requesting an additional permission",
        "",
        "If the user's task strictly requires an action the session policy denies, ask the user for it with "
        f"`{PERM_COMMAND}`. The user sees the full request on the host terminal and decides; they can also edit "
        "the statements before granting them. Nothing changes until they approve.",
        "",
        "1. Write the request as JSON (to a file, or pipe it on stdin):",
        "",
        "   ```json",
        '   {"profile": "' + first + '",',
        '    "reason": "Task: upload the build report. Needs s3:PutObject on the reports prefix.",',
        '    "statements": [{"Effect": "Allow", "Action": ["s3:PutObject"],',
        '                    "Resource": "arn:aws:s3:::example-bucket/reports/*"}],',
        '    "expected_calls": ["aws s3 cp ./report.json s3://example-bucket/reports/report.json"]}',
        "   ```",
        "",
        f"2. `{PERM_COMMAND} request request.json` prints the request id.",
        f"3. `{PERM_COMMAND} wait <id>` prints the answer as JSON; while the status is `pending`, run it again "
        "(each call waits up to 60 seconds). Tell the user in the chat that a request is waiting for them on "
        "the host terminal.",
        "4. `approved`: the AWS CLI uses the new permission immediately. SDK-based tools and MCP servers cache "
        "credentials and pick it up when they refresh them or after a restart. When the answer has "
        "`\"edited\": true`, the user changed the statements before granting them: the answer's `statements` "
        "are what the policy now contains (its `diff` shows what changed against your request); work with "
        "those, and if they are not enough for the task say so to the user instead of asking again. "
        "`denied` or `rejected` is final for this session: do not repeat the request, split it into smaller "
        "ones, or try another way.",
        "",
        "Rules for requests:",
        "",
        "- Ask only when strictly necessary for the user's task, never speculatively.",
        "- Ask for the smallest scope: explicit actions and explicit resource ARNs.",
        "- Avoid wildcards without conditions; use them only when the task cannot be done otherwise, say why "
        "in `reason`, and add a `Condition` where possible.",
        "- Never request IAM or STS actions unless the task explicitly requires them.",
        "- `reason` must refer to the user's task, and `expected_calls` must list the commands or API calls "
        "you intend to run with the permission.",
        "- The statements must be `Allow` statements with `Action` and `Resource` (optional `Condition`), "
        "up to 10 per request.",
        "",
        "## Session policy size limits",
        "",
        "- The inline session policy (your granted statements plus the tool's denies) is passed to AWS STS as the "
        "`Policy` parameter, whose plaintext still cannot exceed **2048 characters** - so keep requested statements "
        "tight (specific actions and resource ARNs, few statements).",
        "- Separately, STS now assembles the whole session token (managed policies + inline policy + session tags) "
        "under a single **4096-byte** limit, reported as `SessionTokenUtilization` (the older `PackedPolicySize` "
        "field mirrors it). A `PackedPolicyTooLarge` error means that combined budget, not just the 2048-character "
        "inline text, was exceeded. Prefer a managed policy ARN over a large inline block when you can.",
        "",
        "## Producing least-privilege policies efficiently",
        "",
        "- Ask for the exact actions the task needs; do not request broad wildcards to save effort. A tight request "
        "is more likely to be approved and costs fewer tokens to review.",
        "- If a policy is hard to derive from the code by hand, `iam-policy-autopilot` (AWS open source, Apache-2.0) "
        "can generate a baseline identity policy from the source: `uvx iam-policy-autopilot generate-policies <path>` "
        "runs offline (no AWS credentials, no changes to the account). Treat its output as a **starting point**: "
        "review it, remove anything the task does not need, pin resource ARNs, and only then put it in a "
        f"`{PERM_COMMAND}` request. It is not installed by default; install it in this container if you want it.",
    ]
    return "\n".join(lines) + "\n"
