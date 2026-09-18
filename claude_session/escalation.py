"""
Privilege-escalation guard (Optional O2).

A session lasts at most one hour. These denies stop the agent from turning that
hour into lasting or wider access, or into blindness for the account's detection
controls. The same statements back two things, so they never drift apart:

- the CloudFormation role template (`iam/claude-code-agent-role.yaml`), where they
  are attached to the role and cannot be lifted by any session policy;
- optionally the inline session policy (`escalation_guard.inline: true`), for a
  role deployed by other means - subject to AssumeRole's 2048-character limit.

A deny beats an allow, and a deny on the *role* can never be lifted by a session
policy or a `claude-perm` grant - it is permanent for that deployed role. So the
levels are graded by whether an action is *ever* legitimately needed: the default
denies only what an ephemeral build session would never do and that would be
catastrophic and non-recoverable, and it keeps dual-use actions (like passing a
role, which deploys need) out of the default so they stay available through the
session policy. Stricter levels are a deliberate, documented choice.

Three levels, chosen for this use case (an assistant that reads and builds in one
account for an hour), informed by public escalation catalogues:

- **low** (default): block only what a build session never needs and that mints
  lasting access or blinds the account - assuming other roles, minting standalone
  credentials/identities (IAM users, access keys, login profiles, MFA), and
  tampering with the account's own audit/detection trails (CloudTrail, Config,
  GuardDuty, Security Hub). It does **not** deny `iam:PassRole` or IAM policy
  edits, because deploys legitimately use them and a role-level deny could not be
  granted back; the default session policy (ReadOnlyAccess) does not grant them
  anyway.
- **medium**: also block the identity-escalation paths a build session does not
  need - `iam:PassRole` (passing an existing role to compute is the classic
  escalation), rewriting identity/permission policies (create role, attach/put
  policy, policy versions, trust policy, permission boundaries), and group
  membership. Choose this when a session (or a role) runs broader than read-only
  and you want the escalation surface closed; it will block IaC that creates or
  passes roles.
- **high**: also block the escalation paths that run code as an *existing* role
  without `iam:PassRole` (updating Lambda code/config, SSM/ECS exec, CodeBuild,
  Glue dev endpoints, CloudFormation updates of existing stacks, EC2 user-data)
  and the detection-evasion knobs (GuardDuty suppression/IP sets, EventBridge
  rule removal). This one clearly gets in a builder's way and is role-level only
  (it does not fit the 2048-character inline limit).

Sources: hackingthe.cloud IAM privilege-escalation and avoiding-detection notes,
Rhino Security Labs' 21 methods, and Datadog's pathfinding.cloud. The lists favour
actions with a concrete escalation or undetection payoff over blanket service
denies, so the agent stays useful.
"""

from typing import Any

# Sids live in one reserved namespace so a user inline policy cannot collide with
# them and the tool can recognise its own statements.
DENY_SID_PREFIX = "ClaudeSessionDeny"

# --- level low --------------------------------------------------------------

# Always present, at every level and even when the guard is otherwise off: the
# agent must not leave its session policy behind by assuming another role.
ASSUME_ROLE_DENY_SID = f"{DENY_SID_PREFIX}AssumeRole"
ASSUME_ROLE_DENY = {
    "Sid": ASSUME_ROLE_DENY_SID,
    "Effect": "Deny",
    "Action": [
        "sts:AssumeRole",
        "sts:AssumeRoleWithSAML",
        "sts:AssumeRoleWithWebIdentity",
        "sts:GetFederationToken",
    ],
    "Resource": "*",
}

# Minting standalone identities or credentials that outlive the session's hour.
# Never legitimate for an ephemeral build session, and not something you would
# ever want to grant back, so it is safe as a permanent role deny at the default.
IDENTITY_MINTING_DENY = {
    "Sid": f"{DENY_SID_PREFIX}IdentityMinting",
    "Effect": "Deny",
    "Action": [
        "iam:CreateUser",
        "iam:CreateAccessKey",
        "iam:UpdateAccessKey",
        "iam:CreateLoginProfile",
        "iam:UpdateLoginProfile",
        "iam:CreateServiceSpecificCredential",
        "iam:UploadSSHPublicKey",
        "iam:UploadSigningCertificate",
        "iam:DeactivateMFADevice",
    ],
    "Resource": "*",
}

# Tampering with the account's own audit and detection trails. Never legitimate,
# so also safe as a permanent default deny.
AUDIT_TAMPERING_DENY = {
    "Sid": f"{DENY_SID_PREFIX}AuditTampering",
    "Effect": "Deny",
    "Action": [
        "cloudtrail:StopLogging",
        "cloudtrail:DeleteTrail",
        "cloudtrail:UpdateTrail",
        "cloudtrail:PutEventSelectors",
        "config:DeleteConfigurationRecorder",
        "config:StopConfigurationRecorder",
        "config:DeleteDeliveryChannel",
        "guardduty:DeleteDetector",
        "guardduty:UpdateDetector",
        "securityhub:DisableSecurityHub",
        "securityhub:BatchDisableStandards",
    ],
    "Resource": "*",
}

# --- level medium -----------------------------------------------------------

