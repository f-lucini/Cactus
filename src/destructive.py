"""
Destructive guard: denies deleting, terminating and purging, in the session's
guard layer (on a cactus role, its inline session policy). `destructive_guard`:

- `off` (default): nothing added.
- `on`: the destructive actions of the services an agent session uses most
  (DESTRUCTIVE_ACTIONS) are denied, whoever makes the call.
- `tagged`: the same, except what the agent created with this workspace's
  tag (TAG_KEY, the workspace's hash): EC2, ECS, Elastic Load Balancing and
  EFS resources tagged at their creation, deleted directly (Terraform, the
  CLI); anything else through the CloudFormation stacks it creates with that
  tag (CloudFormation, the CDK, Terraform's aws_cloudformation_stack).

Why direct deletes are limited to four services: a tag proves "created with
it" only where IAM can tell a tag given at creation from one added later. In
AWS's Service Reference (November 2026) only EC2, ECS, ELB, EFS and
CloudFormation have a `<service>:CreateAction` key on their tagging action;
elsewhere the action that tags a new resource also tags an existing one, so
the agent could tag someone else's resource and delete it. There, the tagging
of an existing resource with TAG_KEY is denied (the CreateAction key missing,
or naming the tagging action itself, which a direct ec2:CreateTags carries:
measured), so the tag only comes with a creation.

Why `tagged` holds for stacks (each rule closes a way around it):

- A delete is let through only when CloudFormation makes it with the session's
  own credentials (a forward access session: `aws:CalledViaFirst` is
  cloudformation.amazonaws.com, which AWS sets and the caller cannot). A
  direct call carries no such key, and a negated condition on a missing key
  matches: denied.
- CloudFormation deletes only what a stack it is told to change or delete
  holds, so changing or deleting a stack (UpdateStack, DeleteStack,
  ExecuteChangeSet, rollbacks, StackSets) is denied unless the stack carries
  the workspace's tag (`aws:ResourceTag`); a stack that does not report its
  tags fails closed the same way. Measured in November 2026: a stack a
  CREATE change set makes has no tags until it is executed, and no condition
  key tells a CREATE change set from an UPDATE one, so the first deployment
  of a stack must be a CreateStack (CDK's --method=direct, Terraform's
  aws_cloudformation_stack); later change sets on it pass.
- The tag cannot be put on someone else's stack: setting that key on a stack
  that does not already carry this value is denied (`aws:TagKeys`), and an
  update, which could set it, is denied on such a stack anyway.
- Existing resources cannot be pulled into an own stack and deleted with it:
  resource import (`cloudformation:ImportResourceTypes`) and stack refactoring
  are denied.
- A stack cannot run with a service role (`cloudformation:RoleArn`): it would
  act with the role's permissions, outside the session's, and leave no
  `aws:CalledVia`.

A mitigation, like the escalation and exfiltration guards: overwriting is not
deleting (s3:PutObject over an object; a stack's bucket, topic or queue policy
replacing another's, which its deletion then removes), services not listed
are not covered, and a service acting with a role of its own (a Lambda
function: iam:PassRole, which the escalation guard's `medium` denies) is
outside the session's policy. The indirect deletions that need no role are
denied with the rest: S3 lifecycle rules, DynamoDB TTL, KMS key deletion. The
statements share the guard layer's 2,048 characters.
"""

from typing import Any

from .escalation import DENY_SID_PREFIX, deny_chars

DESTRUCTIVE_SID_PREFIX = f"{DENY_SID_PREFIX}Destroy"

DESTRUCTIVE_OFF = "off"
DESTRUCTIVE_ON = "on"
DESTRUCTIVE_TAGGED = "tagged"
DESTRUCTIVE_LEVELS = (DESTRUCTIVE_OFF, DESTRUCTIVE_ON, DESTRUCTIVE_TAGGED)

# The tag of the stacks the agent may change and delete (its value: the workspace's hash).
TAG_KEY = "cactus-workspace"
SAMPLE_WORKSPACE = "0123456789abcdef"
CLOUDFORMATION = "cloudformation.amazonaws.com"

