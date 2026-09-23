"""
`cactus setup FILE`: deploy the AWS side of cactus from one setup file.

The file (see examples/setup/) says which roles to create, with which ceiling
policy, for which IAM Identity Center permission set, and where:

- `target: organization`: from the management account (or a delegated
  CloudFormation administrator), one service-managed StackSet per role,
  deployed to the organizational units listed for it; accounts that join those
  OUs later get the role automatically;
- `target: account`: one stack per role in the profile's own account.

Optionally it also deploys the Athena table over the organizational trail into
the log archive account (iam/cactus-athena-audit.yaml), and writes the matching
client settings: an organization file under ~/.cactus/orgs with the role
mapping, the session policies and the logging account, so a new user only has
to select it in Settings.

Nothing here is clever on purpose: every role is iam/cactus-agent-role.yaml
with its parameters filled in, deployed with plain CloudFormation calls that
are idempotent, so running setup again after editing the file is the way to
change anything. OUs removed from the file are reported, not undeployed.
"""

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

from .config import (
    BUCKET_PATTERN,
    DEFAULT_ATHENA_DATABASE,
    DEFAULT_ATHENA_TABLE,
    DEFAULT_ATHENA_WORKGROUP,
    ORG_ID_PATTERN,
    ORG_NAME_PATTERN,
    POLICY_REF_PATTERN,
    PROFILE_GLOB_PATTERN,
    PROFILE_PATTERN,
    REGION_PATTERN,
    ROLE_NAME_PATTERN,
    atomic_write_text,
)

IAM_DIR = Path(__file__).resolve().parents[1] / "iam"
ROLE_TEMPLATE = IAM_DIR / "cactus-agent-role.yaml"
ATHENA_TEMPLATE = IAM_DIR / "cactus-athena-audit.yaml"

TARGETS = ("organization", "account")
CALL_AS = ("SELF", "DELEGATED_ADMIN")
AWS_MANAGED_PREFIX = "arn:aws:iam::aws:policy/"
# Identity Center permission set names: 1-32 of [\w+=,.@-].
PERMISSION_SET_PATTERN = re.compile(r"^[A-Za-z0-9+=,.@_-]{1,32}$")
# An OU id, or the organization root (the whole organization).
OU_PATTERN = re.compile(r"^(ou-[0-9a-z]{4,32}-[a-z0-9]{8,32}|r-[0-9a-z]{4,32})$")
STACK_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,127}$")
KMS_KEY_PATTERN = re.compile(r"^arn:aws[a-z-]*:kms:[a-z0-9-]+:\d{12}:key/[A-Za-z0-9-]+$")
ATHENA_IDENT_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,127}$")
WORKGROUP_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,127}$")
PREFIX_PATTERN = re.compile(r"^[A-Za-z0-9!_.*'()/-]{0,512}$")

SETUP_KEYS = {"target", "profile", "region", "call_as", "stack_prefix", "roles", "athena", "client"}
ROLE_KEYS = {"name", "policy", "permission_set", "require_source_identity",
             "bind_source_identity", "ous", "accounts", "profiles", "session_policy", "stack_name"}
ACCOUNT_ID_PATTERN = re.compile(r"^\d{12}$")
ATHENA_KEYS = {"profile", "region", "stack_name", "cloudtrail_bucket", "organization_id", "cloudtrail_prefix",
               "kms_key_arn", "database", "table", "workgroup"}
CLIENT_KEYS = {"org"}

POLL_SECONDS = 10
TIMEOUT_SECONDS = 30 * 60
STACK_DONE = ("CREATE_COMPLETE", "UPDATE_COMPLETE")
STACK_FAILED = ("CREATE_FAILED", "ROLLBACK_COMPLETE", "ROLLBACK_FAILED", "UPDATE_ROLLBACK_COMPLETE",
                "UPDATE_ROLLBACK_FAILED", "DELETE_COMPLETE", "DELETE_FAILED")
OPERATION_RUNNING = ("RUNNING", "QUEUED", "STOPPING")


class SetupError(Exception):
    """The setup file is invalid, or a deployment failed."""