# Passing an existing role to a compute service is the classic way to run code as
# that role. Deploys (CDK/SAM/CloudFormation/Lambda/ECS) legitimately need it, and
# a role-level deny could not be granted back, so it is out of `low` on purpose.
PASS_ROLE_DENY = {
    "Sid": f"{DENY_SID_PREFIX}PassRole",
    "Effect": "Deny",
    "Action": ["iam:PassRole"],
    "Resource": "*",
}

# Rewriting identity/permission policy to grant more access. Dual-use (IaC creates
# roles and attaches policies), so it moves to medium rather than the default.
POLICY_REWRITE_DENY = {
    "Sid": f"{DENY_SID_PREFIX}PolicyRewrite",
    "Effect": "Deny",
    "Action": [
        "iam:CreateRole",
        "iam:UpdateAssumeRolePolicy",
        "iam:AttachRolePolicy",
        "iam:AttachUserPolicy",
        "iam:AttachGroupPolicy",
        "iam:PutRolePolicy",
        "iam:PutUserPolicy",
        "iam:PutGroupPolicy",
        "iam:CreatePolicyVersion",
        "iam:SetDefaultPolicyVersion",
        "iam:AddUserToGroup",
        "iam:PutUserPermissionsBoundary",
        "iam:PutRolePermissionsBoundary",
        "iam:DeleteRolePermissionsBoundary",
        "iam:DeleteUserPermissionsBoundary",
        "iam:DeleteRolePolicy",
        "iam:DeleteUserPolicy",
        "iam:DetachRolePolicy",
        "iam:DetachUserPolicy",
    ],
    "Resource": "*",
}

# --- level high -------------------------------------------------------------

# Running code as an existing role WITHOUT iam:PassRole, by changing something a
# role already backs. These overlap with legitimate build work, so `high` only.
CODE_AS_EXISTING_ROLE_DENY = {
    "Sid": f"{DENY_SID_PREFIX}CodeAsExistingRole",
    "Effect": "Deny",
    "Action": [
        "lambda:UpdateFunctionCode",
        "lambda:UpdateFunctionConfiguration",
        "lambda:CreateFunction",
        "lambda:AddLayerVersionPermission",
        "glue:UpdateDevEndpoint",
        "glue:CreateDevEndpoint",
        "glue:UpdateJob",
        "glue:CreateJob",
        "ssm:SendCommand",
        "ssm:StartSession",
        "ecs:ExecuteCommand",
        "codebuild:StartBuild",
        "codebuild:StartBuildBatch",
        "codebuild:UpdateProject",
        "cloudformation:UpdateStack",
        "cloudformation:CreateStack",
        "ec2:ModifyInstanceAttribute",
        "datapipeline:CreatePipeline",
        "datapipeline:PutPipelineDefinition",
        "sagemaker:CreatePresignedNotebookInstanceUrl",
    ],
    "Resource": "*",
}

# Detection-evasion knobs that degrade GuardDuty/EventBridge without deleting the
# detector (quieter than the audit-tampering deny, so it needs its own statement).
UNDETECTION_DENY = {
    "Sid": f"{DENY_SID_PREFIX}Undetection",
    "Effect": "Deny",
    "Action": [
        "guardduty:CreateIPSet",
        "guardduty:UpdateIPSet",
        "guardduty:CreateFilter",
        "guardduty:DeletePublishingDestination",
        "guardduty:UpdatePublishingDestination",
        "guardduty:StopMonitoringMembers",
        "events:RemoveTargets",
        "events:DeleteRule",
        "events:DisableRule",
    ],
    "Resource": "*",
}


_LEVEL_STATEMENTS: dict[str, list[dict[str, Any]]] = {
    # low: never-legit, non-recoverable escalation/persistence + audit tampering.
    "low": [ASSUME_ROLE_DENY, IDENTITY_MINTING_DENY, AUDIT_TAMPERING_DENY],
    # medium: + the dual-use identity escalation paths (PassRole, policy rewrites).
    "medium": [
        ASSUME_ROLE_DENY, IDENTITY_MINTING_DENY, AUDIT_TAMPERING_DENY,
        PASS_ROLE_DENY, POLICY_REWRITE_DENY,
    ],
    # high: + running code as an existing role without PassRole + undetection knobs.
    "high": [
        ASSUME_ROLE_DENY, IDENTITY_MINTING_DENY, AUDIT_TAMPERING_DENY,
        PASS_ROLE_DENY, POLICY_REWRITE_DENY,
        CODE_AS_EXISTING_ROLE_DENY, UNDETECTION_DENY,
    ],
}


def inline_deny_statements(level: str, enabled: bool) -> list[dict[str, Any]]:
    """
    The deny statements to append to a session's inline policy.

    When the guard is not applied inline (`enabled` false), only the always-on
    role-assumption deny is added (the historical I4 behaviour); the richer
    levels then live on the role via the CloudFormation template. When it is
    applied inline, the full set for `level` is used.
    """
    if not enabled:
        return [ASSUME_ROLE_DENY]
    return list(_LEVEL_STATEMENTS.get(level, _LEVEL_STATEMENTS["low"]))


def reserved_sid(sid: Any) -> bool:
    """True for a Sid in the tool's own deny namespace (reserved from user policies)."""
    return isinstance(sid, str) and sid.startswith(DENY_SID_PREFIX)
