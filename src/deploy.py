"""
`cactus setup`: deploy the optional AWS side of cactus - the Athena table over
the organization trail, which the report reads instead of LookupEvents - and
the companion's hosting for remote sessions (companion.py).

Nothing has to be deployed for a session: its credentials are the user's own,
scoped down on the host with sts:GetScopedCredentials (credentials.py), so
there is no role to create or trust. What the user's permission set needs is
in docs/aws-setup.md.

Two ways in, the same plan underneath:

- flags (`plan_from_flags`): `-a [PROFILE=]BUCKET`, the trail's bucket, the
  organization id read from the deploying profile itself;
- a setup file (see examples/setup/), which says it all.

Either way it can also write the matching client settings: an organization
file under ~/.cactus/orgs with the logging account, so a new user only has to
select it in Settings. It writes no host profiles and no session policy:
profile names are each user's own, and a session starts with the client
config's policy (`readonly`) and asks for more.

Nothing here is clever on purpose: templates/cactus-athena-audit.yaml with its
parameters filled in, deployed with plain CloudFormation calls that are
idempotent, so running setup again after editing the file is the way to change
anything.
"""

import re
import time
from dataclasses import dataclass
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
    PROFILE_PATTERN,
    REGION_PATTERN,
    atomic_write_text,
    split_profile_prefix,
)

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"
COMPANION_TEMPLATE = TEMPLATES_DIR / "cactus-companion.yaml"
COMPANION_STACK = "cactus-companion"
ATHENA_TEMPLATE = TEMPLATES_DIR / "cactus-athena-audit.yaml"

STACK_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,127}$")
KMS_KEY_PATTERN = re.compile(r"^arn:aws[a-z-]*:kms:[a-z0-9-]+:\d{12}:key/[A-Za-z0-9-]+$")
ATHENA_IDENT_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,127}$")
WORKGROUP_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,127}$")
PREFIX_PATTERN = re.compile(r"^[A-Za-z0-9!_.*'()/-]{0,512}$")

SETUP_KEYS = {"profile", "region", "athena", "client"}
ATHENA_KEYS = {"profile", "region", "stack_name", "cloudtrail_bucket", "organization_id", "cloudtrail_prefix",
               "kms_key_arn", "database", "table", "workgroup"}
CLIENT_KEYS = {"org"}

POLL_SECONDS = 10
TIMEOUT_SECONDS = 30 * 60
STACK_DONE = ("CREATE_COMPLETE", "UPDATE_COMPLETE")
STACK_FAILED = ("CREATE_FAILED", "ROLLBACK_COMPLETE", "ROLLBACK_FAILED", "UPDATE_ROLLBACK_COMPLETE",
                "UPDATE_ROLLBACK_FAILED", "DELETE_COMPLETE", "DELETE_FAILED")


class SetupError(Exception):
    """The setup file is invalid, or a deployment failed."""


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
    # Lake Formation governs the account's new databases: the stack hands its own back to IAM (lake_formation_governs).
    lake_formation: bool = False

    def parameters(self) -> dict[str, str]:
        """The parameters of templates/cactus-athena-audit.yaml."""
        return {
            "CloudTrailBucket": self.cloudtrail_bucket,
            "CloudTrailPrefix": self.cloudtrail_prefix,
            "OrganizationId": self.organization_id,
            "DatabaseName": self.database,
            "TableName": self.table,
            "WorkgroupName": self.workgroup,
            "KmsKeyArn": self.kms_key_arn,
            "LakeFormationIamAccess": str(self.lake_formation).lower(),
        }


def lake_formation_governs(lakeformation: Any) -> bool:
    """
    Whether Lake Formation governs the account's new databases: its default
    permissions for them no longer give IAM_ALLOWED_PRINCIPALS access, so a
    database the stack makes would be readable by its creator only, whatever
    IAM says. False when the settings cannot be read (no Lake Formation in use,
    or no right to look): the stack then changes nothing in Lake Formation.
    """
    try:
        settings = lakeformation.get_data_lake_settings().get("DataLakeSettings") or {}
    except Exception:  # botocore's errors: not determinable, so not assumed
        return False
    defaults = settings.get("CreateDatabaseDefaultPermissions") or []
    return not any((p.get("Principal") or {}).get("DataLakePrincipalIdentifier") == "IAM_ALLOWED_PRINCIPALS"
                   for p in defaults)


