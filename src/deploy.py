"""
`cactus setup`: deploy the AWS side of cactus - the role the agent assumes in
each account, and optionally the Athena table over the organization trail.

Two ways in, the same plan underneath:

- flags, for the common cases and no file to write (`plan_from_flags`):
  `-p PROFILE=POLICY` for one account, `-m PROFILE -o OU=POLICY` for an
  organization, `-a [PROFILE=]BUCKET` for Athena. The policy is the role's own,
  which every session there is capped by. What the flags leave out is read from
  the deploying profile itself: the permission set it is signed in with, its
  region, its organization id;
- a setup file (see examples/setup/), for everything else.

Either way it says which roles to create, with which ceiling policy, for which
IAM Identity Center permission set, and where:

- `target: organization`: from the management account (or a delegated
  CloudFormation administrator), one service-managed StackSet per role,
  deployed to the organizational units listed for it; accounts that join those
  OUs later get the role automatically;
- `target: account`: one stack per role in the profile's own account.

Optionally it also deploys the Athena table over the organizational trail into
the log archive account (iam/cactus-athena-audit.yaml), and writes the matching
client settings: an organization file under ~/.cactus/orgs with the role name
and the logging account, so a new user only has to select it in Settings. It
writes no host profiles and no default session policy: profile names are each
user's own, and a session starts with the client config's policy (read-only)
and asks for more.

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
    DEFAULT_ROLE_NAME,
    ORG_ID_PATTERN,
    ORG_NAME_PATTERN,
    POLICY_REF_PATTERN,
    PROFILE_GLOB_PATTERN,
    PROFILE_PATTERN,
    REGION_PATTERN,
    ROLE_NAME_PATTERN,
    atomic_write_text,
    split_profile_prefix,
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
             "bind_source_identity", "ous", "accounts", "profiles", "stack_name"}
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
    # Client side, optional: the host profiles (names or globs) that reach the
    # accounts with this role, written to the organization file.
    profiles: list[str] = field(default_factory=list)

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

    stack_name = data.get("stack_name") or f"{prefix}-{name}"
    if not isinstance(stack_name, str) or not STACK_NAME_PATTERN.match(stack_name):
        raise SetupError(f"{where}: stack_name must start with a letter and contain only letters, digits and '-'")
    if "stack_name" not in data and names.count(name) > 1:
        raise SetupError(f"role {name} is listed more than once: give each entry its own `stack_name:`")

    return RoleSpec(name=name, policy_arn=arn, permission_set=permission_set, stack_name=stack_name,
                    ous=list(dict.fromkeys(ous)), accounts=list(dict.fromkeys(accounts)),
                    profiles=list(dict.fromkeys(profiles)), **flags)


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


# --- without a file: the flags ----------------------------------------------


# The short forms of `cactus start -p`, so a role's policy is written the same way.
POLICY_SHORT_FORMS = {
    "readonly": "ReadOnlyAccess",
    "poweruser": "PowerUserAccess",
    "viewonly": "job-function/ViewOnlyAccess",
    "admin": "AdministratorAccess",
    "administrator": "AdministratorAccess",
    "securityaudit": "SecurityAudit",
}
# The roles IAM Identity Center creates in each account: AWSReservedSSO_<permission set>_<16 hex>.
SSO_ROLE_PATTERN = re.compile(r"^AWSReservedSSO_(?P<name>.+)_[0-9a-f]{16}$")


def permission_set_of(arn: str) -> Optional[str]:
    """
    The IAM Identity Center permission set an assumed-role ARN belongs to, or
    None when the caller is not an Identity Center session.

        arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Developers_1a2b3c4d5e6f0789/jane -> Developers
    """
    parts = str(arn or "").split("/")
    if len(parts) < 3 or not parts[0].endswith(":assumed-role"):
        return None
    match = SSO_ROLE_PATTERN.match(parts[1])
    return match.group("name") if match else None


def plan_from_flags(
    session_factory: Callable[..., Any],
    permission: Optional[str] = None,
    management: Optional[str] = None,
    ous: Optional[list[str]] = None,
    athena: Optional[str] = None,
    region: Optional[str] = None,
    permission_set: Optional[str] = None,
    role: Optional[str] = None,
    org: Optional[str] = None,
    ask: Optional[Callable[[str], str]] = None,
) -> tuple[SetupPlan, list[str]]:
    """
    The plan of a `cactus setup` without a setup file:

        -p PROFILE=POLICY               one role in that profile's own account (a stack)
        -m PROFILE -o OU=POLICY ...     one role per policy, on those OUs (StackSets)
        -a [PROFILE=]BUCKET             the Athena table on the organization trail
        -r NAME                         the role's name, instead of the default

    The policy is always spelled out. It becomes the role's own managed policy
    and its permissions boundary, so it is the ceiling of every session in those
    accounts, and a default for that would be a guess nobody reads. What can be read from AWS instead of asked for is: the
    permission set the deploying profile is signed in with (the only one the
    role will trust), its region, and, with `-m`, the organization it belongs
    to - which also says whether it is the management account or a delegated
    CloudFormation administrator, the one difference StackSets need to be told
    about (CallAs). Each of those is returned as a note, because the user
    confirms the plan before anything is deployed and a wrong permission set is
    the one mistake that is hard to see afterwards. A profile with no region of
    its own is asked about (`ask`, the terminal's input), never given one.

    Returns the plan and those notes; `describe_plan` says the rest.

    Raises:
        SetupError: contradictory flags, an invalid value, or AWS refusing one
            of the lookups.
    """
    ous = list(ous or [])
    if permission and management:
        raise SetupError("-p deploys in one account and -m in an organization: use one or the other")
    if ous and not management:
        raise SetupError("-o names organizational units, which are deployed with -m <management profile>")
    if not permission and not management:
        raise SetupError("nothing to deploy: give a setup file, -p PROFILE=POLICY for one account, "
                         "or -m PROFILE -o OU=POLICY for an organization")
    if management and not ous:
        raise SetupError("-m needs at least one -o OU=POLICY: the organizational units to deploy to "
                         "(-o r-xxxx=POLICY for the whole organization)")

    if role is not None and not ROLE_NAME_PATTERN.match(role):
        raise SetupError("-r must be an IAM role name (the client config then needs role_name: <name>)")

    notes: list[str] = []
    profile = management or _flag_key(permission, "-p", PROFILE_PATTERN, "an AWS profile name")
    session = _session(session_factory, profile)
    account, caller = _caller(session, profile)
    permission_set = permission_set or _caller_permission_set(caller, profile, notes)
    if not PERMISSION_SET_PATTERN.match(permission_set):
        raise SetupError("--permission-set must be the name of an IAM Identity Center permission set")
    region = _region(session, profile, region, notes, ask)

    call_as, organization = "SELF", None
    if management or athena:
        organization, management_account = _organization(session, profile)
        if management and account != management_account:
            call_as = "DELEGATED_ADMIN"
            notes.append(f"Profile {profile} is account {account}, not the management account "
                         f"({management_account}), so the StackSets are deployed as a delegated CloudFormation "
                         f"administrator. It has to be registered as one (docs/aws-setup.md).")
        else:
            notes.append(f"Organization {organization}, from profile {profile}.")

    if permission:
        target = "account"
        roles = [_role(role or DEFAULT_ROLE_NAME, _ceiling(permission, "-p"), permission_set)]
    else:
        target, roles = "organization", _ou_roles(ous, permission_set, role)
    plan = SetupPlan(target=target, profile=profile, region=region, roles=roles, call_as=call_as,
                     athena=_athena_spec(athena, organization, profile), client_org=org_name(org))
    return plan, notes


def _ou_roles(ous: list[str], permission_set: str, role: Optional[str] = None) -> list[RoleSpec]:
    """
    One role per distinct ceiling, deployed to every OU that asked for it: two
    OUs with the same ceiling are one role in one StackSet. A single ceiling
    everywhere keeps the default role name (or `-r`), so the client needs one
    setting at most; several are named after their ceiling
    (CactusReadOnlyAccess), which `-r` cannot rename apart.
    """
    by_ceiling: dict[str, list[str]] = {}
    seen: dict[str, str] = {}
    for value in ous:
        ou = _flag_key(value, "-o", OU_PATTERN, "an organizational unit id (ou-...) or the root id (r-...)")
        ceiling = _ceiling(value, "-o")
        if ou in seen and seen[ou] != ceiling:
            raise SetupError(f"-o {ou} is given two ceilings ({seen[ou]} and {ceiling}): an account can hold only "
                             f"one role of a given name, so one OU gets one ceiling")
        seen[ou] = ceiling
        if ou not in by_ceiling.setdefault(ceiling, []):
            by_ceiling[ceiling].append(ou)
    single = len(by_ceiling) == 1
    if role and not single:
        raise SetupError(f"-r {role} names one role, but {len(by_ceiling)} ceilings were asked for: give one "
                         f"ceiling, or a setup file, which names every role itself")
    return [_role((role or DEFAULT_ROLE_NAME) if single else _role_name(ceiling), ceiling, permission_set, ous=ou_ids)
            for ceiling, ou_ids in by_ceiling.items()]


def _role(name: str, ceiling: str, permission_set: str, ous: Optional[list[str]] = None) -> RoleSpec:
    return RoleSpec(name=name, policy_arn=policy_arn(ceiling, f"the ceiling of {name}"),
                    permission_set=permission_set, stack_name=f"cactus-{name}", ous=list(ous or []))


def _role_name(ceiling: str) -> str:
    """`Cactus` + the policy's own name: job-function/ViewOnlyAccess -> CactusViewOnlyAccess."""
    name = "Cactus" + re.sub(r"[^A-Za-z0-9]", "", ceiling.rsplit("/", 1)[-1])[:58]
    if not ROLE_NAME_PATTERN.match(name):
        raise SetupError(f"cannot name a role after the policy {ceiling}: use a setup file, which names roles itself")
    return name


def _flag_key(value: str, flag: str, pattern: Any, what: str) -> str:
    """The part before `=` of `-p profile=ceiling` or `-o ou=ceiling`."""
    key = value.partition("=")[0].strip()
    if not pattern.match(key):
        raise SetupError(f"{flag} {value}: {key!r} must be {what}")
    return key


def _ceiling(value: str, flag: str) -> str:
    """
    The policy after `=`, short forms expanded: the role's own, and so the
    ceiling of its sessions. There is no default; it has to be said.
    """
    key, _, ref = value.partition("=")
    ref = ref.strip()
    if not ref:
        raise SetupError(f"{flag} {key} does not say a policy: write {flag} {key}=POLICY, the role's own policy "
                         f"and so the most a session there will ever be able to do (readonly, poweruser, viewonly, "
                         f"admin, a managed policy name such as AWSLambda_FullAccess, or a policy ARN)")
    ref = POLICY_SHORT_FORMS.get(ref.lower(), ref)
    policy_arn(ref, f"{flag} {value}: the ceiling")  # checked here, resolved in _role
    return ref


def org_name(org: Optional[str]) -> Optional[str]:
    """`--org NAME` checked: the organization file the client settings are written to."""
    if org is not None and not ORG_NAME_PATTERN.match(org):
        raise SetupError("--org must be an organization name (letters, digits, '.', '_' or '-')")
    return org


def _athena_spec(athena: Optional[str], organization_id: Optional[str], profile: str) -> Optional[AthenaSpec]:
    """`-a [PROFILE=]BUCKET`: the trail's bucket, under the organization the deploying profile belongs to."""
    if not athena:
        return None
    log_profile, bucket = split_profile_prefix(athena)
    log_profile = log_profile or profile
    if not PROFILE_PATTERN.match(log_profile):
        raise SetupError(f"-a {athena}: {log_profile!r} must be an AWS profile name (the log archive account)")
    if not BUCKET_PATTERN.match(bucket):
        raise SetupError(f"-a {athena}: {bucket!r} must be the bucket the organization trail delivers to")
    if not organization_id:
        raise SetupError(f"-a needs the organization of profile {profile}, which could not be read")
    return AthenaSpec(profile=log_profile, cloudtrail_bucket=bucket, organization_id=organization_id)


def _session(session_factory: Callable[..., Any], profile: str) -> Any:
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        return session_factory(profile_name=profile)
    except (ClientError, BotoCoreError) as e:
        raise SetupError(f"cannot use the profile {profile}: {e}") from e


def _caller(session: Any, profile: str) -> tuple[str, str]:
    """(account id, caller ARN) of the deploying profile."""
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        identity = session.client("sts").get_caller_identity()
        return identity["Account"], identity["Arn"]
    except (ClientError, BotoCoreError, KeyError) as e:
        raise SetupError(f"cannot read who profile {profile} is ({e}). Sign in (aws sso login --profile {profile}), "
                         f"or name the permission set with --permission-set") from e


def _caller_permission_set(arn: str, profile: str, notes: list[str]) -> str:
    """The permission set `profile` is signed in with: the one the role will trust."""
    name = permission_set_of(arn)
    if not name:
        raise SetupError(f"profile {profile} is not an IAM Identity Center session ({arn}), so there is no permission "
                         f"set to trust: name one with --permission-set")
    notes.append(f"Permission set {name}, the one profile {profile} is signed in with; only it will be allowed to "
                 f"assume the role. Pass --permission-set to trust another one.")
    return name


def _region(session: Any, profile: str, region: Optional[str], notes: list[str],
            ask: Optional[Callable[[str], str]] = None) -> str:
    """
    --region, else the profile's own region, else the question. IAM is global,
    but the stacks still live in one region, and picking it for the user would
    put them where nobody expects to find them.
    """
    if not region:
        region = getattr(session, "region_name", None)
        if region:
            notes.append(f"Region {region}, from profile {profile}.")
        elif ask:
            try:
                region = ask(f"Profile {profile} has no region; where should the stacks live? ").strip()
            except EOFError:
                region = ""
    if not region:
        raise SetupError(f"no region for profile {profile}: pass --region, or set one in ~/.aws/config")
    if not REGION_PATTERN.match(region):
        raise SetupError(f"{region!r} is not an AWS region")
    return region


def _organization(session: Any, profile: str) -> tuple[str, str]:
    """
    (organization id, management account id) of the deploying profile. Both
    come from one DescribeOrganization, which any account of the organization
    may call: the id finds the trail's logs, the management account says
    whether StackSets are deployed as SELF or as a delegated administrator.
    """
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        organization = session.client("organizations").describe_organization()["Organization"]
        organization_id, management_account = organization["Id"], organization["MasterAccountId"]
    except (ClientError, BotoCoreError, KeyError) as e:
        raise SetupError(f"cannot read the organization of profile {profile} ({e}). Sign in to an account of the "
                         f"organization, or use a setup file, which says the organization id and call_as itself") from e
    if not ORG_ID_PATTERN.match(str(organization_id)):
        raise SetupError(f"profile {profile} reported an unexpected organization id {organization_id!r}")
    return organization_id, str(management_account)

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
    The client settings matching the deployment, for an organization file: the
    role to assume - one for everything, or one per host profile when the setup
    file mapped them (`profiles:`, names or globs) - and the logging account.

    The policy a session starts with is never written here: sessions start with
    the client config's (read-only) and ask for more. Nor are profile names
    invented: without `profiles:`, a deployment with several roles leaves the
    mapping to the user, with `_roles_hint` to say what to map.
    """
    data: dict[str, Any] = {}
    role_names = list(dict.fromkeys(r.name for r in plan.roles))
    mapping = {glob: role.name for role in plan.roles for glob in role.profiles}
    if len(role_names) == 1:
        data["role_name"] = role_names[0]
    elif mapping:
        data["roles"] = mapping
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


def client_settings_text(plan: SetupPlan) -> str:
    """`client_settings` as the YAML of an organization file (comments only when it has nothing to say)."""
    data = client_settings(plan)
    return ("# Written by `cactus setup` to match what it deployed. Select this organization in the Web UI's\n"
            "# Settings (or pass --org) and adjust freely: setup never overwrites this file.\n"
            + _roles_hint(plan)
            + (yaml.safe_dump(data, default_flow_style=False, sort_keys=False) if data else ""))


def _roles_hint(plan: SetupPlan) -> str:
    """
    With several role names, the commented `roles:` mapping to fill in: setup
    knows the roles it deployed and where, but not what this machine calls the
    profiles that reach those accounts.
    """
    names = list(dict.fromkeys(r.name for r in plan.roles))
    if len(names) < 2 or any(role.profiles for role in plan.roles):
        return ""
    where = {r.name: ", ".join(r.ous) or "this account" for r in plan.roles}
    width = max(len(name) for name in names)
    lines = ["#\n# Deployed with more than one role. Map your own profiles (names or globs) to them:\n#\n",
             "#   roles:\n"]
    lines += [f'#     "profile-glob": {name.ljust(width)}   # {where[name]}\n' for name in names]
    return "".join(lines)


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
