"""
Destructive guard: denies deleting, terminating and purging, among the
session's denies (policies.pack_layers). `destructive_guard`:

- `off` (default): nothing added.
- `on`: the destructive actions of the services an agent session uses most
  (DESTRUCTIVE_ACTIONS) are denied, whoever makes the call.
- `own`: the same, except what the agent created: resources whose name holds
  the workspace's marker (`workspace-<8 hex>`, `marker`), EC2, Elastic Load
  Balancing, EFS and VPC Lattice resources tagged at their creation (`workspace=<marker>`,
  or the tag the user chose: `destructive_tag`), and whatever
  CloudFormation deletes while changing a stack named with the marker.
  (`tagged`, its name in 0.2.0, still means `own`.)

Why names: a name is given when a resource is created and, for the services
listed, never changes (the services that rename, RDS and IAM's users and
groups, are left to CloudFormation), and it is in the resource's ARN, which
IAM checks with `NotResource`: a resource of someone else's cannot be made to
carry the marker. Measured in November 2026: IAM matches the pattern as a
plain glob over the whole ARN, `*` crossing `:` and `/` (`log-group:NAME:*`,
`table/NAME`), and a call with no resource ARN (`*`) never matches, so it is
denied. Two ARNs hold a name the agent chooses on top of someone else's
resource: an S3 access point (`accesspoint/NAME/object/KEY`, on any bucket)
and a Lambda alias (`function:THEIRS:NAME`); deletes through them are denied
outright.

Why tags only for EC2, ELB, EFS and VPC Lattice: their ARNs hold generated
ids, not names. A tag proves "created with it" only where IAM can tell a tag
given at creation from one added later: in AWS's Service Reference (read again
in November 2026, every service) only EC2, ECS, ELB, EFS, VPC Lattice, S3
Files, CloudFormation and the two migration services (Elastic Disaster
Recovery, Application Migration Service) have a `<service>:CreateAction` key
on their tagging action. ECS and CloudFormation are covered by name, the
migration services are not what a build session makes, and S3 Files would not
fit the largest combination of guards in three layers. Without that key a tag added later cannot be told from one given at
creation (a service whose create call is authorised through its tagging
action, or that returns an existing resource for a create with its name,
would let a later tag through), so the other services stay by name or
CloudFormation's. Adding the tag to something that exists is denied (the key
missing, or naming the tagging action itself, which a direct ec2:CreateTags
carries: measured), so the tag only comes with a creation. A delete whose
action takes no aws:ResourceTag key is denied (the key missing). A tag of the
user's own choosing that resources already carry makes those deletable too:
that is what choosing it means.

Why stacks hold: a delete is let through when CloudFormation makes it with
the session's own credentials (`aws:CalledViaFirst`, set by AWS, absent from
a direct call: a negated condition on a missing key matches, so denied), and
CloudFormation deletes only what a stack it is told to change holds: changing
or deleting a stack is denied unless its name carries the marker (so a stack
first made from a change set works: measured). Resource import, which would
pull an existing resource into such a stack, and stack refactoring are denied.

A mitigation, like the escalation and exfiltration guards: overwriting is not
deleting (s3:PutObject over an object, a stack replacing a bucket policy),
services not listed are not covered, and a service acting with a role of its
own (a Lambda function, a stack's service role: iam:PassRole, which the
escalation guard's `medium` denies) is outside the session's policy. The
indirect deletions that need no role are denied with the rest: S3 and ECR
lifecycle rules, CloudWatch Logs retention, a shorter Kinesis retention,
DynamoDB TTL, KMS key deletion, and a PartiQL DELETE and a shorter Backup
recovery point lifecycle with `on`, or `own` on a role. Not DynamoDB's item
deletes through BatchWriteItem, which carries puts too.

Where room differs: on a role (its named policies go by ARN, and the
user's grants go in AssumeRole's policy, so the denies have layers of their
own) both levels also cover Glue, Athena, SageMaker, CodeBuild,
CodePipeline, Firehose, OpenSearch, Elastic Beanstalk, Batch, EventBridge
Scheduler and Pipes, CloudWatch, Glacier, Timestream, DAX, MSK, Amazon MQ,
App Runner, Redshift and CodeCommit (ROOMY_*), and `on` there about fifty
more (ON_ROLE_ACTIONS: security services, Cognito, AppSync, Amplify, ACM,
EMR, SES, Bedrock, IoT, QuickSight...). On scoped credentials denies
that overflow the guard layers take the room of the grants a permission
request adds, so these come only as far as the guard layers have room left
(destructive_spare, policies.fill_guard_room): all of them with `on` and the
other guards low, some or none with `own`, whose denies are larger (ON_ONLY
among them, which `on` always denies).

Why each service is named: IAM takes no wildcard in the service prefix
(`*:Delete*` is refused), so a generic deny is not possible.
"""