@dataclass
class RoleSpec:
    name: str
    policy_arn: str
    permission_set: str
    stack_name: str
    require_source_identity: bool = False
    bind_source_identity: bool = True
    ous: list[str] = field(default_factory=list)
    # Only these accounts of the OUs (a foundation account such as Network in
    # an Infrastructure OU); empty = every account of the OUs.
    accounts: list[str] = field(default_factory=list)
    # Client side: the host profiles that reach the accounts with this role,
    # and the session policy they get by default (both optional).
    profiles: list[str] = field(default_factory=list)
    session_policy: Optional[str] = None

    def parameters(self) -> dict[str, str]:
        """The parameters of iam/cactus-agent-role.yaml."""
        return {
            "RoleName": self.name,
            "PermissionSetName": self.permission_set,
            "RolePolicyArn": self.policy_arn,
            "RequireSourceIdentity": str(self.require_source_identity).lower(),
            "BindSourceIdentityToCaller": str(self.bind_source_identity).lower(),
        }


@dataclass
class AthenaSpec:
    profile: str
    cloudtrail_bucket: str
    organization_id: str
    region: Optional[str] = None
    stack_name: str = "cactus-athena-audit"
    cloudtrail_prefix: str = ""
    kms_key_arn: str = ""
    database: str = DEFAULT_ATHENA_DATABASE
    table: str = DEFAULT_ATHENA_TABLE
    workgroup: str = DEFAULT_ATHENA_WORKGROUP

    def parameters(self) -> dict[str, str]:
        """The parameters of iam/cactus-athena-audit.yaml."""
        return {
            "CloudTrailBucket": self.cloudtrail_bucket,
            "CloudTrailPrefix": self.cloudtrail_prefix,
            "OrganizationId": self.organization_id,
            "DatabaseName": self.database,
            "TableName": self.table,
            "WorkgroupName": self.workgroup,
            "KmsKeyArn": self.kms_key_arn,
        }


@dataclass
class SetupPlan:
    target: str
    profile: str
    region: str
    roles: list[RoleSpec]
    call_as: str = "SELF"
    athena: Optional[AthenaSpec] = None
    client_org: Optional[str] = None


# --- the setup file ---------------------------------------------------------


def load_setup(path: Path, profile: Optional[str] = None) -> SetupPlan:
    """
    Read and validate a setup file. `profile` (the --profile flag) wins over
    the file's `profile`.

    Raises:
        SetupError: unreadable file, or any invalid or missing value.
    """
    try:
        data = yaml.safe_load(Path(path).expanduser().read_text(encoding="utf-8")) or {}
    except OSError as e:
        raise SetupError(f"cannot read the setup file {path}: {e}") from e
    except yaml.YAMLError as e:
        raise SetupError(f"the setup file {path} is not valid YAML: {e}") from e
    return parse_setup(data, profile)


