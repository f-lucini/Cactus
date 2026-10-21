"""
Exfiltration guard: denies, in the inline session policy, against moving data
out of an account through AWS's own APIs.

The network allowlist (egress.py) cannot see these: `aws s3 cp s3://ours/x
s3://theirs/x` is a call to an AWS endpoint the session needs anyway, and the
copy happens inside AWS. Off by default (`exfiltration_guard` in the config,
`-x` per session); on, every profile's session policy gets three statements,
built for that profile's account:

- **write**: writing to resources of *another* account (`aws:ResourceAccount`
  not the profile's own): S3 objects (copies and multipart uploads included,
  and the exports other services write with the caller's credentials), SQS
  messages, SNS publishes, Kinesis records, Lambda invocations and ECR
  layer uploads (pushing an image). The condition is IfExists: a request
  without the key (an SMS, or a service that does not set it) is let through
  rather than denied in the session's own account too.
- **share**: making the account's own data reachable from outside, in any
  account: S3 bucket and access point policies and ACLs, replication rules (S3
  and ECR), sharing AMIs, EBS snapshots and RDS/Aurora (DocumentDB, Neptune)
  snapshots, ECR repository policies, AWS RAM resource shares. Unconditional:
  no condition key tells a public or cross-account grant from a harmless one.
  This blocks infrastructure code that writes bucket policies, too.
- **function**: Lambda resource policies (functions and layers) for any
  principal but an AWS service (`lambda:Principal` not `*.amazonaws.com`): no
  public function URL, no other account allowed to invoke a function or read
  its code. Service principals stay, since every event source needs one.

A mitigation, not a perimeter: what is not listed (an SQS or SNS policy set as
an attribute, KMS grants, secrets' or other services' resource policies,
backups copied to other accounts, log subscriptions, a public endpoint the
agent deploys) still moves data out, and an upload signed with someone else's
keys (a presigned URL) is no AWS call of the session at all: only the network
allowlist sees it. Like the escalation guard, the statements have a budget
(EXFILTRATION_BUDGET) of the 2048 inline characters.
"""

from typing import Any

from .escalation import DENY_SID_PREFIX, deny_chars

# The statements' Sids share this prefix, so the policy table can tell them apart.
EXFILTRATION_SID_PREFIX = f"{DENY_SID_PREFIX}Exfil"

# What the statements may take of the 2048-character inline policy (compact JSON).
EXFILTRATION_BUDGET = 768

# An account id of the right length, for the cost shown before any account is known.
SAMPLE_ACCOUNT = "123456789012"

WRITE_ACTIONS = [
    "s3:PutObject*",             # PutObject (copies, multipart uploads), PutObjectAcl/Tagging/Retention/LegalHold
    "sqs:SendMessage",           # SendMessageBatch too
    "sns:Publish",               # PublishBatch too
    "kinesis:PutRecord*",        # PutRecord, PutRecords
    "lambda:Invoke*",            # InvokeFunction, InvokeFunctionUrl, InvokeAsync
    "ecr:*LayerUpload",          # InitiateLayerUpload, CompleteLayerUpload: no image pushed
]

SHARE_ACTIONS = [
    "s3:Put*Policy",             # PutBucketPolicy, PutAccessPointPolicy, PutMultiRegionAccessPointPolicy
    "s3:Put*Acl",                # PutBucketAcl, PutObjectAcl, PutObjectVersionAcl
    "s3:PutReplication*",        # PutReplicationConfiguration
    "ec2:Modify*ImageAttribute",  # ModifyImageAttribute, ModifyFpgaImageAttribute: launch permissions
    "ec2:ModifySnapshotAttribute",  # createVolumePermission
    "rds:ModifyDB*SnapshotAttribute",  # ModifyDBSnapshotAttribute, ModifyDBClusterSnapshotAttribute
    "ecr:SetRepositoryPolicy",
    "ecr:PutReplication*",       # PutReplicationConfiguration
    "ram:*ResourceShare",        # Create/Update/Associate/Disassociate/DeleteResourceShare
]

FUNCTION_ACTIONS = "lambda:Add*Permission"  # AddPermission, AddLayerVersionPermission


def exfiltration_deny(account_id: str) -> list[dict[str, Any]]:
    """The guard's statements for a profile of `account_id` (its own account is the only one written to)."""
    return [
        {"Sid": f"{EXFILTRATION_SID_PREFIX}Write", "Effect": "Deny", "Action": list(WRITE_ACTIONS), "Resource": "*",
         "Condition": {"StringNotEqualsIfExists": {"aws:ResourceAccount": account_id}}},
        {"Sid": f"{EXFILTRATION_SID_PREFIX}Share", "Effect": "Deny", "Action": list(SHARE_ACTIONS), "Resource": "*"},
        {"Sid": f"{EXFILTRATION_SID_PREFIX}Fn", "Effect": "Deny", "Action": FUNCTION_ACTIONS, "Resource": "*",
         "Condition": {"StringNotLike": {"lambda:Principal": "*.amazonaws.com"}}},
    ]


def exfiltration_cost() -> int:
    """What the statements take of the inline policy (an account id is always 12 digits)."""
    return deny_chars(exfiltration_deny(SAMPLE_ACCOUNT))


def has_exfiltration_deny(statements: list[dict[str, Any]]) -> bool:
    """True when the tool's deny statements include the guard's."""
    return any(str(s.get("Sid", "")).startswith(EXFILTRATION_SID_PREFIX) for s in statements)