import re
from typing import Any, Optional

from .escalation import DENY_SID_PREFIX, deny_chars, reserve

DESTRUCTIVE_SID_PREFIX = f"{DENY_SID_PREFIX}Destroy"
DESTRUCTIVE_ALL_SID = reserve(f"{DESTRUCTIVE_SID_PREFIX}All")
DESTRUCTIVE_OWN_SID = reserve(f"{DESTRUCTIVE_SID_PREFIX}Own")

DESTRUCTIVE_OFF = "off"
DESTRUCTIVE_ON = "on"
DESTRUCTIVE_OWN = "own"
DESTRUCTIVE_LEVELS = (DESTRUCTIVE_OFF, DESTRUCTIVE_ON, DESTRUCTIVE_OWN)
# Its name in 0.2.0, read as `own`.
LEGACY_LEVELS = {"tagged": DESTRUCTIVE_OWN}

# Generic on purpose, like the marker: names and tags stay on the resources and in CloudTrail.
TAG_KEY = "workspace"
SAMPLE_WORKSPACE = "0123456789ab"
CLOUDFORMATION = "cloudformation.amazonaws.com"
# A tag the user may choose: `key=value`, IAM's tag characters, not one of AWS's or cactus's own.
TAG_PATTERN = re.compile(r"^(?!aws:)(?!cactus:)([\w.:/+\-@ ]{1,128})=([\w.:/=+\-@ ]{1,256})$")

# Service -> its destructive actions beyond `Delete*`. IAM takes no wildcard in the
# service prefix (`*:Delete*` is refused), so each service is named.
# Named: the resource's name is in its ARN and never changes.
# The extra verbs delete by other means: lifecycle and retention rules, a shorter stream retention.
# Written as the shortest pattern that takes them in (a deny that covers a little more costs nothing):
# the largest combination of guards fills its three layers to within a few dozen characters.
# Left out of `own` on scoped credentials for that room (ON_ONLY): dynamodb:PartiQLDelete and
# backup:UpdateRecoveryPointLifecycle, denied by `on`, and by `own` on a role. Item deletes through
# BatchWriteItem stay open at every level: denying it would deny its puts too.
# Besides deleting, what takes a working resource apart without deleting it (a rule's targets, a function's
# permission to be called, a subscription, a key that encrypts data, a route table's propagation, an Elastic
# IP given back for good): Disable*, Disassociate*, Detach*, Release*, Remove*, Deregister*, Unsubscribe,
# where the service has such actions and an agent session meets them. Not Stop* (started again as easily),
# Revoke* (a security group rule taken away is a tightening as often as an outage) or Modify*/Update*/Put*
# (an overwrite, which no guard tells from a change).
_NAMED: dict[str, tuple[str, ...]] = {
    "s3": ("PutLifecycle*",), "dynamodb": ("UpdateTimeToLive",), "lambda": ("Remove*",), "ecs": ("Deregister*",),
    "ecr": ("BatchDelete*", "PutLifecycle*"), "eks": ("Disassociate*", "Deregister*"), "autoscaling": ("Detach*",),
    "logs": ("PutRetention*", "Disassociate*"), "sns": ("Unsubscribe",),
    "sqs": ("Purge*", "Remove*"), "secretsmanager": (), "ssm": (), "events": ("Disable*", "Remove*"), "states": (),
    "elasticache": (), "backup": (), "kinesis": ("Decrease*",),
    # Ids, not names, in the ARN (KMS keys, hosted zones, distributions): the marker never matches,
    # so these stay CloudFormation's; listed here only because it costs nothing more.
    "kms": ("Schedule*", "Disable*"), "route53": ("Disassociate*",), "cloudfront": (),
}
# Renamed after creation (rds:ModifyDB* with a new identifier, iam:UpdateUser/Group): CloudFormation only.
_RENAMED: dict[str, tuple[str, ...]] = {"rds": ("Remove*",), "iam": ()}
# Ids in the ARN, tag-on-create provable (`<service>:CreateAction`).
_TAGGED: dict[str, tuple[str, ...]] = {
    "ec2": ("Terminate*", "Deregister*", "Disable*", "Disassociate*", "Detach*", "Release*"),
    "elasticloadbalancing": ("Deregister*", "Remove*"), "elasticfilesystem": (), "vpc-lattice": ("Deregister*",)}