def parse_setup(data: Any, profile: Optional[str] = None) -> SetupPlan:
    if not isinstance(data, dict):
        raise SetupError("the setup file must be a YAML mapping")
    _no_unknown(data, SETUP_KEYS, "setup file")

    target = data.get("target")
    if target not in TARGETS:
        raise SetupError(f"target must be one of {', '.join(TARGETS)}")
    profile = profile or data.get("profile")
    if not isinstance(profile, str) or not PROFILE_PATTERN.match(profile):
        raise SetupError("the deploying profile is missing or invalid: set `profile:` in the file or pass --profile")
    region = data.get("region")
    if not isinstance(region, str) or not REGION_PATTERN.match(region):
        raise SetupError("region must be an AWS region (where the stacks, or the StackSets' instances, are created)")
    call_as = data.get("call_as", "SELF")
    if call_as not in CALL_AS:
        raise SetupError(f"call_as must be one of {', '.join(CALL_AS)}")
    if call_as != "SELF" and target != "organization":
        raise SetupError("call_as applies to target: organization only")
    prefix = data.get("stack_prefix", "cactus")
    if not isinstance(prefix, str) or not STACK_NAME_PATTERN.match(prefix):
        raise SetupError("stack_prefix must start with a letter and contain only letters, digits and '-'")

    roles_data = data.get("roles")
    if not isinstance(roles_data, list) or not roles_data:
        raise SetupError("roles must be a non-empty list")
    names = [r.get("name") for r in roles_data if isinstance(r, dict)]
    roles = [_parse_role(r, i, target, prefix, names) for i, r in enumerate(roles_data)]

    stacks = [r.stack_name for r in roles]
    duplicated = sorted({s for s in stacks if stacks.count(s) > 1})
    if duplicated:
        raise SetupError(f"two roles would use the stack name {duplicated[0]}; give one of them `stack_name:`")
    if target == "account":
        role_names = [r.name for r in roles]
        twice = sorted({n for n in role_names if role_names.count(n) > 1})
        if twice:
            raise SetupError(f"role {twice[0]} is listed twice for one account")
    else:
        seen: dict[tuple[str, str], str] = {}
        for role in roles:
            for ou in role.ous:
                if (role.name, ou) in seen:
                    raise SetupError(f"role {role.name} is deployed twice to {ou} (by {seen[(role.name, ou)]} and "
                                     f"{role.stack_name}): an account can have only one role of that name")
                seen[(role.name, ou)] = role.stack_name

    athena = _parse_athena(data["athena"]) if data.get("athena") is not None else None

    client = data.get("client") or {}
    if not isinstance(client, dict):
        raise SetupError("client must be a mapping")
    _no_unknown(client, CLIENT_KEYS, "client")
    client_org = client.get("org")
    if client_org is not None and (not isinstance(client_org, str) or not ORG_NAME_PATTERN.match(client_org)):
        raise SetupError("client.org must be an organization name (letters, digits, '.', '_' or '-')")

    return SetupPlan(target=target, profile=profile, region=region, roles=roles, call_as=call_as,
                     athena=athena, client_org=client_org)


def policy_arn(ref: Any, where: str) -> str:
    """An AWS managed policy name (path included, e.g. job-function/ViewOnlyAccess) or a full ARN."""
    if not isinstance(ref, str) or not POLICY_REF_PATTERN.match(ref):
        raise SetupError(f"{where} must be an AWS managed policy name (e.g. PowerUserAccess, "
                         f"job-function/ViewOnlyAccess) or a policy ARN")
    return ref if ref.startswith("arn:") else AWS_MANAGED_PREFIX + ref


def _parse_role(data: Any, index: int, target: str, prefix: str, names: list[Any]) -> RoleSpec:
    where = f"roles[{index}]"
    if not isinstance(data, dict):
        raise SetupError(f"{where} must be a mapping")
    _no_unknown(data, ROLE_KEYS, where)

    name = data.get("name")
    if not isinstance(name, str) or not ROLE_NAME_PATTERN.match(name):
        raise SetupError(f"{where}.name must be an IAM role name")
    where = f"role {name}"
    arn = policy_arn(data.get("policy"), f"{where}: policy")
    permission_set = data.get("permission_set")
    if not isinstance(permission_set, str) or not PERMISSION_SET_PATTERN.match(permission_set):
        raise SetupError(f"{where}: permission_set must be the name of an IAM Identity Center permission set")
    flags = {}
    for key, default in (("require_source_identity", False), ("bind_source_identity", True)):
        value = data.get(key, default)
        if not isinstance(value, bool):
            raise SetupError(f"{where}: {key} must be true or false")
        flags[key] = value

    ous = data.get("ous") or []
    if isinstance(ous, str):
        ous = [ous]
    if target == "organization":
        if not isinstance(ous, list) or not ous or not all(isinstance(o, str) and OU_PATTERN.match(o) for o in ous):
            raise SetupError(f"{where}: ous must list organizational unit ids (ou-...) or the root id (r-...)")
    elif ous:
        raise SetupError(f"{where}: ous applies to target: organization only")
    accounts = data.get("accounts") or []
    if isinstance(accounts, (str, int)):
        accounts = [accounts]
    accounts = [str(a) for a in accounts] if isinstance(accounts, list) else accounts
    if not isinstance(accounts, list) or not all(ACCOUNT_ID_PATTERN.match(a) for a in accounts):
        raise SetupError(f"{where}: accounts must be 12-digit account ids (quote them in YAML)")
    if accounts and target != "organization":
        raise SetupError(f"{where}: accounts applies to target: organization only")

    profiles = data.get("profiles") or []
    if isinstance(profiles, str):
        profiles = [profiles]
    if not isinstance(profiles, list) or not all(isinstance(p, str) and PROFILE_GLOB_PATTERN.match(p) for p in profiles):
        raise SetupError(f"{where}: profiles must be host profile names or globs")
    session_policy = data.get("session_policy")
    if session_policy is not None:
        if not isinstance(session_policy, str) or not POLICY_REF_PATTERN.match(session_policy):
            raise SetupError(f"{where}: session_policy must be a managed policy name or ARN")
        if not profiles:
            raise SetupError(f"{where}: session_policy needs profiles (the profiles it applies to)")

    stack_name = data.get("stack_name") or f"{prefix}-{name}"
    if not isinstance(stack_name, str) or not STACK_NAME_PATTERN.match(stack_name):
        raise SetupError(f"{where}: stack_name must start with a letter and contain only letters, digits and '-'")
    if "stack_name" not in data and names.count(name) > 1:
        raise SetupError(f"role {name} is listed more than once: give each entry its own `stack_name:`")

    return RoleSpec(name=name, policy_arn=arn, permission_set=permission_set, stack_name=stack_name,
                    ous=list(dict.fromkeys(ous)), accounts=list(dict.fromkeys(accounts)),
                    profiles=list(dict.fromkeys(profiles)),
                    session_policy=session_policy, **flags)