@dataclass
class SetupPlan:
    profile: str
    region: str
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
    """A setup file's contents as a plan."""
    if not isinstance(data, dict):
        raise SetupError("the setup file must be a YAML mapping")
    if "roles" in data:
        raise SetupError("roles: Cactus no longer deploys a role (each session scopes your own credentials down "
                         "with sts:GetScopedCredentials); remove `roles:` and `target:` from the setup file")
    _no_unknown(data, SETUP_KEYS, "setup file")
    profile = profile or data.get("profile")
    if not isinstance(profile, str) or not PROFILE_PATTERN.match(profile):
        raise SetupError("the deploying profile is missing or invalid: set `profile:` in the file or pass --profile")
    region = data.get("region")
    if not isinstance(region, str) or not REGION_PATTERN.match(region):
        raise SetupError("region must be an AWS region (where the stacks are created)")
    if data.get("athena") is None:
        raise SetupError("nothing to deploy: the setup file has no `athena:`")
    athena = _parse_athena(data["athena"])

    client = data.get("client") or {}
    if not isinstance(client, dict):
        raise SetupError("client must be a mapping")
    _no_unknown(client, CLIENT_KEYS, "client")
    client_org = client.get("org")
    if client_org is not None and (not isinstance(client_org, str) or not ORG_NAME_PATTERN.match(client_org)):
        raise SetupError("client.org must be an organization name (letters, digits, '.', '_' or '-')")
    return SetupPlan(profile=profile, region=region, athena=athena, client_org=client_org)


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


def plan_from_flags(
    session_factory: Callable[..., Any],
    athena: Optional[str] = None,
    region: Optional[str] = None,
    org: Optional[str] = None,
    ask: Optional[Callable[[str], str]] = None,
) -> tuple[SetupPlan, list[str]]:
    """
    The plan of a `cactus setup` without a setup file:

        -a [PROFILE=]BUCKET             the Athena table on the organization trail

    What can be read from AWS instead of asked for is read from the log archive
    profile: its region and the organization it belongs to, each returned as a
    note the user confirms with the plan. A profile with no region of its own
    is asked about (`ask`, the terminal's input), never given one.

    Raises:
        SetupError: nothing to deploy, an invalid value, or AWS refusing one
            of the lookups.
    """
    if not athena:
        raise SetupError("nothing to deploy: give a setup file or -a [PROFILE=]BUCKET (the Athena table over the "
                         "organization trail). Sessions need nothing deployed: see docs/aws-setup.md")
    profile, bucket = split_profile_prefix(athena)
    if profile is None:
        raise SetupError(f"-a {athena}: name the log archive account's profile, -a PROFILE=BUCKET")
    if not PROFILE_PATTERN.match(profile):
        raise SetupError(f"-a {athena}: {profile!r} must be an AWS profile name (the log archive account)")
    if not BUCKET_PATTERN.match(bucket):
        raise SetupError(f"-a {athena}: {bucket!r} must be the bucket the organization trail delivers to")
    notes: list[str] = []
    session = _session(session_factory, profile)
    region = _region(session, profile, region, notes, ask)
    organization = _organization(session, profile)
    notes.append(f"Organization {organization}, from profile {profile}.")
    plan = SetupPlan(profile=profile, region=region, client_org=org_name(org),
                     athena=AthenaSpec(profile=profile, cloudtrail_bucket=bucket, organization_id=organization))
    return plan, notes


def org_name(org: Optional[str]) -> Optional[str]:
    """`--org NAME` checked: the organization file the client settings are written to."""
    if org is not None and not ORG_NAME_PATTERN.match(org):
        raise SetupError("--org must be an organization name (letters, digits, '.', '_' or '-')")
    return org


def _session(session_factory: Callable[..., Any], profile: str) -> Any:
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        return session_factory(profile_name=profile)
    except (ClientError, BotoCoreError) as e:
        raise SetupError(f"cannot use the profile {profile}: {e}") from e


def _region(session: Any, profile: str, region: Optional[str], notes: list[str],
            ask: Optional[Callable[[str], str]] = None) -> str:
    """
    --region, else the profile's own region, else the question: picking it for
    the user would put the stack where nobody expects to find it.
    """
    if not region:
        region = getattr(session, "region_name", None)
        if region:
            notes.append(f"Region {region}, from profile {profile}.")
        elif ask:
            try:
                region = ask(f"Profile {profile} has no region; where should the stack live? ").strip()
            except EOFError:
                region = ""
    if not region:
        raise SetupError(f"no region for profile {profile}: pass --region, or set one in ~/.aws/config")
    if not REGION_PATTERN.match(region):
        raise SetupError(f"{region!r} is not an AWS region")
    return region