def _actions(services: dict[str, tuple[str, ...]]) -> list[str]:
    return [f"{service}:{verb}" for service, extra in services.items() for verb in ("Delete*", *extra)]


NAMED_ACTIONS = _actions(_NAMED) + ["apigateway:DELETE"]
RENAMED_ACTIONS = _actions(_RENAMED)
TAGGED_ACTIONS = _actions(_TAGGED)
DESTRUCTIVE_ACTIONS = NAMED_ACTIONS + RENAMED_ACTIONS + TAGGED_ACTIONS
# `on` has room `own` lacks (no marker, no conditions): what `own` cannot fit on scoped credentials.
# On a role, whose named policies and grants go in AssumeRole's policy, the denies have three layers of
# their own, so `own` takes them too. A recovery point's ARN holds an id: never the marker, so CloudFormation's only.
ON_ONLY = ["dynamodb:PartiQLDelete", "backup:UpdateRecoveryPointLifecycle"]
# More of the services agent sessions use, the same way: named, the name in the ARN and never changed
# (ESHttpDelete: a DELETE on an OpenSearch domain's data, its path under the domain's name; a Glue or
# Timestream table, an EventBridge schedule, a Beanstalk environment named by the agent in someone else's
# database, group or application is the agent's own)...
_ROOMY_NAMED: dict[str, tuple[str, ...]] = {
    "glue": ("BatchDelete*",), "athena": (), "sagemaker": (), "codebuild": (), "codepipeline": (),
    "firehose": (), "es": ("ESHttpDelete",), "elasticbeanstalk": ("Terminate*",), "batch": (),
    "scheduler": (), "pipes": (), "cloudwatch": (), "glacier": (), "timestream": (), "dax": (), "kafka": (),
    "mq": (), "apprunner": (),
}
# ...and two that rename (redshift:ModifyCluster with a new identifier, codecommit:UpdateRepositoryName):
# CloudFormation only, as RDS and IAM.
_ROOMY_RENAMED: dict[str, tuple[str, ...]] = {"redshift": (), "codecommit": ()}
ROOMY_NAMED_ACTIONS = _actions(_ROOMY_NAMED) + ON_ONLY
ROOMY_RENAMED_ACTIONS = _actions(_ROOMY_RENAMED)
# `on` on a role: no marker, no name to rely on, so any service fits, ids in its ARNs or not. The room
# left in the role's layers with every guard on pays for these, with a margin kept (tests). Checked
# against AWS's Service Reference in November 2026: each prefix exists and has Delete* actions
# (Keyspaces' deletes are Drop*); CloudTrail's StopLogging and DeleteTrail are the escalation guard's.
_ON_ROLE: dict[str, tuple[str, ...]] = {
    "cloudtrail": (), "guardduty": (), "config": (), "securityhub": (), "macie2": (),
    "s3express": (), "s3tables": (), "route53domains": (), "route53resolver": (),
    "cognito-idp": (), "cognito-identity": (), "appsync": (), "amplify": (), "acm": (), "acm-pca": (),
    "elasticmapreduce": ("Terminate*",), "emr-serverless": (), "ses": (), "lightsail": (),
    "workspaces": ("Terminate*",), "fsx": (), "transfer": (), "datasync": (), "dms": (),
    "bedrock": ("BatchDelete*",), "aoss": (), "memorydb": (), "iot": (), "appconfig": (),
    "servicediscovery": (), "wafv2": (), "network-firewall": (), "storagegateway": (), "quicksight": (),
    "lakeformation": (), "airflow": (), "codeartifact": (), "codedeploy": (), "imagebuilder": (), "ds": (),
    "redshift-serverless": (), "grafana": (), "aps": (), "dlm": (), "xray": (), "synthetics": (),
}
ON_ROLE_ACTIONS = _actions(_ON_ROLE) + ["cassandra:Drop*"]

# What changes or deletes an existing stack, and so the resources in it (UpdateStack* and DeleteStack*
# take in the stack sets and their instances; ImportStacksToStackSet would pull someone else's stack in).
STACK_CHANGES = ["cloudformation:UpdateStack*", "cloudformation:DeleteStack*", "cloudformation:Execute*",
                 "cloudformation:*Rollback*", "cloudformation:ImportStacks*"]
# CloudFormation's own deletes, which `on` denies with the rest.
STACK_DELETES = ["cloudformation:DeleteStack*"]