def _parse_athena(data: Any) -> AthenaSpec:
    if not isinstance(data, dict):
        raise SetupError("athena must be a mapping")
    _no_unknown(data, ATHENA_KEYS, "athena")
    checks = {
        "profile": (PROFILE_PATTERN, "a host profile name (the log archive account)"),
        "cloudtrail_bucket": (BUCKET_PATTERN, "the bucket the organization trail delivers to"),
        "organization_id": (ORG_ID_PATTERN, "an AWS organization id (o-...)"),
    }
    values: dict[str, Any] = {}
    for key, (pattern, what) in checks.items():
        value = data.get(key)
        if not isinstance(value, str) or not pattern.match(value):
            raise SetupError(f"athena.{key} must be {what}")
        values[key] = value
    optional = {
        "region": (REGION_PATTERN, "an AWS region"),
        "stack_name": (STACK_NAME_PATTERN, "a CloudFormation stack name"),
        "cloudtrail_prefix": (PREFIX_PATTERN, "an S3 key prefix"),
        "kms_key_arn": (KMS_KEY_PATTERN, "a KMS key ARN"),
        "database": (ATHENA_IDENT_PATTERN, "a Glue database name (letters, digits, '_')"),
        "table": (ATHENA_IDENT_PATTERN, "a Glue table name (letters, digits, '_')"),
        "workgroup": (WORKGROUP_PATTERN, "an Athena workgroup name"),
    }
    for key, (pattern, what) in optional.items():
        value = data.get(key)
        if value in (None, ""):
            continue
        if not isinstance(value, str) or not pattern.match(value):
            raise SetupError(f"athena.{key} must be {what}")
        values[key] = value.strip("/") if key == "cloudtrail_prefix" else value
    return AthenaSpec(**values)


def _no_unknown(data: dict[str, Any], known: set[str], where: str) -> None:
    unknown = sorted(set(data) - known)
    if unknown:
        raise SetupError(f"{where}: unknown keys {', '.join(unknown)}")


# --- what it amounts to -----------------------------------------------------


def describe_plan(plan: SetupPlan) -> list[str]:
    """The confirmation table: what will be deployed where."""
    how = ("StackSets (service-managed) from the management account" if plan.call_as == "SELF"
           else "StackSets (service-managed) as a delegated administrator") if plan.target == "organization" \
        else "one stack per role in this account"
    lines = [f"Profile {plan.profile}, region {plan.region}: {how}", ""]
    for role in plan.roles:
        where = ", ".join(role.ous) if plan.target == "organization" else "this account"
        if role.accounts:
            where += f" (only accounts {', '.join(role.accounts)})"
        lines.append(f"  {role.stack_name}: role {role.name}")
        lines.append(f"      ceiling {_short(role.policy_arn)}, assumable from permission set {role.permission_set}, "
                     f"denies sts:AssumeRole*")
        lines.append(f"      deployed to {where}")
    if plan.athena:
        a = plan.athena
        lines += ["", f"  {a.stack_name}: Athena table {a.database}.{a.table} (workgroup {a.workgroup}) over "
                      f"s3://{a.cloudtrail_bucket}/{a.cloudtrail_prefix + '/' if a.cloudtrail_prefix else ''}"
                      f"AWSLogs/{a.organization_id}/, on profile {a.profile} ({a.region or plan.region})"]
    return lines


