"""
Privilege-escalation guard (Optional O2).

A session lasts at most one hour. These denies stop the agent from turning that
hour into lasting or wider access, or into blindness for the account's detection
controls. They exist in two places, chosen independently:

- the CloudFormation role template (`iam/cactus-agent-role.yaml`), where the
  full lists are attached to the role (10240-char limit) and cannot be lifted by
  any session policy - permanent for that deployed role;
- the inline session policy (`escalation_guard` in the config, or
  `--escalation-guard` per session), where the SAME levels are applied as the
  compact sets below: AssumeRole's inline policy is capped at 2048 characters
  and it must also carry the user's inline statements and every `cactus-perm`
  grant, so each level has a budget (LEVEL_BUDGETS) it never exceeds.

A deny beats an allow, so nothing here can be granted back during the session.
The levels are graded by whether an action is *ever* legitimately needed:

- **low**: minting standalone credentials/identities (IAM users, access keys,
  login profiles, service credentials, uploaded keys/certificates, MFA) and
  stopping or deleting the audit trail (CloudTrail, GuardDuty detector). It does
  **not** deny `iam:PassRole` or IAM policy edits: deploys legitimately use them.
- **medium**: also the identity-escalation paths a build session does not need:
  `iam:PassRole`, creating roles, rewriting trust/permission policies and
  boundaries, group membership, and reconfiguring CloudTrail. Blocks IaC that
  creates or passes roles.
- **high**: also running code as an *existing* role without `iam:PassRole`
  (Lambda code/config, Glue, SSM/ECS exec, CodeBuild, CloudFormation stack
  updates, EC2 user data) and the detection-evasion knobs (CloudTrail selectors,
  Config, Security Hub, GuardDuty filters/IP sets, EventBridge rules). This one
  clearly gets in a builder's way.

To stay within budget each level is ONE statement, and actions are collapsed
with IAM wildcards where every match is something the level means to deny
(`iam:*AccessKey` is Create/Update/DeleteAccessKey; `iam:Put*` is every
PutRolePolicy/PutUserPolicy/...PermissionsBoundary). A wildcard that also
catches a read (`iam:*LoginProfile` includes GetLoginProfile) is accepted when
the read is of no use to a build session. `sts:GetFederationToken` is not listed:
it cannot be called with role credentials at all.

Sources: hackingthe.cloud IAM privilege-escalation and avoiding-detection notes,
Rhino Security Labs' 21 methods, and Datadog's pathfinding.cloud. The lists favour
actions with a concrete escalation or undetection payoff over blanket service
denies, so the agent stays useful.
"""

import json
from typing import Any

# Sids live in one reserved namespace so a user inline policy cannot collide with
# them and the tool can recognise its own statements.
DENY_SID_PREFIX = "CactusDeny"

# What each level may add to the 2048-character inline policy (compact JSON of
# its statements), leaving the rest for the user's statements and the grants.
LEVEL_BUDGETS = {"low": 256, "medium": 512, "high": 1024}


def _deny(sid: str, actions: list[str]) -> dict[str, Any]:
    return {"Sid": f"{DENY_SID_PREFIX}{sid}", "Effect": "Deny", "Action": list(actions), "Resource": "*"}


# Always present, at every level and even when the guard is off: the agent must
# not leave its session policy behind by assuming another role (the wildcard
# covers AssumeRole, AssumeRoleWithSAML/WebIdentity and AssumeRoot).
ASSUME_ROLE_ACTIONS = ["sts:AssumeRole*"]
ASSUME_ROLE_DENY_SID = f"{DENY_SID_PREFIX}AssumeRole"
ASSUME_ROLE_DENY = _deny("AssumeRole", ASSUME_ROLE_ACTIONS)

# --- level low --------------------------------------------------------------
# Minting standalone identities or credentials that outlive the session's hour,
# and stopping or deleting the audit trail. Never legitimate for an ephemeral
# build session.
LOW_ACTIONS = ASSUME_ROLE_ACTIONS + [
    "iam:CreateUser",
    "iam:*AccessKey",            # Create/Update/DeleteAccessKey
    "iam:*LoginProfile",         # Create/Update/DeleteLoginProfile
    "iam:*Credential",           # Create/Update/Delete/ResetServiceSpecificCredential
    "iam:Upload*",               # UploadSSHPublicKey, UploadSigningCertificate, UploadServerCertificate
    "iam:*MFADevice",            # Deactivate/Delete/Enable/Create/ResyncMFADevice
    "cloudtrail:Stop*",          # StopLogging (and event data stores, imports)
    "cloudtrail:Delete*",        # DeleteTrail (and event data stores, channels)
    "guardduty:DeleteDetector",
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
    "iam:CreatePolicyVersion",
    "iam:SetDefaultPolicyVersion",
    "iam:AddUserToGroup",
    "iam:Delete*PermissionsBoundary",
    "iam:Detach*",               # DetachRole/User/GroupPolicy
    "iam:Delete*Policy",         # DeleteRole/User/GroupPolicy, DeletePolicy
    "cloudtrail:Update*",        # UpdateTrail (redirecting or narrowing the trail)
]

# --- level high -------------------------------------------------------------
# Running code as an existing role WITHOUT iam:PassRole, and the quieter
# detection-evasion knobs. These overlap with legitimate build work.
HIGH_ACTIONS = MEDIUM_ACTIONS + [
    "lambda:CreateFunction",
    "lambda:UpdateFunction*",    # UpdateFunctionCode/Configuration
    "glue:*DevEndpoint",
    "glue:CreateJob",
    "glue:UpdateJob",
    "ssm:SendCommand",
    "ssm:StartSession",
    "ecs:ExecuteCommand",
    "codebuild:StartBuild*",     # StartBuild, StartBuildBatch
    "codebuild:UpdateProject",
    "cloudformation:*Stack",     # Create/Update/DeleteStack
    "cloudformation:ExecuteChangeSet",
    "ec2:ModifyInstanceAttribute",  # user data
    "cloudtrail:Put*",           # PutEventSelectors, PutInsightSelectors
    "config:Stop*",              # StopConfigurationRecorder
    "config:Delete*",            # DeleteConfigurationRecorder, DeleteDeliveryChannel
    "securityhub:*Disable*",     # DisableSecurityHub, BatchDisableStandards
    "guardduty:UpdateDetector",
    "guardduty:*IPSet",
    "guardduty:CreateFilter",
    "events:RemoveTargets",
    "events:DeleteRule",
    "events:DisableRule",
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
