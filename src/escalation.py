"""
Privilege-escalation guard (Optional O2).

The agent's credentials are the user's own, scoped down (credentials.py) and
renewed every quarter of an hour. These denies stop the agent from turning
them into wider or lasting access. They focus on privilege escalation proper:
turning off the account's security features (CloudTrail, Config, GuardDuty,
Security Hub) is normally blocked organization-wide by SCPs, so only the two
cheapest, most fundamental audit actions are kept here.

Where they live: in the first layer of the scoped credentials, an `Allow *`
with these denies (and the exfiltration guard's, policies.guard_layers), apart
from the session policy's layer, so they cost the user's statements and the
`cactus-perm` grants nothing. A layer cannot be removed by whoever holds the
credentials, and a deny beats an allow, so nothing here can be granted back
during the session. The levels are graded by whether an action is *ever*
legitimately needed:

- **off**: only the always-on deny - the session cannot leave its scope
  behind with credentials of another kind: assuming a role (or a member
  account's root), or AWS Sign-In's tokens made from its credentials. They
  would carry none of its layers, or outlive its renewals and its revocation.
- **low**: identities or credentials that outlive the session (IAM users,
  access keys, login profiles, service credentials - Bedrock's and Claude
  Platform on AWS's API keys among them -, uploaded keys, new or rewired
  SAML/OIDC/workload identity providers), IAM Credential Broker's OAuth tokens
  and API keys for systems outside AWS, plus stopping or deleting a trail.
- **medium**: also `iam:PassRole` and its workload identity counterpart
  (`iam:PassWorkloadIdentityTemplate`, and creating or associating templates),
  creating roles, rewriting identity policies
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
when the read is of no use to a build session. `sts:GetFederationToken` and
`sts:GetSessionToken` are not listed: they cannot be called with a role
session's credentials, which is what scoped credentials are. Nor is
`sts:GetServiceBearerToken`: CodeArtifact needs it for `aws codeartifact
login`, and its token is that service's alone. A short-term API key minted
locally from the credentials (Bedrock's, Claude Platform's token generators)
is a signed request, not an API call: it ends with them and carries their
policy. Other new ways to tokens and delegations are rarer, or need the account
set up for them first, and room in the guard layers is finite (a cactus role's
worst case keeps 300 characters free): `sts:GetDelegatedAccessToken` (a partner's
trade-in token), IAM delegation requests, `sts:GetWebIdentityToken` (outbound
federation, off until enabled), Claude Platform on AWS's user profiles and the
account's sign-in settings are among the critical actions
(policy_validation.critical_actions) and flagged in a request, not denied.
Workload identities' credentials (sts:GetCertificate,
IssueWorkloadIdentityContext) go only to a workload its service has attested.

Sources: hackingthe.cloud IAM privilege-escalation notes, Rhino Security Labs'
21 methods, and Datadog's pathfinding.cloud.
"""

import json
from typing import Any

# The Sids say what a statement does, and nothing about the tool: CloudTrail
# records the session policy with every credential it issues. Each one is
# reserved by its exact name (`reserve`), so a user inline policy cannot
# collide with them while its own `DenySomething` stays allowed.
DENY_SID_PREFIX = "Deny"
ESCALATION_SID_PREFIX = f"{DENY_SID_PREFIX}Escalation"
RESERVED_SIDS: set[str] = set()


def reserve(sid: str) -> str:
    """A Sid of the tool's own statements, reserved from user policies (`reserved_sid`)."""
    RESERVED_SIDS.add(sid)
    return sid


# The session levels, weakest first.
ESCALATION_LEVELS_ORDER = ("off", "low", "medium", "high")


def _deny(sid: str, actions: list[str]) -> dict[str, Any]:
    return {"Sid": reserve(sid), "Effect": "Deny", "Action": list(actions), "Resource": "*"}


