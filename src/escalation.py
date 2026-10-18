"""
Privilege-escalation guard (Optional O2).

A session lasts at most one hour. These denies stop the agent from turning that
hour into wider or lasting access. They focus on privilege escalation proper:
turning off the account's security features (CloudTrail, Config, GuardDuty,
Security Hub) is normally blocked organization-wide by SCPs, so only the two
cheapest, most fundamental audit actions are kept here.

Where they live:

- the CloudFormation role template (`templates/cactus-agent-role.yaml`) carries
  the denies no session should ever lift: assuming any role (and AssumeRoot),
  and changing the role itself or the managed policies its denies live in;
- the inline session policy carries the levels below (`escalation_guard` in the
  config, `--escalation-guard` per session). AssumeRole's inline policy is
  capped at 2048 characters and must also carry the user's inline statements
  and every `cactus-perm` grant, so each level has a budget (LEVEL_BUDGETS).

A deny beats an allow, so nothing here can be granted back during the session.
The levels are graded by whether an action is *ever* legitimately needed:

- **off**: only `sts:AssumeRole*` - the session cannot leave its policy behind.
- **low**: identities or credentials that outlive the session (IAM users,
  access keys, login profiles, service credentials, uploaded keys, new or
  rewired SAML/OIDC providers), plus stopping or deleting a trail.
- **medium**: also `iam:PassRole`, creating roles, rewriting identity policies
  (attach/put/detach/delete, policy versions, trust policies, boundaries, group
  membership) and Identity Center assignments. Blocks
  IaC that creates or passes roles. Applied automatically when a session's
  effective permissions include IAM escalation actions (see
  `broad_iam_actions`).
- **high**: also running code as an *existing* role without `iam:PassRole`
  (Lambda code/config, Glue, SSM/ECS exec, EC2 Instance Connect, CodeBuild,
  CloudFormation stacks and stack sets, EC2 user data and launch templates,
  SageMaker presigned URLs). This one clearly gets in a builder's way.

Each level is ONE statement, collapsed with IAM wildcards where every match is
meant to be denied (`iam:*AccessKey` is Create/Update/DeleteAccessKey,
`iam:Put*` is every Put*Policy and Put*PermissionsBoundary). A wildcard that
also catches a read (`iam:*LoginProfile` includes GetLoginProfile) is accepted
when the read is of no use to a build session. `sts:GetFederationToken` is not
listed: it cannot be called with role credentials at all.

Sources: hackingthe.cloud IAM privilege-escalation notes, Rhino Security Labs'
21 methods, and Datadog's pathfinding.cloud.
"""

import json
from typing import Any

# Sids live in one reserved namespace so a user inline policy cannot collide with
# them and the tool can recognise its own statements.
DENY_SID_PREFIX = "CactusDeny"

# What each level may add to the 2048-character inline policy (compact JSON of
# its statements), leaving the rest for the user's statements and the grants.
LEVEL_BUDGETS = {"low": 256, "medium": 576, "high": 1024}


# The session levels, weakest first.
ESCALATION_LEVELS_ORDER = ("off", "low", "medium", "high")


def _deny(sid: str, actions: list[str]) -> dict[str, Any]:
    return {"Sid": f"{DENY_SID_PREFIX}{sid}", "Effect": "Deny", "Action": list(actions), "Resource": "*"}


# Always present, at every level and even when the guard is off: the agent must
# not leave its session policy behind by assuming another role (the wildcard
# covers AssumeRole, AssumeRoleWithSAML/WebIdentity). It does not match
# sts:AssumeRoot, a member account's root: only the role template denies that
# (it needs a principal of an organization's management or delegated account
# with centralized root access, too rare for the inline policy's budget).
ASSUME_ROLE_ACTIONS = ["sts:AssumeRole*"]
ASSUME_ROLE_DENY_SID = f"{DENY_SID_PREFIX}AssumeRole"
ASSUME_ROLE_DENY = _deny("AssumeRole", ASSUME_ROLE_ACTIONS)

# The role a session runs on, kept as it is: rewriting its policies would drop
# the role's own denies (sts:AssumeRole* among them) or the revocation entries
# (CactusRevokedSessions, revoke.py). `iam:*RolePolicy` is Put/Delete/Attach/
# Detach/GetRolePolicy, the boundary pattern Put/Delete. `iam:*PolicyVersion`
# (Create/Delete/SetDefault/GetPolicyVersion) on the role template's managed
# policies, its denies and its ceiling: a new default version rewrites them.
# Added to a session whose role allows IAM changes (session.py), on that role
# and its policies only; the role template carries the same deny
# (templates/cactus-agent-role.yaml).
ROLE_PROTECTION_ACTIONS = ["iam:*RolePolicy", "iam:*RolePermissionsBoundary", "iam:UpdateAssumeRolePolicy",
                           "iam:DeleteRole", "iam:*PolicyVersion"]