def _organization(session: Any, profile: str) -> str:
    """The organization id of the deploying profile, from DescribeOrganization (any account of it may call it)."""
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        organization_id = session.client("organizations").describe_organization()["Organization"]["Id"]
    except (ClientError, BotoCoreError, KeyError) as e:
        raise SetupError(f"cannot read the organization of profile {profile} ({e}). Sign in to an account of the "
                         f"organization, or use a setup file, which says the organization id itself") from e
    if not ORG_ID_PATTERN.match(str(organization_id)):
        raise SetupError(f"profile {profile} reported an unexpected organization id {organization_id!r}")
    return str(organization_id)

# --- what it amounts to -----------------------------------------------------


def describe_plan(plan: SetupPlan) -> list[str]:
    """The confirmation table: what will be deployed where."""
    lines = [f"Profile {plan.profile}, region {plan.region}", ""]
    if plan.athena:
        a = plan.athena
        lines += [f"  {a.stack_name}: Athena table {a.database}.{a.table} (workgroup {a.workgroup}) over "
                  f"s3://{a.cloudtrail_bucket}/{a.cloudtrail_prefix + '/' if a.cloudtrail_prefix else ''}"
                  f"AWSLogs/{a.organization_id}/, on profile {a.profile} ({a.region or plan.region})"]
    return lines


def client_settings(plan: SetupPlan) -> dict[str, Any]:
    """
    The client settings matching the deployment, for an organization file:
    the logging account. The policy a session starts with is never written
    here: sessions start with the client config's (`readonly`) and ask for more.
    """
    data: dict[str, Any] = {}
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
    """`client_settings` as the YAML of an organization file."""
    data = client_settings(plan)
    return ("# Written by `cactus setup` to match what it deployed. Select this organization in the Web UI's\n"
            "# Settings (or pass --org) and adjust freely: setup never overwrites this file.\n"
            + (yaml.safe_dump(data, default_flow_style=False, sort_keys=False) if data else ""))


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


# --- CloudFormation ---------------------------------------------------------


def deploy(plan: SetupPlan, session_factory: Callable[..., Any], sleep: Callable[[float], None] = time.sleep) -> None:
    """
    Deploy the Athena stack.

    `session_factory(profile_name=..., region_name=...)` builds a boto3 Session
    (injected for tests).

    Raises:
        SetupError: CloudFormation refused something, or an operation failed.
    """
    if plan.athena:
        a = plan.athena
        log_session = session_factory(profile_name=a.profile, region_name=a.region or plan.region)
        a.lake_formation = lake_formation_governs(log_session.client("lakeformation"))
        if a.lake_formation:
            print(f"  Lake Formation governs new databases in the log archive account: {a.database} is handed back "
                  f"to IAM access control, so the -reader policy decides who reads it.")
        deploy_stack(log_session.client("cloudformation"), a.stack_name, _read(ATHENA_TEMPLATE), a.parameters(), sleep)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise SetupError(f"cannot read the template {path}: {e}") from e


def _params(parameters: dict[str, Optional[str]]) -> list[dict[str, Any]]:
    """CloudFormation's parameters; None keeps the deployed value."""
    return [{"ParameterKey": k, "UsePreviousValue": True} if v is None else {"ParameterKey": k, "ParameterValue": v}
            for k, v in parameters.items()]


def _error_code(error: Exception) -> str:
    return getattr(error, "response", {}).get("Error", {}).get("Code", "")