TAGGING_ACTIONS = ["ec2:CreateTags", "elasticloadbalancing:AddTags", "elasticfilesystem:TagResource",
                   "elasticfilesystem:CreateTags", "vpc-lattice:TagResource"]
# `<service>:CreateAction` -> the tagging action's own names. Measured in November 2026: a direct
# ec2:CreateTags carries ec2:CreateAction too (its own name), so a missing key alone does not tell a later
# tag; ELB sends none. A tag passes only when the key names a creating action (RunInstances,
# CreateSecurityGroup, CreateLoadBalancer...): StringEqualsIfExists matches a missing key and these names alike.
CREATE_ACTION_KEYS = {"ec2:CreateAction": ["CreateTags"], "elasticloadbalancing:CreateAction": ["AddTags"],
                      "elasticfilesystem:CreateAction": ["TagResource", "CreateTags"],
                      "vpc-lattice:CreateAction": ["TagResource"]}


def marker(workspace: str) -> str:
    """What the names of the agent's resources start with: `workspace-` and the workspace hash's first 8 characters."""
    return f"workspace-{workspace[:8]}"


def parse_tag(value: Optional[str], workspace: str) -> tuple[str, str]:
    """`destructive_tag` (`key=value`) -> (key, value); unset: `workspace=<marker>`."""
    if not value:
        return TAG_KEY, marker(workspace)
    found = TAG_PATTERN.match(value.strip())
    if not found:
        raise ValueError(f"destructive_tag {value!r}: key=value, a tag key not starting with aws: or cactus:")
    return found.group(1), found.group(2)


def normalize_level(value: str) -> str:
    """A level as written (`tagged` included) -> one of DESTRUCTIVE_LEVELS (ValueError otherwise)."""
    value = LEGACY_LEVELS.get(value, value)
    if value not in DESTRUCTIVE_LEVELS:
        raise ValueError(f"destructive_guard must be one of {', '.join(DESTRUCTIVE_LEVELS)}")
    return value


def destructive_deny(level: str, workspace: str, tag: Optional[str] = None,
                     role: bool = False) -> list[dict[str, Any]]:
    """
    The guard's statements at `level` (none for `off`), the exceptions tied
    to `workspace` and `tag`; `role`: for a profile on a role (AssumeRole),
    where `own` has room for the ROOMY_ services and ON_ONLY too, and `on`
    for ON_ROLE_ACTIONS besides.
    """
    level = normalize_level(level)
    if level == DESTRUCTIVE_OFF:
        return []
    # On scoped credentials denies the guard layers cannot hold spill into the session layer, the
    # room of the user's grants (permission requests): the services the role's room pays for stay off.
    roomy = [*ROOMY_NAMED_ACTIONS, *ROOMY_RENAMED_ACTIONS] if role else []
    if level == DESTRUCTIVE_ON:
        return [{"Sid": DESTRUCTIVE_ALL_SID, "Effect": "Deny",
                 "Action": [*DESTRUCTIVE_ACTIONS, *ON_ONLY, *roomy, *(ON_ROLE_ACTIONS if role else []),
                            *STACK_DELETES], "Resource": "*"}]
    key, value = parse_tag(tag, workspace)
    direct = {"StringNotEquals": {"aws:CalledViaFirst": CLOUDFORMATION}}
    return [
        # Named resources and stacks: denied unless CloudFormation makes the call or the name carries the marker.
        {"Sid": DESTRUCTIVE_OWN_SID, "Effect": "Deny",
         "Action": [*NAMED_ACTIONS, *(ROOMY_NAMED_ACTIONS if role else []), *STACK_CHANGES],
         "NotResource": f"arn:*:*:*:*:*{marker(workspace)}*", "Condition": direct},
        # No Sids from here: they cost characters, and the first one names the guard.
        {"Effect": "Deny", "Action": [*RENAMED_ACTIONS, *(ROOMY_RENAMED_ACTIONS if role else [])], "Resource": "*",
         "Condition": direct},
        # EC2, ELB, EFS, VPC Lattice: also a direct delete of what carries the tag (the keys of one operator are ANDed).
        {"Effect": "Deny", "Action": TAGGED_ACTIONS, "Resource": "*",
         "Condition": {"StringNotEquals": {"aws:CalledViaFirst": CLOUDFORMATION, f"aws:ResourceTag/{key}": value}}},
        # The tag only with a creation: a tagging request that carries it while no CreateAction key names a
        # creating action (each key missing or the tagging action's own name, ANDed) tags something that exists.
        {"Effect": "Deny", "Action": TAGGING_ACTIONS, "Resource": "*",
         "Condition": {"ForAnyValue:StringEquals": {"aws:TagKeys": [key]},
                       "StringEqualsIfExists": dict(CREATE_ACTION_KEYS)}},
        # A name of the agent's on someone else's resource: an access point on any bucket, an alias of any function.
        {"Effect": "Deny", "Action": ["s3:Delete*", "s3:PutLifecycle*", "lambda:Delete*"],
         "Resource": ["arn:*:s3:*:*:accesspoint/*", "arn:*:lambda:*:*:function:*:*"], "Condition": direct},
        # Existing resources pulled into a stack of the agent's (import), or moved between stacks (refactor).
        {"Effect": "Deny", "Action": "cloudformation:*", "Resource": "*",
         "Condition": {"Null": {"cloudformation:ImportResourceTypes": "false"}}},
        {"Effect": "Deny", "Action": "cloudformation:*StackRefactor*", "Resource": "*"},
    ]