ROLE_PROTECTION_SID = f"{DENY_SID_PREFIX}RoleChange"
# The concrete actions those patterns stand for, as the policy simulator asks them: on the role, and on
# its deny policy (role_policies_arn).
ROLE_CHANGE_CHECKED = ["iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:AttachRolePolicy",
                       "iam:DetachRolePolicy", "iam:PutRolePermissionsBoundary",
                       "iam:DeleteRolePermissionsBoundary", "iam:UpdateAssumeRolePolicy", "iam:DeleteRole"]
ROLE_POLICY_CHANGE_CHECKED = ["iam:CreatePolicyVersion", "iam:SetDefaultPolicyVersion", "iam:DeletePolicyVersion"]
ROLE_PROTECTION_CHECKED = ROLE_CHANGE_CHECKED + ROLE_POLICY_CHANGE_CHECKED


def role_policies_arn(role_arn: str, suffix: str = "*") -> str:
    """
    The role template's managed policies of a role: `<role name>-DenyPrivilegeEscalation` and
    `<role name>-Ceiling` (templates/cactus-agent-role.yaml), with the suffix `*` both of them.
    """
    head, _, path = role_arn.partition(":role/")
    return f"{head}:policy/{path.rsplit('/', 1)[-1]}-{suffix}"


def role_protection_deny(role_arn: str) -> dict[str, Any]:
    """The deny on changing the session's own role (ROLE_PROTECTION_ACTIONS), for that role and its policies only."""
    return {"Sid": ROLE_PROTECTION_SID, "Effect": "Deny", "Action": list(ROLE_PROTECTION_ACTIONS),
            "Resource": [role_arn, role_policies_arn(role_arn)]}


# --- level low --------------------------------------------------------------
# Identities or credentials that outlive the session's hour, and the two audit
# actions that matter most (the rest of the audit surface is left to SCPs).
LOW_ACTIONS = ASSUME_ROLE_ACTIONS + [
    "iam:CreateUser",
    "iam:*AccessKey",            # Create/Update/DeleteAccessKey
    "iam:*LoginProfile",         # Create/Update/DeleteLoginProfile
    "iam:*Credential",           # Create/Update/Delete/ResetServiceSpecificCredential
    "iam:Upload*",               # UploadSSHPublicKey, UploadSigningCertificate, UploadServerCertificate
    "iam:*Provider*",            # create/update/rewire SAML and OIDC providers (their reads too)
    "cloudtrail:StopLogging",
    "cloudtrail:DeleteTrail",
]

# --- level medium -----------------------------------------------------------
# The dual-use identity-escalation paths: passing an existing role to compute,
# and rewriting identity/permission policy. IaC needs these, so not in low.
MEDIUM_ACTIONS = LOW_ACTIONS + [
    "iam:PassRole",
    "iam:CreateRole",
    "iam:UpdateAssumeRolePolicy",
    "iam:Attach*",               # AttachRole/User/GroupPolicy
    "iam:Put*",                  # PutRole/User/GroupPolicy, Put*PermissionsBoundary
    "iam:Detach*",               # DetachRole/User/GroupPolicy: dropping a deny is an escalation too
    "iam:Delete*Policy",         # DeleteRole/User/GroupPolicy, DeletePolicy
    "iam:Delete*Boundary",       # DeleteRole/UserPermissionsBoundary
    "iam:CreatePolicyVersion",
    "iam:SetDefaultPolicyVersion",
    "iam:AddUserToGroup",
    "sso:CreateAccountAssignment",
    "sso:*ToPermissionSet",      # Attach*/Put*ToPermissionSet
    "identitystore:CreateGroupMembership",
]

# --- level high -------------------------------------------------------------
# Running code as an existing role WITHOUT iam:PassRole. These overlap with
# legitimate build work.
HIGH_ACTIONS = MEDIUM_ACTIONS + [
    "lambda:UpdateFunction*",    # UpdateFunctionCode/Configuration
    "glue:UpdateDevEndpoint",
    "glue:UpdateJob",
    "ssm:SendCommand",
    "ssm:StartSession",
    "ecs:ExecuteCommand",
    "ec2-instance-connect:Send*",  # SendSSHPublicKey, SendSerialConsoleSSHPublicKey
    "codebuild:StartBuild*",     # StartBuild, StartBuildBatch (buildspec override)
    "codebuild:UpdateProject",
    "cloudformation:*Stack",     # Create/Update/DeleteStack with the stack's service role
    "cloudformation:UpdateStackSet",
    "cloudformation:ExecuteChangeSet",
    "ec2:ModifyInstanceAttribute",  # user data
    "ec2:ModifyLaunchTemplate",  # default version with new user data
    "sagemaker:CreatePresigned*",  # notebook / Studio URLs run as the execution role
]