def client_settings(plan: SetupPlan) -> dict[str, Any]:
    """
    The client settings matching the deployment, for an organization file:
    which role each profile assumes, the session policies, the logging account.
    """
    data: dict[str, Any] = {}
    role_names = list(dict.fromkeys(r.name for r in plan.roles))
    mapping = {glob: role.name for role in plan.roles for glob in role.profiles}
    if len(role_names) == 1:
        data["role_name"] = role_names[0]
    elif mapping:
        data["roles"] = mapping
    rules = [{"match": role.profiles, "managed": [role.session_policy]}
             for role in plan.roles if role.profiles and role.session_policy]
    if rules:
        data["policies"] = {"rules": rules}
    if plan.athena:
        a = plan.athena
        data["logging_account"] = {
            "profile": a.profile,
            "region": a.region or plan.region,
            "athena": {"enabled": True, "database": a.database, "table": a.table, "workgroup": a.workgroup,
                       "organization_id": a.organization_id, "cloudtrail_bucket": a.cloudtrail_bucket,
                       **({"cloudtrail_prefix": a.cloudtrail_prefix} if a.cloudtrail_prefix else {})},
        }
    return data


# Printed at the end of `cactus setup`: enabling the Claude models on Bedrock is
# left to the user on purpose. It accepts the models' EULA for the account and
# sends a form about the company, neither of which the tool should do for them.
BEDROCK_MODEL_STEPS = """\
Claude on Amazon Bedrock (only with `auth: bedrock` in the client config) - once, by hand:
  Nova, used for the report and the permission review, needs nothing: Amazon's models are
  enabled by default; the permission set of auth.profile only needs bedrock:InvokeModel on them.
  Claude, used by Claude Code in the container, needs two one-time steps (they accept the
  model's EULA for the account, so the tool does not do them for you):
  1. Anthropic's first-time-use form, once per account or once from the management account
     for the whole organization: Bedrock console > Model catalog > an Anthropic model >
     submit use case details, or
       aws bedrock put-use-case-for-model-access --form-data "$(base64 -w0 form.json)" --profile <management>
  2. The model's Marketplace subscription, in the Bedrock account, as someone allowed
     aws-marketplace:Subscribe (the session's credentials are not): invoke the model once in the
     console playground, or
       aws bedrock list-foundation-model-agreement-offers --model-id <anthropic model id> --profile <bedrock>
       aws bedrock create-foundation-model-agreement --model-id <anthropic model id> --offer-token <token> --profile <bedrock>
     then `aws bedrock get-foundation-model-availability --model-id <anthropic model id>` shows AVAILABLE.
  Details: docs/SETUP.md, "Enable the models on Bedrock"."""


def client_settings_text(plan: SetupPlan) -> str:
    """`client_settings` as the YAML of an organization file."""
    return ("# Written by `cactus setup` to match what it deployed. Select this organization in the Web UI's\n"
            "# Settings (or pass --org) and adjust freely: setup never overwrites this file.\n"
            + yaml.safe_dump(client_settings(plan), default_flow_style=False, sort_keys=False))


def write_client_settings(plan: SetupPlan, orgs_dir: Path) -> tuple[Optional[Path], str]:
    """
    Write the client settings as `<orgs_dir>/<client.org>.yaml`. An existing
    file is never overwritten (it may have been edited since). Returns the
    path written (or None) and the YAML text.
    """
    text = client_settings_text(plan)
    if not plan.client_org:
        return None, text
    path = orgs_dir / f"{plan.client_org}.yaml"
    if path.exists():
        return None, text
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, text)
    return path, text


def _short(arn: str) -> str:
    return arn[len(AWS_MANAGED_PREFIX):] if arn.startswith(AWS_MANAGED_PREFIX) else arn