# Service -> its destructive actions beyond `Delete*`. IAM takes no wildcard in the
# service prefix (`*:Delete*` is refused), so each service is named.
_SERVICES: dict[str, tuple[str, ...]] = {
    "ec2": ("Terminate*", "Deregister*"),
    "s3": ("PutLifecycleConfiguration",),
    "rds": (), "dynamodb": ("UpdateTimeToLive",), "lambda": (), "ecs": (), "ecr": ("BatchDeleteImage",),
    "eks": (), "elasticloadbalancing": (), "autoscaling": (), "logs": (), "sns": (), "sqs": ("PurgeQueue",),
    "kms": ("ScheduleKeyDeletion",), "secretsmanager": (), "ssm": (), "iam": (), "route53": (), "cloudfront": (),
    "events": (), "states": (), "elasticache": (), "elasticfilesystem": (), "backup": (), "kinesis": (),
}
DESTRUCTIVE_ACTIONS = [f"{service}:{verb}" for service, extra in _SERVICES.items()
                       for verb in ("Delete*", *extra)] + ["apigateway:DELETE"]

# The services whose tagging action carries a `<service>:CreateAction` key when the tag comes with the
# resource's creation (AWS's Service Reference, servicereference.us-east-1.amazonaws.com, November 2026):
# only there can a tag be trusted to say "created with it", so only there may a direct delete follow it.
# Elsewhere (Lambda, S3, RDS, DynamoDB, SQS, SNS, KMS, Secrets Manager, Logs, ECR, EKS...) the action that
# tags a new resource also tags an existing one: the agent could tag someone else's and delete it.
OWNED_SERVICES = ("ec2", "ecs", "elasticloadbalancing", "elasticfilesystem")
OWNED_ACTIONS = [a for a in DESTRUCTIVE_ACTIONS if a.split(":")[0] in OWNED_SERVICES]
UNOWNED_ACTIONS = [a for a in DESTRUCTIVE_ACTIONS if a.split(":")[0] not in OWNED_SERVICES]
TAGGING_ACTIONS = ["ec2:CreateTags", "ecs:TagResource", "elasticloadbalancing:AddTags", "elasticfilesystem:TagResource",
                   "elasticfilesystem:CreateTags", "cloudformation:TagResource"]
# `<service>:CreateAction` -> the tagging action's own names. Measured in November 2026: a direct
# ec2:CreateTags carries ec2:CreateAction too (its own name), so a missing key alone does not tell a later
# tag; ECS and ELB send none. A tag passes only when the key names a creating action (RunInstances,
# CreateSecurityGroup, CreateCluster...): StringEqualsIfExists matches a missing key and these names alike.
CREATE_ACTION_KEYS = {"ec2:CreateAction": ["CreateTags"], "ecs:CreateAction": ["TagResource"],
                      "elasticloadbalancing:CreateAction": ["AddTags"],
                      "elasticfilesystem:CreateAction": ["TagResource", "CreateTags"],
                      "cloudformation:CreateAction": ["TagResource"]}

# What changes or deletes an existing stack, and so the resources in it.
STACK_CHANGES = ["cloudformation:UpdateStack*", "cloudformation:DeleteStack*", "cloudformation:ExecuteChangeSet",
                 "cloudformation:RollbackStack", "cloudformation:ContinueUpdateRollback",
                 "cloudformation:*StackInstances", "cloudformation:ImportStacksToStackSet"]
# CloudFormation's own deletes, which `on` denies with the rest.
STACK_DELETES = ["cloudformation:DeleteStack*"]