_LEVEL_STATEMENTS: dict[str, list[dict[str, Any]]] = {
    "low": [_deny("Low", LOW_ACTIONS)],
    "medium": [_deny("Medium", MEDIUM_ACTIONS)],
    "high": [_deny("High", HIGH_ACTIONS)],
}


def deny_chars(statements: list[dict[str, Any]]) -> int:
    """What the statements cost in the inline policy (compact JSON, as sent to AssumeRole)."""
    return len(json.dumps(statements, separators=(",", ":")))


def level_costs() -> dict[str, int]:
    """`off`/`low`/`medium`/`high` -> characters of the inline policy they take."""
    return {"off": deny_chars([ASSUME_ROLE_DENY]), **{level: deny_chars(s) for level, s in _LEVEL_STATEMENTS.items()}}


def inline_deny_statements(level: str, enabled: bool) -> list[dict[str, Any]]:
    """
    The deny statements to append to a session's inline policy.

    When the guard is off (`enabled` false), only the always-on role-assumption
    deny is added. When it is on, the level's single merged statement (which
    includes the role-assumption deny) is used; an unknown level means `low`.
    """
    if not enabled:
        return [ASSUME_ROLE_DENY]
    return list(_LEVEL_STATEMENTS.get(level, _LEVEL_STATEMENTS["low"]))


def reserved_sid(sid: Any) -> bool:
    """True for a Sid in the tool's own deny namespace (reserved from user policies)."""
    return isinstance(sid, str) and sid.startswith(DENY_SID_PREFIX)


# --- effective IAM privileges ------------------------------------------------
# What makes a session "broad" for the automatic medium guard: the actions that
# turn IAM write access into any other permission. Granted by AdministratorAccess
# and IAMFullAccess, not by PowerUserAccess or ReadOnlyAccess.
ESCALATION_ACTIONS = (
    "iam:PassRole", "iam:CreateRole", "iam:AttachRolePolicy", "iam:PutRolePolicy",
    "iam:CreatePolicyVersion", "iam:UpdateAssumeRolePolicy",
)


def broad_iam_actions(documents: list[dict[str, Any]], actions: tuple[str, ...] = ESCALATION_ACTIONS) -> list[str]:
    """
    The `actions` that the policy documents, taken together, would allow.

    A deliberately simple reading of IAM, erring towards "allowed": any Allow
    statement whose Action matches (or whose NotAction does not) counts,
    whatever its Resource and Condition; only a Deny on every resource with no
    condition takes an action back. Good enough to tell AdministratorAccess
    from PowerUserAccess, which is all it is used for.
    """
    allowed = []
    for action in actions:
        allow = deny = False
        for statement in _statements(documents):
            if _matches(statement, action):
                if statement.get("Effect") == "Allow":
                    allow = True
                elif statement.get("Effect") == "Deny" and _unconditional_everywhere(statement):
                    deny = True
        if allow and not deny:
            allowed.append(action)
    return allowed


def _statements(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found = []
    for document in documents:
        statements = document.get("Statement", []) if isinstance(document, dict) else []
        found += [statements] if isinstance(statements, dict) else [s for s in statements if isinstance(s, dict)]
    return found


def _as_list(value: Any) -> list[str]:
    return [value] if isinstance(value, str) else [v for v in value or [] if isinstance(v, str)]


def _matches(statement: dict[str, Any], action: str) -> bool:
    import fnmatch

    def hit(patterns: list[str]) -> bool:
        return any(fnmatch.fnmatchcase(action.lower(), p.lower()) for p in patterns)

    if "Action" in statement:
        return hit(_as_list(statement["Action"]))
    if "NotAction" in statement:
        return not hit(_as_list(statement["NotAction"]))
    return False


def _unconditional_everywhere(statement: dict[str, Any]) -> bool:
    return "*" in _as_list(statement.get("Resource")) and not statement.get("Condition")


def guard_level(deny_statements: list[dict[str, Any]]) -> str:
    """`off`, `low`, `medium` or `high`: the level a set of the tool's deny statements stands for."""
    for statement in deny_statements:
        sid = str(statement.get("Sid", "")).removeprefix(DENY_SID_PREFIX).lower()
        if sid in _LEVEL_STATEMENTS:
            return sid
    return "off"