# --- CloudFormation ---------------------------------------------------------


def deploy(plan: SetupPlan, session_factory: Callable[..., Any], sleep: Callable[[float], None] = time.sleep) -> None:
    """
    Deploy the roles and, when configured, the Athena stack.

    `session_factory(profile_name=..., region_name=...)` builds a boto3 Session
    (injected for tests).

    Raises:
        SetupError: CloudFormation refused something, or an operation failed.
    """
    role_template = _read(ROLE_TEMPLATE)
    cfn = session_factory(profile_name=plan.profile, region_name=plan.region).client("cloudformation")
    if plan.target == "organization":
        _require_trusted_access(cfn, plan)
        for role in plan.roles:
            deploy_stack_set(cfn, role, role_template, plan, sleep)
    else:
        for role in plan.roles:
            deploy_stack(cfn, role.stack_name, role_template, role.parameters(), sleep)

    if plan.athena:
        a = plan.athena
        athena_cfn = session_factory(profile_name=a.profile, region_name=a.region or plan.region).client("cloudformation")
        deploy_stack(athena_cfn, a.stack_name, _read(ATHENA_TEMPLATE), a.parameters(), sleep)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise SetupError(f"cannot read the template {path}: {e}") from e


def _params(parameters: dict[str, str]) -> list[dict[str, str]]:
    return [{"ParameterKey": k, "ParameterValue": v} for k, v in parameters.items()]


def _error_code(error: Exception) -> str:
    return getattr(error, "response", {}).get("Error", {}).get("Code", "")


def deploy_stack(cfn: Any, stack_name: str, template: str, parameters: dict[str, str],
                 sleep: Callable[[float], None] = time.sleep) -> str:
    """Create or update one stack and wait for it; "nothing to update" is a success. Returns the final status."""
    from botocore.exceptions import ClientError

    request = {"StackName": stack_name, "TemplateBody": template, "Parameters": _params(parameters),
               "Capabilities": ["CAPABILITY_NAMED_IAM"]}
    try:
        status = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]["StackStatus"]
    except ClientError:
        status = None
    try:
        if status and status not in ("REVIEW_IN_PROGRESS", "DELETE_COMPLETE"):
            cfn.update_stack(**request)
            print(f"{stack_name}: updating...")
        else:
            cfn.create_stack(**request, OnFailure="ROLLBACK")
            print(f"{stack_name}: creating...")
    except ClientError as e:
        if "No updates are to be performed" in str(e):
            print(f"{stack_name}: already up to date.")
            return status or "UPDATE_COMPLETE"
        raise SetupError(f"{stack_name}: CloudFormation refused the stack: {e}") from e

    deadline = time.monotonic() + TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        status = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]["StackStatus"]
        if status in STACK_DONE:
            print(f"{stack_name}: {status}")
            return status
        if status in STACK_FAILED:
            raise SetupError(f"{stack_name} ended in {status}; its events in the CloudFormation console say why")
        sleep(POLL_SECONDS)
    raise SetupError(f"{stack_name} was still {status} after {TIMEOUT_SECONDS // 60} minutes")


def _require_trusted_access(cfn: Any, plan: SetupPlan) -> None:
    """Service-managed StackSets need CloudFormation's trusted access in AWS Organizations."""
    from botocore.exceptions import ClientError

    try:
        status = cfn.describe_organizations_access(CallAs=plan.call_as).get("Status")
    except ClientError as e:
        raise SetupError(f"cannot check StackSets' trusted access in AWS Organizations ({e}). Run setup with the "
                         f"management account's profile, or with call_as: DELEGATED_ADMIN from a delegated "
                         f"CloudFormation administrator") from e
    if status != "ENABLED":
        raise SetupError("CloudFormation StackSets are not enabled for AWS Organizations. Enable them once from "
                         f"the management account: aws cloudformation activate-organizations-access --profile "
                         f"{plan.profile} (or CloudFormation console > StackSets > Enable trusted access)")