def destructive_deny(level: str, workspace: str) -> list[dict[str, Any]]:
    """The guard's statements at `level` (none for `off`), the exception tied to `workspace`'s tag."""
    if level == DESTRUCTIVE_OFF:
        return []
    if level not in DESTRUCTIVE_LEVELS:
        raise ValueError(f"destructive_guard must be one of {', '.join(DESTRUCTIVE_LEVELS)}")
    if level == DESTRUCTIVE_ON:
        return [{"Sid": f"{DESTRUCTIVE_SID_PREFIX}All", "Effect": "Deny",
                 "Action": [*DESTRUCTIVE_ACTIONS, *STACK_DELETES], "Resource": "*"}]
    tagged = {f"aws:ResourceTag/{TAG_KEY}": workspace}
    return [
        {"Sid": f"{DESTRUCTIVE_SID_PREFIX}Direct", "Effect": "Deny", "Action": list(UNOWNED_ACTIONS),
         "Resource": "*", "Condition": {"StringNotEquals": {"aws:CalledViaFirst": CLOUDFORMATION}}},
        # EC2, ECS, ELB, EFS: also a direct delete of what carries the workspace's tag (the keys of one
        # operator are ANDed: denied only when neither CloudFormation makes it nor the tag is there).
        {"Sid": f"{DESTRUCTIVE_SID_PREFIX}Owned", "Effect": "Deny", "Action": list(OWNED_ACTIONS), "Resource": "*",
         "Condition": {"StringNotEquals": {"aws:CalledViaFirst": CLOUDFORMATION, **tagged}}},
        {"Sid": f"{DESTRUCTIVE_SID_PREFIX}Stacks", "Effect": "Deny", "Action": list(STACK_CHANGES),
         "Resource": "*", "Condition": {"StringNotEquals": tagged}},
        # No Sids from here: the guard layer's characters are short, and the first ones name the guard.
        # The tag only with a creation: a tagging request that carries it while no CreateAction key names a
        # creating action (each key missing or the tagging action's own name, ANDed) tags something that exists.
        {"Effect": "Deny", "Action": list(TAGGING_ACTIONS), "Resource": "*",
         "Condition": {"ForAnyValue:StringEquals": {"aws:TagKeys": [TAG_KEY]},
                       "StringEqualsIfExists": dict(CREATE_ACTION_KEYS)}},
        {"Effect": "Deny", "Action": "cloudformation:CreateChangeSet", "Resource": "*",
         "Condition": {"Null": {"cloudformation:ImportResourceTypes": "false"}}},
        {"Effect": "Deny", "Action": ["cloudformation:Create*", "cloudformation:Update*"], "Resource": "*",
         "Condition": {"Null": {"cloudformation:RoleArn": "false"}}},
        {"Effect": "Deny", "Action": "cloudformation:*StackRefactor*", "Resource": "*"},
    ]


def destructive_level(statements: list[dict[str, Any]]) -> str:
    """The level of the guard's statements among the tool's denies (`off` without them)."""
    sids = {s.get("Sid") for s in statements}
    if f"{DESTRUCTIVE_SID_PREFIX}All" in sids:
        return DESTRUCTIVE_ON
    if f"{DESTRUCTIVE_SID_PREFIX}Direct" in sids:
        return DESTRUCTIVE_TAGGED
    return DESTRUCTIVE_OFF


def destructive_costs() -> dict[str, int]:
    """Each level's cost in characters, as shown before a start."""
    return {level: deny_chars(destructive_deny(level, SAMPLE_WORKSPACE)) for level in DESTRUCTIVE_LEVELS}


def destructive_lines(level: str, workspace: str) -> list[str]:
    """What the agent's instructions say about the guard (none for `off`)."""
    if level == DESTRUCTIVE_ON:
        return ["- Deleting, terminating and purging AWS resources is denied in this session (destructive guard): "
                "do not try, and do not look for another way; say what should be deleted and let the user do it."]
    if level == DESTRUCTIVE_TAGGED:
        return [f"- Deleting AWS resources is denied (destructive guard), except what you created with the tag "
                f"`{TAG_KEY}={workspace}`. Put the tag on at creation, never later (adding it afterwards is denied): "
                f"EC2 (instances, volumes, security groups...: TagSpecifications, Terraform default_tags), ECS, "
                f"Elastic Load Balancing and EFS resources with it can be deleted directly; anything else only "
                f"through CloudFormation stacks you create with that stack tag. Create each stack with CreateStack, tagged: "
                f"`aws cloudformation create-stack --tags Key={TAG_KEY},Value={workspace}`, CDK `cdk deploy "
                f"--method=direct --tags {TAG_KEY}={workspace}`, Terraform `aws_cloudformation_stack` with that tag "
                f"(a stack first created from a change set has no tags yet, so its execution is denied: "
                f"`aws cloudformation deploy` and SAM work only on a stack that already exists, tagged). You can then "
                f"update and delete it, and CloudFormation removes its resources. Stacks without that tag, resource "
                f"import, stack refactoring and stacks with a service role are denied; do not try to tag someone "
                f"else's stack."]
    return []