def destructive_spare(level: str, workspace: str, role: bool = False) -> list[dict[str, Any]]:
    """
    On scoped credentials, what a role's room pays for (the ROOMY_ services, ON_ONLY for `own`, and
    ON_ROLE_ACTIONS for `on`), in that order: added only as far as the guard layers have room left
    (policies.fill_guard_room), never in the session layer. None on a role, which has them all.
    """
    level = normalize_level(level)
    if role or level == DESTRUCTIVE_OFF:
        return []
    if level == DESTRUCTIVE_ON:
        return [{"Effect": "Deny", "Action": [*(a for a in ROOMY_NAMED_ACTIONS if a not in ON_ONLY),
                                              *ROOMY_RENAMED_ACTIONS, *ON_ROLE_ACTIONS], "Resource": "*"}]
    direct = {"StringNotEquals": {"aws:CalledViaFirst": CLOUDFORMATION}}
    return [{"Effect": "Deny", "Action": list(ROOMY_NAMED_ACTIONS), "NotResource": f"arn:*:*:*:*:*{marker(workspace)}*",
             "Condition": direct},
            {"Effect": "Deny", "Action": list(ROOMY_RENAMED_ACTIONS), "Resource": "*", "Condition": direct}]


def destructive_level(statements: list[dict[str, Any]]) -> str:
    """The level of the guard's statements among the tool's denies (`off` without them)."""
    sids = {s.get("Sid") for s in statements}
    if DESTRUCTIVE_ALL_SID in sids:
        return DESTRUCTIVE_ON
    if DESTRUCTIVE_OWN_SID in sids:
        return DESTRUCTIVE_OWN
    return DESTRUCTIVE_OFF


def destructive_costs() -> dict[str, int]:
    """Each level's cost in characters, as shown before a start."""
    return {level: deny_chars(destructive_deny(level, SAMPLE_WORKSPACE)) for level in DESTRUCTIVE_LEVELS}


def destructive_lines(level: str, workspace: str, tag: Optional[str] = None) -> list[str]:
    """What the agent's instructions say about the guard (none for `off`)."""
    level = normalize_level(level)
    if level == DESTRUCTIVE_ON:
        return ["- Deleting, terminating and purging AWS resources, and taking them apart (disabling, detaching, "
                "disassociating, releasing, removing, deregistering), is denied in this session (deletion guard): "
                "do not try, and do not look for another way; say what should be done and let the user do it."]
    if level == DESTRUCTIVE_OWN:
        key, value = parse_tag(tag, workspace)
        name = marker(workspace)
        return [f"- Deleting AWS resources, and taking them apart (disabling, detaching, disassociating, releasing, "
                f"removing, deregistering), is denied (deletion guard), except what you create yourself: "
                f"give every resource a name starting with `{name}` (S3 buckets, Lambda functions, DynamoDB tables, "
                f"SQS queues, SNS topics, log groups, ECR repositories, ECS, EKS, secrets, parameters, rules, state "
                f"machines, CloudFormation and CDK stacks...), and tag EC2, Elastic Load Balancing, EFS and VPC "
                f"Lattice resources "
                f"`{key}={value}` when you create them (TagSpecifications, Terraform default_tags; adding the tag "
                f"later is denied). Resources of a stack whose name starts with `{name}` are deleted by "
                f"CloudFormation when you update or delete it (cdk deploy, aws cloudformation deploy, SAM, "
                f"Terraform's aws_cloudformation_stack). RDS and IAM resources only through such a stack. Resource "
                f"import, stack refactoring and deleting through an S3 access point or a Lambda alias are denied; "
                f"never try to rename or tag someone else's resource to delete it."]
    return []
