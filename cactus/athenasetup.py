"""
`cactus setup-athena`: deploy the CloudTrail table the report queries.

The organizational trail and the bucket it delivers to are assumed to exist -
they are part of the landing zone, not of this tool. What this deploys into the
log archive account is only what is needed to read them: a Glue database, an
external table over the trail's S3 layout with partition projection (so no
crawler and no ALTER TABLE ADD PARTITION is ever needed), an Athena workgroup
and a results bucket with a short lifecycle.

The stack names everything from the config, so `logging_account.athena` and the
deployed resources cannot drift apart.
"""

import json
import time
from pathlib import Path
from typing import Any, Optional

from .config import BUCKET_PATTERN, ORG_ID_PATTERN, LoggingAccountConfig


TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "iam" / "cactus-athena-audit.yaml"

# CloudFormation is slow and this runs interactively; the caller sees progress.
POLL_INTERVAL = 10
DEPLOY_TIMEOUT = 20 * 60
DONE_STATES = ("CREATE_COMPLETE", "UPDATE_COMPLETE")
FAILED_STATES = ("CREATE_FAILED", "ROLLBACK_COMPLETE", "ROLLBACK_FAILED", "UPDATE_ROLLBACK_COMPLETE",
                 "UPDATE_ROLLBACK_FAILED", "DELETE_COMPLETE", "DELETE_FAILED")


class AthenaSetupError(Exception):
    """The stack could not be deployed."""


def stack_parameters(
    logging_account: LoggingAccountConfig,
    cloudtrail_bucket: Optional[str] = None,
    organization_id: Optional[str] = None,
    cloudtrail_prefix: Optional[str] = None,
    kms_key_arn: str = "",
) -> dict[str, str]:
    """
    The template's parameters, taken from the config unless the command line
    overrides them.

    Raises:
        AthenaSetupError: the bucket or the organization id is missing or malformed.
    """
    athena = logging_account.athena
    bucket = cloudtrail_bucket or athena.cloudtrail_bucket
    org_id = organization_id or athena.organization_id
    prefix = (cloudtrail_prefix if cloudtrail_prefix is not None else athena.cloudtrail_prefix) or ""

    if not bucket:
        raise AthenaSetupError(
            "the CloudTrail bucket is not known: set logging_account.athena.cloudtrail_bucket "
            "in the config or pass --bucket")
    if not BUCKET_PATTERN.match(bucket):
        raise AthenaSetupError(f"{bucket!r} is not an S3 bucket name")
    if not org_id:
        raise AthenaSetupError(
            "the organization id is not known: set logging_account.athena.organization_id "
            "in the config or pass --organization-id")
    if not ORG_ID_PATTERN.match(org_id):
        raise AthenaSetupError(f"{org_id!r} is not an AWS organization id (o-...)")

    return {
        "CloudTrailBucket": bucket,
        "CloudTrailPrefix": prefix.strip("/"),
        "OrganizationId": org_id,
        "DatabaseName": athena.database,
        "TableName": athena.table,
        "WorkgroupName": athena.workgroup,
        "KmsKeyArn": kms_key_arn or "",
    }


def deploy_stack(
    logging_account: LoggingAccountConfig,
    stack_name: str,
    parameters: dict[str, str],
    template_path: Optional[Path] = None,
    client: Any = None,
    sleep=time.sleep,
) -> int:
    """
    Create or update the stack and wait for it.

    Returns the process exit code. An update with nothing to change is a
    success, not an error: running setup twice must be safe.
    """
    import boto3
    from botocore.exceptions import ClientError

    path = template_path or TEMPLATE_PATH
    try:
        template = path.read_text(encoding="utf-8")
    except OSError as e:
        raise AthenaSetupError(f"cannot read the template {path}: {e}") from e

    if client is None:
        client = boto3.Session(profile_name=logging_account.profile,
                               region_name=logging_account.region).client("cloudformation")

    request = {
        "StackName": stack_name,
        "TemplateBody": template,
        "Parameters": [{"ParameterKey": k, "ParameterValue": v} for k, v in parameters.items()],
        "Capabilities": ["CAPABILITY_IAM", "CAPABILITY_NAMED_IAM"],
    }
    exists = _stack_exists(client, stack_name)
    try:
        if exists:
            client.update_stack(**request)
            print(f"Updating stack {stack_name}...")
        else:
            client.create_stack(**request, OnFailure="ROLLBACK")
            print(f"Creating stack {stack_name}...")
    except ClientError as e:
        if "No updates are to be performed" in str(e):
            print("The stack is already up to date.")
            _print_outputs(client, stack_name)
            return 0
        raise AthenaSetupError(f"CloudFormation refused the stack: {e}") from e

    state = _wait(client, stack_name, sleep)
    if state not in DONE_STATES:
        raise AthenaSetupError(f"the stack ended in {state}; look at its events in the console")
    print(f"Stack {stack_name}: {state}")
    _print_outputs(client, stack_name)
    print("\nSet logging_account.athena.enabled: true in the config to use it, "
          "or run `cactus report <id> --athena true`.")
    return 0


def _stack_exists(client: Any, stack_name: str) -> bool:
    from botocore.exceptions import ClientError

    try:
        stacks = client.describe_stacks(StackName=stack_name)["Stacks"]
    except ClientError:
        return False
    return bool(stacks) and stacks[0].get("StackStatus") not in ("REVIEW_IN_PROGRESS", "DELETE_COMPLETE")


def _wait(client: Any, stack_name: str, sleep) -> str:
    deadline = time.monotonic() + DEPLOY_TIMEOUT
    state = ""
    while time.monotonic() < deadline:
        try:
            state = client.describe_stacks(StackName=stack_name)["Stacks"][0]["StackStatus"]
        except Exception as e:
            raise AthenaSetupError(f"cannot read the stack's status: {e}") from e
        if state in DONE_STATES or state in FAILED_STATES:
            return state
        print(f"  {state}...")
        sleep(POLL_INTERVAL)
    raise AthenaSetupError(f"the stack was still {state} after {DEPLOY_TIMEOUT}s; check it in the console")


def _print_outputs(client: Any, stack_name: str) -> None:
    try:
        outputs = client.describe_stacks(StackName=stack_name)["Stacks"][0].get("Outputs") or []
    except Exception:
        return
    if outputs:
        print("Outputs:")
        for output in outputs:
            print(f"  {output.get('OutputKey')} = {output.get('OutputValue')}")


def config_snippet(logging_account: LoggingAccountConfig, parameters: dict[str, str]) -> str:
    """The YAML to paste into the config after a deploy, for the message at the end."""
    return json.dumps({
        "logging_account": {
            "profile": logging_account.profile,
            "region": logging_account.region,
            "athena": {
                "enabled": True,
                "database": parameters["DatabaseName"],
                "table": parameters["TableName"],
                "workgroup": parameters["WorkgroupName"],
            },
        }
    }, indent=2)