def deploy_stack_set(cfn: Any, role: RoleSpec, template: str, plan: SetupPlan,
                     sleep: Callable[[float], None] = time.sleep) -> None:
    """
    Create or update the role's StackSet, then make sure it has instances in
    each of its OUs (in the one region: IAM is global, so a second region
    would collide on the role name).
    """
    from botocore.exceptions import ClientError

    common = {"StackSetName": role.stack_name, "CallAs": plan.call_as}
    definition = {
        **common,
        "TemplateBody": template,
        "Parameters": _params(role.parameters()),
        "Capabilities": ["CAPABILITY_NAMED_IAM"],
        "PermissionModel": "SERVICE_MANAGED",
        # Accounts that join the OUs later get the role; leaving removes it.
        "AutoDeployment": {"Enabled": True, "RetainStacksOnAccountRemoval": False},
    }
    preferences = {"FailureTolerancePercentage": 0, "MaxConcurrentPercentage": 100, "RegionConcurrencyType": "PARALLEL"}
    try:
        cfn.describe_stack_set(**common)
        exists = True
    except ClientError as e:
        if _error_code(e) != "StackSetNotFoundException":
            raise SetupError(f"{role.stack_name}: {e}") from e
        exists = False

    try:
        if exists:
            print(f"{role.stack_name}: updating the StackSet and its existing instances...")
            operation = cfn.update_stack_set(**definition, OperationPreferences=preferences)["OperationId"]
            _wait_operation(cfn, role.stack_name, operation, plan.call_as, sleep)
        else:
            print(f"{role.stack_name}: creating the StackSet...")
            cfn.create_stack_set(**definition, Description=f"cactus role {role.name} (iam/cactus-agent-role.yaml)")
        targets: dict[str, Any] = {"OrganizationalUnitIds": role.ous}
        if role.accounts:  # only these accounts of the OUs
            targets.update(Accounts=role.accounts, AccountFilterType="INTERSECTION")
        print(f"{role.stack_name}: deploying to {', '.join(role.ous)}"
              f"{' (accounts ' + ', '.join(role.accounts) + ')' if role.accounts else ''} in {plan.region}...")
        operation = cfn.create_stack_instances(
            **common, DeploymentTargets=targets, Regions=[plan.region],
            OperationPreferences=preferences,
        )["OperationId"]
    except ClientError as e:
        raise SetupError(f"{role.stack_name}: CloudFormation refused the StackSet: {e}") from e
    _wait_operation(cfn, role.stack_name, operation, plan.call_as, sleep)
    print(f"{role.stack_name}: deployed.")

    try:
        instances = cfn.list_stack_instances(**common)["Summaries"]
    except ClientError:
        return
    stale = sorted({i.get("OrganizationalUnitId") for i in instances} - set(role.ous) - {None})
    if stale:
        print(f"  Note: {role.stack_name} still has instances in {', '.join(stale)}, which the file no longer "
              f"lists; they are left alone. Remove them with delete-stack-instances if that is intended.")


def _wait_operation(cfn: Any, stack_set: str, operation_id: str, call_as: str,
                    sleep: Callable[[float], None]) -> None:
    deadline = time.monotonic() + TIMEOUT_SECONDS
    status = "RUNNING"
    while time.monotonic() < deadline:
        status = cfn.describe_stack_set_operation(
            StackSetName=stack_set, OperationId=operation_id, CallAs=call_as)["StackSetOperation"]["Status"]
        if status == "SUCCEEDED":
            return
        if status not in OPERATION_RUNNING:
            raise SetupError(f"{stack_set}: operation {operation_id} ended {status}: "
                             f"{_operation_failures(cfn, stack_set, operation_id, call_as)}")
        sleep(POLL_SECONDS)
    raise SetupError(f"{stack_set}: operation {operation_id} was still {status} after {TIMEOUT_SECONDS // 60} minutes")


def _operation_failures(cfn: Any, stack_set: str, operation_id: str, call_as: str) -> str:
    try:
        results = cfn.list_stack_set_operation_results(
            StackSetName=stack_set, OperationId=operation_id, CallAs=call_as)["Summaries"]
    except Exception:
        return "see the StackSet's operations in the CloudFormation console"
    failed = [f"{r.get('Account')}: {r.get('StatusReason')}" for r in results if r.get("Status") != "SUCCEEDED"]
    return "; ".join(failed[:5]) or "no per-account detail"