# Always present, at every level and even when the guard is off: the agent must
# not leave its scope behind with credentials of another kind, which would carry
# none of the session's layers or outlive its renewals and its revocation. The
# wildcard covers AssumeRole, AssumeRoleWithSAML/WebIdentity and AssumeRoot (a
# member account's root, for a principal of an organization's management or
# delegated account); signin:Create* is AWS Sign-In's OAuth and bearer tokens
# made from these credentials (CreateOAuth2Token, CreateBearerToken, 12 hours by
# default), its client registration and the console's account sign-up. None is
# ever needed by a build session; the room they take is the guard layer's, and
# only where the session policy allows them (policies.fit_denies).
ASSUME_ROLE_ACTIONS = ["sts:AssumeRo*", "signin:Create*"]
ASSUME_ROLE_DENY_SID = f"{DENY_SID_PREFIX}NewCredentials"
ASSUME_ROLE_DENY = _deny(ASSUME_ROLE_DENY_SID, ASSUME_ROLE_ACTIONS)


# --- level low --------------------------------------------------------------
# Identities or credentials that outlive the session's hour, and the two audit
# actions that matter most (the rest of the audit surface is left to SCPs).
LOW_ACTIONS = ASSUME_ROLE_ACTIONS + [
    "iam:CreateUser",
    "iam:*AccessKey",            # Create/Update/DeleteAccessKey
    "iam:*LoginProfile",         # Create/Update/DeleteLoginProfile
    "iam:*Credential",           # Create/Update/Delete/ResetServiceSpecificCredential
    "iam:Upload*",               # UploadSSHPublicKey, UploadSigningCertificate, UploadServerCertificate
    "iam:*Provider*",            # create/update/rewire SAML, OIDC and workload identity providers (their reads too)
    "credentialbroker:Get*",     # IAM Credential Broker: GetOAuthToken, GetApiKey (and its two config reads)
    "cloudtrail:StopLogging",
    "cloudtrail:DeleteTrail",
]

# --- level medium -----------------------------------------------------------
# The dual-use identity-escalation paths: passing an existing role to compute,
# and rewriting identity/permission policy. IaC needs these, so not in low.
MEDIUM_ACTIONS = LOW_ACTIONS + [
    "iam:PassRole",
    "iam:*WorkloadIdentityTemplate",  # PassWorkloadIdentityTemplate (PassRole's kin), Create/Associate: who gets one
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
    "low": [_deny(f"{ESCALATION_SID_PREFIX}Low", LOW_ACTIONS)],
    "medium": [_deny(f"{ESCALATION_SID_PREFIX}Medium", MEDIUM_ACTIONS)],
    "high": [_deny(f"{ESCALATION_SID_PREFIX}High", HIGH_ACTIONS)],
}


def deny_chars(statements: list[dict[str, Any]]) -> int:
    """What the statements cost in a policy layer (compact JSON, as sent to GetScopedCredentials)."""
    return len(json.dumps(statements, separators=(",", ":")))


def level_costs() -> dict[str, int]:
    """`off`/`low`/`medium`/`high` -> characters of the inline policy they take."""
    return {"off": deny_chars([ASSUME_ROLE_DENY]), **{level: deny_chars(s) for level, s in _LEVEL_STATEMENTS.items()}}


def inline_deny_statements(level: str, enabled: bool) -> list[dict[str, Any]]:
    """
    The deny statements of the session's guard layer.

    When the guard is off (`enabled` false), only the always-on role-assumption
    deny is added. When it is on, the level's single merged statement (which
    includes the role-assumption deny) is used; an unknown level means `low`.
    """
    if not enabled:
        return [ASSUME_ROLE_DENY]
    return list(_LEVEL_STATEMENTS.get(level, _LEVEL_STATEMENTS["low"]))


def reserved_sid(sid: Any) -> bool:
    """True for a Sid of the tool's own statements (reserved from user policies)."""
    return isinstance(sid, str) and sid in RESERVED_SIDS


# --- effective IAM privileges ------------------------------------------------
# What makes a session "broad" for the automatic medium guard: the actions that
# turn IAM write access into any other permission, read from the session policy
# (the user's own permissions are its ceiling). Granted by AdministratorAccess
# and IAMFullAccess, not by PowerUserAccess or `readonly`.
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


def statement_matches(statement: dict[str, Any], action: str) -> bool:
    """Whether a statement's Action (or NotAction, by leaving it out) covers `action`, wildcards included."""
    return _matches(statement, action)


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
        sid = str(statement.get("Sid", ""))
        level = sid.removeprefix(ESCALATION_SID_PREFIX).lower()
        if sid.startswith(ESCALATION_SID_PREFIX) and level in _LEVEL_STATEMENTS:
            return level
    return "off"