def deploy_stack(cfn: Any, stack_name: str, template: str, parameters: dict[str, Optional[str]],
                 sleep: Callable[[float], None] = time.sleep) -> str:
    """Create or update one stack and wait for it; "nothing to update" is a success. Returns the final status."""
    from botocore.exceptions import ClientError

    request = {"StackName": stack_name, "TemplateBody": template, "Parameters": _params(parameters),
               "Capabilities": ["CAPABILITY_NAMED_IAM"]}
    try:
        status = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]["StackStatus"]
    except ClientError:
        status = None
    if status == "ROLLBACK_COMPLETE":
        # A first create that failed: CloudFormation can only delete such a
        # stack, and it holds nothing, so running setup again starts over.
        print(f"{stack_name}: its first creation failed; deleting it to create it again...")
        cfn.delete_stack(StackName=stack_name)
        cfn.get_waiter("stack_delete_complete").wait(
            StackName=stack_name, WaiterConfig={"Delay": POLL_SECONDS, "MaxAttempts": TIMEOUT_SECONDS // POLL_SECONDS})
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


# --- the companion's hosting (remote sessions) -------------------------------


def _stack(cfn: Any, name: str) -> Optional[dict[str, Any]]:
    from botocore.exceptions import ClientError

    try:
        return cfn.describe_stacks(StackName=name)["Stacks"][0]
    except ClientError:
        return None


def _parameters(described: dict[str, Any]) -> dict[str, str]:
    return {p["ParameterKey"]: p.get("ParameterValue", "") for p in described.get("Parameters", [])}


def companion_url(session: Any, stack_name: str = COMPANION_STACK) -> Optional[str]:
    """The address of the companion's hosting in the session's account, or None when there is none (yet)."""
    described = _stack(session.client("cloudformation"), stack_name)
    if (described or {}).get("StackStatus") not in ("CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE"):
        return None
    return {o["OutputKey"]: o["OutputValue"] for o in described.get("Outputs", [])}.get("Url")


def _companion_bucket(session: Any, stack_name: str) -> str:
    described = _stack(session.client("cloudformation"), stack_name) or {}
    bucket = {o["OutputKey"]: o["OutputValue"] for o in described.get("Outputs", [])}.get("BucketName")
    if not bucket:
        raise SetupError(f"{stack_name}: no bucket to send the companion's page to")
    return bucket


def send_companion_page(session: Any, stack_name: str = COMPANION_STACK) -> None:
    """This release's page (companion.page) as the bucket's index.html: CloudFront serves it at once (no cache)."""
    from botocore.exceptions import ClientError

    from .companion import page

    bucket = _companion_bucket(session, stack_name)
    try:
        session.client("s3").put_object(Bucket=bucket, Key="index.html", Body=page(),
                                        ContentType="text/html; charset=utf-8", CacheControl="no-cache")
    except ClientError as e:
        raise SetupError(f"{stack_name}: the companion's page could not be sent: {e}") from e


def companion_page_version(session: Any, stack_name: str = COMPANION_STACK) -> str:
    """
    The version of the page the bucket serves now (the bucket keeps every
    version): another one than the version cactus sent means the page was
    written since, even if it reads the same again.
    """
    from botocore.exceptions import ClientError

    bucket = _companion_bucket(session, stack_name)
    try:
        return str(session.client("s3").head_object(Bucket=bucket, Key="index.html").get("VersionId") or "")
    except ClientError as e:
        raise SetupError(f"{stack_name}: the companion's page could not be looked at: {e}") from e


def deploy_companion(session: Any, sleep: Callable[[float], None] = time.sleep,
                     stack_name: str = COMPANION_STACK) -> str:
    """
    The companion's hosting: one page in a private bucket of the session's
    account, served by CloudFront only (templates/cactus-companion.yaml);
    made the first time, the page sent again every time. Returns its address.
    """
    deploy_stack(session.client("cloudformation"), stack_name, _read(COMPANION_TEMPLATE), {}, sleep)
    send_companion_page(session, stack_name)
    url = companion_url(session, stack_name)
    if not url:
        raise SetupError(f"{stack_name}: made, but it gives no address")
    return url


def remove_companion(session: Any, sleep: Callable[[float], None] = time.sleep,
                     stack_name: str = COMPANION_STACK) -> bool:
    """The companion's hosting deleted: its bucket emptied (every version), then its stack. False if there was none."""
    from botocore.exceptions import ClientError

    cfn = session.client("cloudformation")
    described = _stack(cfn, stack_name)
    if described is None:
        return False
    bucket = {o["OutputKey"]: o["OutputValue"] for o in described.get("Outputs", [])}.get("BucketName")
    if bucket:
        s3 = session.client("s3")
        try:
            for listed in s3.get_paginator("list_object_versions").paginate(Bucket=bucket):
                objects = [{"Key": v["Key"], "VersionId": v["VersionId"]}
                           for v in listed.get("Versions", []) + listed.get("DeleteMarkers", [])]
                if objects:
                    s3.delete_objects(Bucket=bucket, Delete={"Objects": objects, "Quiet": True})
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "NoSuchBucket":
                raise SetupError(f"{stack_name}: its bucket could not be emptied: {e}") from e
    cfn.delete_stack(StackName=stack_name)
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        status = (_stack(cfn, stack_name) or {}).get("StackStatus", "DELETE_COMPLETE")
        if status == "DELETE_COMPLETE":
            return True
        if status == "DELETE_FAILED":
            raise SetupError(f"{stack_name} could not be deleted; its events in the CloudFormation console say why")
        sleep(POLL_SECONDS)
    raise SetupError(f"{stack_name} was still being deleted after {TIMEOUT_SECONDS // 60} minutes")
