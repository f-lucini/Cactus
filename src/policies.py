"""
Session policy resolution.

    profile ──rules──▶ PolicySpec ──account──▶ ResolvedPolicy
                       (names, file)          (policy layers for GetScopedCredentials)

A session's credentials are the user's own, scoped down (credentials.py) by
up to three policy layers whose intersection is what the agent may do:

    guard layer(s): Allow * with Cactus's denies (escalation, exfiltration and
                    destructive guards, mcp_only, the remote instances' accounts)
    session layer:  the named policies' statements, the inline file, the grants
                    (and the denies the guard layers had no room for)

GetScopedCredentials takes inline policies only, 2,048 characters each, and
no managed policy ARNs: a named policy is fetched (iam:GetPolicyVersion, on
the host) and its statements are copied into the session layer. AWS's
ReadOnlyAccess and ViewOnlyAccess are far too large for that, and a policy
cannot name every service's reads with one wildcard (`*:Get*` is refused), so
`readonly` and `viewonly` are Cactus's own compact ones (READONLY_SERVICES):
the services a build session uses most; anything else is asked for with
`cactus-perm`. `unrestricted` (Allow *) is Cactus's too, so that a session
narrowed by the guards alone needs no IAM read. A deny counts the same in any
layer, so the denies are packed where there is room (pack_layers): every
combination of the guards fits.

A profile on the optional cactus role (`role_name`, `roles`) gets one
AssumeRole session policy instead (`role=True`): the named policies by ARN
(PolicyArns, at most ten, no characters spent; Cactus's own are AWS's
ReadOnlyAccess, ViewOnlyAccess and AdministratorAccess there), and one inline document with
the tool's denies, the inline file and the grants, 2,048 characters in all;
denies that do not fit there are scoped onto the role's session instead.

Everything here fails closed: a profile that cannot be given a policy raises
PolicyError, and the session does not start.
"""

import fnmatch
import functools
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from botocore.exceptions import BotoCoreError, ClientError

from .config import MAX_MANAGED_POLICIES, PROFILE_PATTERN, PoliciesConfig, PolicySpec
from .credentials import MAX_SCOPE_LAYERS, atomic_write
from .escalation import (ASSUME_ROLE_DENY, ASSUME_ROLE_DENY_SID, DENY_SID_PREFIX, ESCALATION_ACTIONS,
                         broad_iam_actions, guard_level, reserve, reserved_sid, statement_matches)
from .destructive import DESTRUCTIVE_OFF, destructive_level
from .exfiltration import EXFILTRATION_OFF, exfiltration_level


# GetScopedCredentials' Policy parameter: at most 2,048 characters per layer.
# The session token that carries every layer has a size limit of its own,
# reported as SessionTokenUtilization (a percentage).
INLINE_POLICY_MAX_CHARS = 2048
INLINE_POLICY_WARN_CHARS = int(INLINE_POLICY_MAX_CHARS * 0.8)
TOKEN_UTILIZATION_WARN_PERCENT = 80
# The session layer is the last; the guards may take the others.
MAX_GUARD_LAYERS = MAX_SCOPE_LAYERS - 1

AWS_MANAGED_PREFIX = "arn:aws:iam::aws:policy/"
# `readonly` on a cactus role: AWS's own read-only policy, passed by ARN (it costs no characters there).
ROLE_READONLY_ARN = f"{AWS_MANAGED_PREFIX}ReadOnlyAccess"

# What the host calls on each layer's credentials to add the next one.
SCOPE_ACTION = "sts:GetScopedCredentials"

# The guard layer's own allow: a layer must allow what passes through it, and
# this one only takes away (its denies); the session layer says what is allowed.
GUARD_ALLOW = {"Effect": "Allow", "Action": "*", "Resource": "*"}
# Last in the session layer (and in a role's inline policy): the agent's credentials cannot mint new ones.
# Measured in November 2026: with a broad session policy, the agent could call GetScopedCredentials on
# its own credentials (DurationSeconds alone adds no layer, so the three-layer limit never stops it) and
# get an access key the host never recorded, whose calls the activity report, finding a session's events
# by its keys, would not see. The session layer is the last one: nothing is added on its credentials.
RESCOPE_DENY = {"Sid": reserve(f"{DENY_SID_PREFIX}Rescope"), "Effect": "Deny", "Action": SCOPE_ACTION, "Resource": "*"}

# Beside a ceiling, in the first guard layer: the call that adds the next layer on its credentials.
CEILING_SCOPE_ALLOW = {"Sid": reserve("AllowScope"), "Effect": "Allow", "Action": SCOPE_ACTION, "Resource": "*"}

# The always-on role-assumption deny (plus, when the escalation guard is on,
# the richer level sets), from escalation.py.
DEFAULT_DENY_STATEMENTS = [ASSUME_ROLE_DENY]

# `mcp_only`: AWS only through an AWS managed MCP server. The server marks every
# request it forwards with aws:ViaAWSMCPService; a direct call (the CLI, an SDK,
# Terraform) has no such key, and IfExists makes a missing key match, so it is
# denied. Two other requests may carry no such key and are let through: the
# server's check of its own action (aws-mcp:*, aws:IsMcpServiceAction in AWS's
# documentation; in October 2026 that check passed without the exemption, AWS
# being about to drop those actions), and a call a service makes on the
# session's behalf after one that came through the server (S3 decrypting with
# KMS: aws:ViaAWSService), since AWS does not say the MCP key follows it there.
# The keys of one operator are ANDed, and AWS sets all three, never the caller:
# a direct call has none.
# What the MCP server may do is still the rest of the session policy.
# sts:GetScopedCredentials is left out: the host calls it directly on a guard
# layer's credentials to add the next layer, and this deny would refuse that
# call. Whoever holds the session's credentials can only narrow them with it.
MCP_ONLY_SID = reserve(f"{DENY_SID_PREFIX}OutsideMcp")
MCP_ONLY_DENY = {"Sid": MCP_ONLY_SID, "Effect": "Deny", "NotAction": "sts:GetScopedCredentials", "Resource": "*",
                 "Condition": {"BoolIfExists": {"aws:ViaAWSMCPService": "false", "aws:IsMcpServiceAction": "false",
                                                "aws:ViaAWSService": "false"}}}

# `readonly`: Cactus's compact read-only policy, in place of AWS's
# ReadOnlyAccess (tens of thousands of characters). Service -> the read verbs
# it has; reads that return secrets' values are left out (Secrets Manager's),
# as ReadOnlyAccess does. Other services, and their writes, are asked for.
# Never wider than ReadOnlyAccess: every action each pattern matches is one
# ReadOnlyAccess grants (checked against AWS's Service Reference by
# tests/e2e/test_cactus_policies_aws_e2e.py), so a verb is narrowed where the
# service has a read AWS leaves out (Athena's GetSessionEndpoint, which hands
# out a session's token; Glue's GetConnection, which returns its password).
# The services are the ones build and operations sessions read most (compute, storage, databases, queues,
# networking, deployment, logs and metrics, identity, keys, DNS and CDN): the layer is full to within the
# grants' room, so a service comes in only in place of another. Organizations is not among them: from a
# workload account, where sessions run, most of its reads are refused (only the management account or a
# delegated administrator makes them); ec2:Search* (transit and local gateway routes) took its place.
READONLY = "readonly"
READONLY_SERVICES: dict[str, tuple[str, ...]] = {
    # Search*: a transit gateway's routes and multicast groups, a local gateway's routes.
    "ec2": ("Describe*", "Get*", "Search*"),
    "s3": ("Get*", "List*"),
    "lambda": ("Get*", "List*"),
    "logs": ("Describe*", "Get*", "ListTags*", "FilterLogEvents"),
    "cloudwatch": ("Describe*", "Get*", "List*"),
    "dynamodb": ("Describe*", "Get*", "List*", "Query", "Scan"),
    "rds": ("Describe*", "List*"),
    "ecs": ("Describe*", "List*"),
    "ecr": ("Describe*", "Get*", "List*"),
    "eks": ("Describe*", "List*"),
    "sns": ("Get*", "List*"),
    "sqs": ("Get*", "List*"),
    "cloudformation": ("Describe*", "Get*", "List*"),
    "iam": ("Get*", "List*"),
    "kms": ("Describe*", "Get*", "List*"),
    "ssm": ("Describe*", "Get*", "List*"),
    "apigateway": ("GET",),
    "events": ("Describe*", "List*"),
    "states": ("Describe*", "List*"),
    "route53": ("Get*", "List*"),
    "elasticloadbalancing": ("Describe*",),
    "autoscaling": ("Describe*",),
    "cloudfront": ("Get*", "List*"),
    "acm": ("Describe*", "List*"),
    "secretsmanager": ("Describe*", "List*"),
    "cloudtrail": ("Describe*", "Get*", "LookupEvents"),
    "athena": ("GetQuery*", "GetWork*", "GetTable*", "List*"),
    "glue": ("GetDatabase*", "GetTable*"),
    "elasticache": ("Describe*",),
    "codebuild": ("BatchGet*", "List*"),
    "tag": ("Get*",),
}


def readonly_statements() -> list[dict[str, Any]]:
    """The `readonly` policy: one Allow of every service's read verbs."""
    actions = [f"{service}:{verb}" for service, verbs in READONLY_SERVICES.items() for verb in verbs]
    return [{"Effect": "Allow", "Action": actions, "Resource": "*"}]


# `viewonly`: what resources there are and how they are set up, not what they hold, like AWS's
# ViewOnlyAccess (job-function/ViewOnlyAccess) and never wider: every action a pattern matches is one
# ViewOnlyAccess grants on every resource (checked as `readonly` is). No Get* (object contents, items,
# log events, parameter values, query results). Where a service's Describe* or List* takes in an action
# ViewOnlyAccess leaves out (Secrets Manager's, SSM's DescribeParameters, CloudWatch's alarms, a new EC2
# quote), the patterns are narrower, or the service is left out: anything else is asked for.
VIEWONLY = "viewonly"
VIEWONLY_SERVICES: dict[str, tuple[str, ...]] = {
    "ec2": ("DescribeInstance*", "DescribeVpc*", "DescribeSubnets", "DescribeSecurityGroup*", "DescribeRouteTables",
            "DescribeNetwork*", "DescribeImages", "DescribeVolume*", "DescribeRegions", "DescribeTags",
            "DescribeTransitGateway*", "Search*"),
    "s3": ("ListAllMyBuckets", "ListBucket"),
    "lambda": ("List*",),
    "logs": ("Describe*",),
    "cloudwatch": ("List*",),
    "dynamodb": ("DescribeTable*", "ListTables", "ListTags*"),
    "rds": ("Describe*",),
    "ecs": ("Describe*", "List*"),
    "ecr": ("DescribeRepositories", "DescribeImages", "ListImages"),
    "eks": ("Describe*", "ListClusters", "ListNodegroups", "ListAddons"),
    "sns": ("List*",),
    "sqs": ("List*",),
    "cloudformation": ("DescribeStacks", "List*"),
    "iam": ("List*",),
    "kms": ("ListKeys",),
    "events": ("ListRule*", "ListTargets*"),
    "states": ("ListStateMachine*", "ListExecutions"),
    "route53": ("List*",),
    "elasticloadbalancing": ("DescribeLoadBalancers", "DescribeTargetGroups"),
    "autoscaling": ("Describe*",),
    "cloudfront": ("List*",),
    "acm": ("Describe*", "List*"),
    "cloudtrail": ("DescribeTrails", "LookupEvents"),
    "athena": ("List*",),
    "elasticache": ("Describe*",),
    "codebuild": ("ListBuilds*", "ListProjects"),
    "bedrock": ("ListFoundation*", "ListInference*"),
    "organizations": ("List*",),
}


def viewonly_statements() -> list[dict[str, Any]]:
    """The `viewonly` policy: one Allow of the services' view actions."""
    actions = [f"{service}:{verb}" for service, verbs in VIEWONLY_SERVICES.items() for verb in verbs]
    return [{"Effect": "Allow", "Action": actions, "Resource": "*"}]


# `unrestricted`: the session is not narrowed by a policy of its own, only by the guards: what the
# credentials it comes from allow (your permissions and the ceiling; on a cactus role, the role's).
# Known locally, so it needs no IAM read, which AdministratorAccess (the same Allow) would.
UNRESTRICTED = "unrestricted"


def unrestricted_statements() -> list[dict[str, Any]]:
    """The `unrestricted` policy: everything, which the layers before it then narrow."""
    return [{"Effect": "Allow", "Action": "*", "Resource": "*"}]


# `orgreadonly`: AWS Organizations' reads, which `readonly` leaves out (from a workload account most are
# refused; from the management account or a delegated administrator they list the accounts, OUs and
# policies). Named beside `readonly` when a session needs them (`-p mgmt=readonly -p mgmt=orgreadonly`):
# about 60 characters, where AWS's AWSOrganizationsReadOnlyAccess copied in takes about 390 (it also has
# the account service's contact and region reads). Never wider than it (the same end-to-end check).
ORG_READONLY = "orgreadonly"


def org_readonly_statements() -> list[dict[str, Any]]:
    """The `orgreadonly` policy: Organizations' Describe* and List*."""
    return [{"Effect": "Allow", "Action": ["organizations:Describe*", "organizations:List*"], "Resource": "*"}]


# `netadmin`, `sysadmin`, `dbadmin`: AWS's job functions (job-function/NetworkAdministrator,
# SystemAdministrator, DatabaseAdministrator) are 2,400 to 7,900 characters, too large for scoped
# credentials even compacted. These are parts of them that fit one layer with room for grants, named in
# place of readonly: what each AWS policy allows on every resource, unconditioned, as the fewest
# wildcards that take in nothing it leaves out (chosen against AWS's Service Reference in November
# 2026, the most actions per character first: about 89%, 95% and 99% of those actions), and its other
# statements (a role it may pass, a service-linked role it may create) as they are. Never wider than the
# job function (the end-to-end check); what they leave out is asked for. On a cactus role, the job
# function itself, by ARN.
NETADMIN = "netadmin"
SYSADMIN = "sysadmin"
DBADMIN = "dbadmin"
_JOB_FUNCTIONS: dict[str, tuple[list[str], list[dict[str, Any]]]] = {
    NETADMIN: (["autoscaling:Describe*", "directconnect:*", "ec2:*AssignIpv6*", "ec2:*AssociateAddress*",
               "ec2:*AssociateRouteTable*", "ec2:*Carrier*", "ec2:*CidrBlock*", "ec2:*Classic*",
               "ec2:*ConnectionRoute*", "ec2:*Customer*", "ec2:*Dhcp*", "ec2:*Egress*", "ec2:*EndpointConnection*",
               "ec2:*ForVpc*", "ec2:*GatewayRoutes*", "ec2:*GatewayVpc*", "ec2:*Gateways*", "ec2:*GroupIngress*",
               "ec2:*GroupRule*", "ec2:*GroupVpc*", "ec2:*InternetGateway*", "ec2:*Moving*", "ec2:*NetworkAcl*",
               "ec2:*NetworkInterface*", "ec2:*Pairs*", "ec2:*PrivateIp*", "ec2:*RouteTables*",
               "ec2:*ServiceConfiguration*", "ec2:*Stale*", "ec2:*TablePropagation*", "ec2:*TableVpc*", "ec2:*Tags*",
               "ec2:*ToVpc*", "ec2:*Vgw*", "ec2:*VpcAttribute*", "ec2:*VpcPeering*", "ec2:*Vpcs*", "ec2:*VpnGateway*",
               "ec2:*Zones*", "ec2:CreateDefault*", "ec2:DescribeSecurity*", "ec2:DescribeVpcEndpoints*",
               "ec2:GetVpn*", "ec2:ModifyVpn*", "ec2:ReplaceRoute*", "elasticbeanstalk:*Info*",
               "elasticbeanstalk:Describe*", "elasticbeanstalk:List*", "elasticloadbalancing:*", "interconnect:*",
               "logs:DescribeLog*", "networkmanager:*", "route53:*", "route53domains:*", "sns:*Topics*"],
               [{"Effect": "Allow", "Action": ["iam:GetRole", "iam:ListRoles", "iam:PassRole"],
                 "Resource": "arn:aws:iam::*:role/flow-logs-*"},
                {"Effect": "Allow", "Action": ["iam:CreateServiceLinkedRole"], "Resource": "*",
                 "Condition": {"StringLike": {"iam:AWSServiceName": ["transitgateway.amazonaws.com"]}}}]),
    SYSADMIN: (["acm:Describe*", "acm:Get*", "acm:List*", "autoscaling:*", "cloudwatch:*", "codecommit:Get*",
               "codecommit:List*", "codecommit:Put*", "codecommit:Update*", "codedeploy:*", "codepipeline:*",
               "config:*", "ds:*", "ec2:*AddressTo*", "ec2:*Customer*", "ec2:*Datafeed*", "ec2:*Dhcp*",
               "ec2:*GroupRule*", "ec2:*LaunchTemplate*", "ec2:*Link*", "ec2:*Pair*", "ec2:*PrivateIp*",
               "ec2:*Purchase*", "ec2:*Tags*", "ec2:*Vgw*", "ec2:*VpcPeering*", "ec2:*VpnGateway*", "ec2:Allocate*",
               "ec2:Associate*", "ec2:Cancel*", "ec2:Copy*", "ec2:Describe*", "ec2:GetConsole*", "ec2:Import*",
               "ec2:Modify*", "ec2:Release*", "ec2:Replace*", "ec2:Request*", "ec2:Reset*", "ec2:Run*",
               "elasticloadbalancing:*", "events:*", "iam:*For*", "iam:*Policies*", "iam:*Providers*",
               "iam:GetAccount*", "iam:GetGroup*", "iam:GetPolicy*", "iam:GetRole*", "iam:GetUser*", "iam:Simulate*",
               "iam:Upload*", "kms:*Encrypt*", "kms:Describe*", "kms:Get*", "kms:List*", "lambda:Create*",
               "lambda:Delete*", "lambda:Get*", "lambda:List*", "lambda:Update*", "logs:*", "rds:Describe*",
               "rds:List*", "rolesanywhere:Get*", "rolesanywhere:List*", "route53:*", "route53domains:*", "s3:*",
               "ses:*", "sns:*", "sqs:*", "trustedadvisor:*"],
               [{"Effect": "Allow", "Action": ["iam:GetRole", "iam:ListRoles", "iam:PassRole"],
                 "Resource": ["arn:aws:iam::*:role/rds-monitoring-role", "arn:aws:iam::*:role/ec2-sysadmin-*",
                              "arn:aws:iam::*:role/ecr-sysadmin-*", "arn:aws:iam::*:role/lambda-sysadmin-*"]}]),
    DBADMIN: (["cloudwatch:*Actions*", "cloudwatch:Describe*", "cloudwatch:Get*", "cloudwatch:List*",
              "datapipeline:Activate*", "datapipeline:Create*", "datapipeline:Delete*", "datapipeline:Describe*",
              "datapipeline:List*", "datapipeline:Query*", "dynamodb:*", "ec2:*Vpcs*", "ec2:*Zones*",
              "ec2:DescribeAddresses", "ec2:DescribeInternet*", "ec2:DescribeSubnets", "elasticache:*", "iam:*Roles*",
              "iam:GetRole", "kms:ListKeys", "lambda:CreateEvent*", "lambda:CreateFunction", "lambda:DeleteEvent*",
              "lambda:DeleteFunction", "lambda:ListEvent*", "lambda:ListFunctions", "logs:*Events*", "logs:Create*",
              "logs:DescribeLog*", "logs:PutMetric*", "pi:*Key*", "pi:*Reports*", "pi:*Resource*", "pi:Create*",
              "pi:Delete*", "pi:Get*", "rds:*", "redshift:*", "s3:*Accelerate*", "s3:*BucketTagging*",
              "s3:*Lifecycle*", "s3:*Version*", "s3:Abort*", "s3:CreateBucket", "s3:DeleteObject*", "s3:Get*",
              "s3:List*", "s3:PutBucketWebsite", "s3:PutObject*", "s3:PutReplication*", "s3:Replicate*",
              "s3:Restore*", "sns:*Subscribe*", "sns:*Topic*", "sns:Get*", "sns:List*"],
              [{"Effect": "Allow", "Action": ["iam:PassRole"],
                "Resource": ["arn:aws:iam::*:role/rds-monitoring-role", "arn:aws:iam::*:role/rdbms-lambda-access",
                             "arn:aws:iam::*:role/lambda_exec_role", "arn:aws:iam::*:role/lambda-dynamodb-*",
                             "arn:aws:iam::*:role/lambda-vpc-execution-role",
                             "arn:aws:iam::*:role/DataPipelineDefaultRole",
                             "arn:aws:iam::*:role/DataPipelineDefaultResourceRole"]}]),
}
JOB_FUNCTION_ARNS = {NETADMIN: f"{AWS_MANAGED_PREFIX}job-function/NetworkAdministrator",
                     SYSADMIN: f"{AWS_MANAGED_PREFIX}job-function/SystemAdministrator",
                     DBADMIN: f"{AWS_MANAGED_PREFIX}job-function/DatabaseAdministrator"}


def job_function_statements(name: str) -> list[dict[str, Any]]:
    """One of `netadmin`, `sysadmin`, `dbadmin`: its Allow on every resource, then the job function's others."""
    allow, others = _JOB_FUNCTIONS[name]
    return [{"Effect": "Allow", "Action": list(allow), "Resource": "*"}, *json.loads(json.dumps(others))]


# Cactus's own policies, known without IAM: name -> (their statements, the AWS managed policy a cactus
# role gets in their place, by ARN, where size costs nothing).
CACTUS_POLICIES: dict[str, tuple[Any, str]] = {
    READONLY: (readonly_statements, f"{AWS_MANAGED_PREFIX}ReadOnlyAccess"),
    VIEWONLY: (viewonly_statements, f"{AWS_MANAGED_PREFIX}job-function/ViewOnlyAccess"),
    UNRESTRICTED: (unrestricted_statements, f"{AWS_MANAGED_PREFIX}AdministratorAccess"),
    ORG_READONLY: (org_readonly_statements, f"{AWS_MANAGED_PREFIX}AWSOrganizationsReadOnlyAccess"),
    **{name: (functools.partial(job_function_statements, name), arn) for name, arn in JOB_FUNCTION_ARNS.items()},
}
ROLE_CACTUS_ARNS = {arn: name for name, (_, arn) in CACTUS_POLICIES.items()}


class PolicyError(Exception):
    """A session policy could not be resolved. The session must not start."""


def _document(statements: list[dict[str, Any]]) -> str:
    return json.dumps({"Version": "2012-10-17", "Statement": statements}, separators=(",", ":"))


@dataclass
class ResolvedPolicy:
    """
    What one profile's credentials are given: for GetScopedCredentials the
    guard layers, then the session layer; on a cactus role (`role`) the
    AssumeRole session policy, the managed ARNs and one inline document.
    """

    # The named policies, as given or resolved (`readonly`, AWS managed or customer managed ARNs).
    managed_arns: list[str]
    inline_document: str  # the session layer (on a role: the inline session policy), compact JSON
    inline_file: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    # The parsed inline file, kept so the document can be recomposed when a
    # permission request is granted mid-session.
    custom: Optional[dict[str, Any]] = None
    # Allow statements granted through permission requests: the workspace's
    # persistent grants first, then the ones approved in this session.
    grants: list[dict[str, Any]] = field(default_factory=list)
    # The tool's own deny statements, in the guard layer(s).
    deny_statements: list[dict[str, Any]] = field(default_factory=lambda: list(DEFAULT_DENY_STATEMENTS))
    # The named policies' statements: copied into the session layer; on a role, read for the checks only.
    managed_statements: list[dict[str, Any]] = field(default_factory=list)
    # On a cactus role: one AssumeRole session policy, the named policies passed by ARN.
    role: bool = False
    # `ceiling:`'s statements: the first guard layer allows only them (scoped credentials; [] for Allow *).
    ceiling: list[dict[str, Any]] = field(default_factory=list)
    # On a cactus role: the denies that did not fit its inline policy, as scoped layers on its session.
    role_layers: list[str] = field(default_factory=list)
    # How many guard layers the session may have: fewer when the host's credentials come with scoped layers
    # of their own (AWS Credential Daemon's boundary, credsd.layers), STS taking three in all.
    guard_room: int = MAX_GUARD_LAYERS

    def to_dict(self) -> dict[str, Any]:
        """For meta.json."""
        return {
            "managed": list(self.managed_arns),
            "inline": json.loads(self.inline_document) if self.inline_document else None,
            "inline_file": self.inline_file,
            "grants": [s.get("Sid", "") for s in self.grants],
            "guard": [json.loads(layer) for layer in self.guard_layers()],
            "layers": len(self.layers()),
            "role": self.role,
            "ceiling": bool(self.ceiling),
        }

    def guard_layers(self) -> list[str]:
        """
        The layers before the session layer (on a cactus role: its scoped layers, or its inline policy when
        the denies are in it). Raises PolicyError when the denies do not fit.
        """
        if self.role:
            return list(self.role_layers) or [self.inline_document]
        return self.layers()[:-1]

    def outside_ceiling(self, actions: list[str]) -> list[str]:
        """The `actions` no Allow of the ceiling covers (none without a ceiling): a grant of them stays denied."""
        if not self.ceiling:
            return []
        allows = [s for s in self.ceiling if s.get("Effect") == "Allow"]
        return [a for a in actions if not any(statement_matches(s, a) for s in allows)]

    def layers(self) -> list[str]:
        """
        Every scoped layer, in the order GetScopedCredentials is called with them: the guard layers, then the
        session layer (with the denies the guard layers had no room for). On a cactus role: the scoped layers
        on its session, none when its inline policy holds the denies.
        """
        if self.role:
            return list(self.role_layers)
        session = [*self.managed_statements, *(_statements(self.custom) if self.custom else []), *self.grants]
        return pack_layers(fit_denies(self.deny_statements, session), self.ceiling, session, guards=self.guard_room)

    def guard_denied(self, actions: list[str]) -> list[str]:
        """
        The `actions` (or patterns) a deny of the tool refuses, wholly or in part (a wildcard), on every
        resource whatever the conditions (the destructive guard's `on`, the escalation guard's): a grant of
        them stays denied. Conditional denies (`own`, the exfiltration guard) depend on the resource, and are
        left to the request's checks.
        """
        absolute = [p for s in self.deny_statements if s.get("Effect") == "Deny" and "Action" in s
                    and not s.get("Condition") and "*" in ([s.get("Resource")] if isinstance(s.get("Resource"), str)
                                                           else (s.get("Resource") or []))
                    for p in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])]
        return [a for a in actions if any(patterns_overlap(a, p) for p in absolute)]

    def with_grants(self, grants: list[dict[str, Any]]) -> "ResolvedPolicy":
        """The same policy with `grants` in place of the current ones (raises PolicyError if too large)."""
        if self.role:
            inline = compose_role_inline(self.deny_statements, self.custom, grants)
            return replace(self, inline_document=inline.document, warnings=inline.warnings, grants=list(grants),
                           role_layers=inline.layers)
        document, warnings = compose_inline(self.custom, grants, self.managed_statements)
        changed = replace(self, inline_document=document, warnings=warnings, grants=list(grants))
        changed.layers()
        return changed

    def with_denies(self, deny_statements: list[dict[str, Any]]) -> "ResolvedPolicy":
        """The same policy with other tool denies (raises PolicyError when they do not fit)."""
        return replace(self, deny_statements=list(deny_statements)).with_grants(self.grants)


# --- profiles ---------------------------------------------------------------


def expand_profiles(patterns: list[str], available: list[str]) -> list[str]:
    """
    Turn the configured names/globs into concrete host profile names.

    A plain name is used as is (it need not be listed: `default` often comes
    from environment variables). A glob must match at least one host profile.
    """
    result: list[str] = []
    for pattern in patterns:
        if any(c in pattern for c in "*?["):
            matches = sorted(p for p in available if fnmatch.fnmatchcase(p, pattern))
            if not matches:
                raise PolicyError(f"profile pattern {pattern!r} matches no host profile (available: {', '.join(sorted(available)) or 'none'})")
            for name in matches:
                if not PROFILE_PATTERN.match(name):
                    raise PolicyError(f"host profile {name!r} matched {pattern!r} but its name is not usable as a container profile")
            result.extend(matches)
        else:
            result.append(pattern)
    return list(dict.fromkeys(result))


# --- rule selection ---------------------------------------------------------


def select_spec(profile: str, policies: PoliciesConfig) -> PolicySpec:
    """
    First matching rule wins; `default` is the fallback (`-p PROFILE=POLICY` is
    folded into the rules by `apply_cli_policies`); a `--policy-file` override
    then replaces the inline file of whatever was picked.
    """
    spec = None
    for rule in policies.rules:
        if any(fnmatch.fnmatchcase(profile, pattern) for pattern in rule.match):
            spec = rule.spec
            break
    if spec is None:
        if policies.default is None:
            raise PolicyError(f"no policy rule matches profile {profile!r} and policies.default is null")
        spec = policies.default
    for pattern, path in policies.inline_overrides.items():
        if fnmatch.fnmatchcase(profile, pattern):
            return replace(spec, inline_file=path)
    return spec


# --- named policies ---------------------------------------------------------


def cactus_policy(ref: str) -> Optional[str]:
    """The Cactus policy a name stands for (`readonly`, `viewonly`, `unrestricted`, any case or punctuation), or None."""
    name = normalize_policy_name(ref)
    return name if name in CACTUS_POLICIES else None


def is_readonly(ref: str) -> bool:
    """Whether a policy name stands for one of Cactus's own (`readonly`, `viewonly`, `unrestricted`): no IAM read needed."""
    return cactus_policy(ref) is not None


def resolve_managed(refs: list[str], account_id: str, iam_client: Optional[Any], role: bool = False) -> list[str]:
    """
    Names to ARNs, `readonly` kept as it is (Cactus's own; on a cactus role,
    `role`, AWS's ReadOnlyAccess, passed by ARN). A full ARN is
    kept. A name is looked up as an AWS managed policy first, then as a
    customer managed policy in `account_id`, with iam:GetPolicy (read-only) on
    the host profile. When neither exists under that exact name, the short
    form is tried: `PowerUser` is matched case-insensitively against the
    account's policy names, with "Access" appended when needed
    (`poweruser` -> PowerUserAccess), through iam:ListPolicies. `iam_client`
    may be None when every ref is `readonly` or an ARN.
    """
    arns: list[str] = []
    catalog: Optional[PolicyCatalog] = None
    for ref in refs:
        ref = SHORT_FORM_ALIASES.get(normalize_policy_name(ref), ref)
        own = cactus_policy(ref)
        if own:
            arns.append(CACTUS_POLICIES[own][1] if role else own)
            continue
        if ref.startswith("arn:"):
            arns.append(ref)
            continue
        if iam_client is None:
            raise PolicyError(f"managed policy {ref!r} needs an IAM lookup but no IAM client was given")
        candidates = [f"{AWS_MANAGED_PREFIX}{ref}", f"arn:aws:iam::{account_id}:policy/{ref}"]
        for arn in candidates:
            if _policy_exists(arn, iam_client, ref):
                arns.append(arn)
                break
        else:
            catalog = catalog or PolicyCatalog(iam_client)
            arns.append(catalog.match(ref, account_id))
    arns = list(dict.fromkeys(arns))
    if len(arns) > MAX_MANAGED_POLICIES:
        raise PolicyError(f"at most {MAX_MANAGED_POLICIES} named policies per session, got {len(arns)}")
    return arns


def managed_statements(arns: list[str], iam_client: Optional[Any]) -> list[dict[str, Any]]:
    """
    The statements of the named policies, to copy into the session layer:
    `readonly`'s, or each policy's default version read with
    iam:GetPolicy/GetPolicyVersion on the host. Their Sids are dropped: they
    cost characters, and two policies may use the same one.

    Raises:
        PolicyError: a policy cannot be read.
    """
    statements: list[dict[str, Any]] = []
    for arn in arns:
        if arn in CACTUS_POLICIES:
            statements += CACTUS_POLICIES[arn][0]()
            continue
        if iam_client is None:
            raise PolicyError(f"managed policy {arn} must be read from IAM but no IAM client was given")
        try:
            document = _managed_document(iam_client, arn)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code")
            raise PolicyError(f"cannot read managed policy {arn}: {code} (the host profile needs iam:GetPolicy and "
                              f"iam:GetPolicyVersion; or copy its statements into an inline file)") from e
        except BotoCoreError as e:
            raise PolicyError(f"cannot read managed policy {arn}: {e}") from e
        for statement in _statements(document):
            statements.append({k: v for k, v in statement.items() if k != "Sid"})
    return statements


# Short forms that "Access" appended does not reach, as `cactus setup` reads them.
SHORT_FORM_ALIASES = {"admin": "AdministratorAccess", "administrator": "AdministratorAccess"}


def normalize_policy_name(name: str) -> str:
    """What short forms are compared on: lower case, letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


class PolicyCatalog:
    """
    The managed policies visible to one account, listed lazily (AWS managed,
    then customer managed) so a short name can be matched against them.
    """

    def __init__(self, iam_client: Any):
        self._iam = iam_client
        self._listed: dict[str, list[dict[str, str]]] = {}  # scope -> [{name, path, arn}]

    def match(self, ref: str, account_id: str) -> str:
        """
        The one ARN a short name stands for.

        A candidate matches when its name, or its name without the trailing
        "Access", equals `ref` ignoring case and punctuation. A `ref` with a
        path (`job-function/viewonly`) is compared path included. AWS managed
        policies are searched before customer managed ones, and an equal name
        before one that needed "Access" appended.

        Raises:
            PolicyError: no match, or several matches at the same level.
        """
        wanted = normalize_policy_name(ref)
        with_path = "/" in ref
        for scope in ("AWS", "Local"):
            exact, suffixed = [], []
            for policy in self._list(scope, ref):
                name = (policy["path"].strip("/") + "/" + policy["name"]) if with_path else policy["name"]
                have = normalize_policy_name(name)
                if have == wanted:
                    exact.append(policy["arn"])
                elif have == wanted + "access":
                    suffixed.append(policy["arn"])
            for found in (exact, suffixed):
                if len(found) == 1:
                    return found[0]
                if found:
                    raise PolicyError(f"managed policy {ref!r} is ambiguous: {', '.join(sorted(found))}. Use the exact name or the ARN.")
        raise PolicyError(
            f"managed policy {ref!r} is neither an AWS managed policy nor a customer managed policy "
            f"in account {account_id}, also not as a short form (poweruser -> PowerUserAccess). "
            f"Use the full ARN if it lives elsewhere."
        )

    def _list(self, scope: str, ref: str) -> list[dict[str, str]]:
        if scope not in self._listed:
            try:
                pages = self._iam.get_paginator("list_policies").paginate(Scope=scope)
                self._listed[scope] = [
                    {"name": p["PolicyName"], "path": p.get("Path", "/"), "arn": p["Arn"]}
                    for page in pages for p in page.get("Policies", [])
                ]
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code")
                raise PolicyError(
                    f"cannot resolve managed policy {ref!r}: iam:ListPolicies failed ({code}). "
                    f"Give the exact name or the ARN instead."
                ) from e
            except BotoCoreError as e:
                raise PolicyError(f"cannot resolve managed policy {ref!r}: {e}") from e
        return self._listed[scope]


def _policy_exists(arn: str, iam_client: Any, ref: str) -> bool:
    try:
        iam_client.get_policy(PolicyArn=arn)
        return True
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code")
        if code in ("NoSuchEntity", "NoSuchEntityException"):
            return False
        if code in ("AccessDenied", "AccessDeniedException"):
            raise PolicyError(
                f"cannot read managed policy {ref!r}: your profile may not call iam:GetPolicy (a PowerUserAccess "
                f"permission set cannot, nor an IAM user's session token without MFA). Use readonly, copy the "
                f"statements you need into an inline file, or have iam:GetPolicy and iam:GetPolicyVersion added"
            ) from e
        raise PolicyError(f"cannot resolve managed policy {ref!r}: iam:GetPolicy on {arn} failed ({code})") from e
    except BotoCoreError as e:
        raise PolicyError(f"cannot resolve managed policy {ref!r}: {e}") from e


# --- inline policies --------------------------------------------------------


def load_inline_file(path: Path) -> dict[str, Any]:
    """Parse and sanity-check a custom inline policy document."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise PolicyError(f"cannot read inline policy file {path}: {e}") from e
    except ValueError as e:
        raise PolicyError(f"inline policy file {path} is not valid JSON: {e}") from e
    validate_inline_document(document, str(path))
    return document


def validate_inline_document(document: Any, where: str) -> None:
    if not isinstance(document, dict) or "Statement" not in document:
        raise PolicyError(f"{where}: an IAM policy must be an object with 'Version' and 'Statement'")
    if document.get("Version") != "2012-10-17":
        raise PolicyError(f"{where}: 'Version' must be '2012-10-17'")
    statements = document["Statement"]
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list) or not statements:
        raise PolicyError(f"{where}: 'Statement' must be a non-empty list")
    for i, statement in enumerate(statements):
        if not isinstance(statement, dict) or statement.get("Effect") not in ("Allow", "Deny"):
            raise PolicyError(f"{where}: Statement[{i}] must have Effect Allow or Deny")
        if not ({"Action", "NotAction"} & set(statement)):
            raise PolicyError(f"{where}: Statement[{i}] needs Action or NotAction")
        if not ({"Resource", "NotResource"} & set(statement)):
            raise PolicyError(f"{where}: Statement[{i}] needs Resource or NotResource")
        if reserved_sid(statement.get("Sid")):
            raise PolicyError(f"{where}: Sid {statement.get('Sid')!r} is reserved for the tool's own deny statements")


def load_grants(path: Path) -> list[dict[str, Any]]:
    """
    The Allow statements persisted for a workspace by answering `A` to a
    permission request (`workspaces/<hash>/policies/<profile>.json`). A missing
    file means no grants; a present one must be a valid policy document.
    """
    if not path.exists():
        return []
    return _statements(load_inline_file(path))


def save_grant(path: Path, statements: list[dict[str, Any]]) -> None:
    """Append statements to the workspace's persistent grants file (created if needed)."""
    document = load_inline_file(path) if path.exists() else {"Version": "2012-10-17", "Statement": []}
    document["Statement"] = _statements(document) + statements
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except (OSError, NotImplementedError):
        pass
    atomic_write(path, json.dumps(document, indent=2) + "\n", 0o600)


def _statements(document: dict[str, Any]) -> list[dict[str, Any]]:
    statements = document["Statement"]
    return [statements] if isinstance(statements, dict) else list(statements)


def compose_inline(
    custom: Optional[dict[str, Any]] = None,
    grants: Optional[list[dict[str, Any]]] = None,
    named: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, list[str]]:
    """
    The session layer: the named policies' statements, the custom statements
    (if any) and the granted statements (if any), in that order. Returns the
    compact JSON and any size warnings.

    Raises:
        PolicyError: nothing in it, or more than one layer takes.
    """
    statements: list[dict[str, Any]] = [*(named or [])]
    if custom:
        statements.extend(_statements(custom))
    statements.extend(grants or [])
    if not statements:
        raise PolicyError("the session policy is empty: name a policy (readonly) or an inline file")
    statements.append(RESCOPE_DENY)
    document = _document(statements)

    warnings = []
    if len(document) > INLINE_POLICY_MAX_CHARS:
        parts = [(what, len(_document(found))) for what, found in (
            ("named policies", named), ("inline file", _statements(custom) if custom else []),
            ("granted statements", grants)) if found]
        raise PolicyError(
            f"the session policy is {len(document)} characters; GetScopedCredentials takes {INLINE_POLICY_MAX_CHARS} "
            f"({', '.join(f'{what} ~{size}' for what, size in parts)}). Name fewer or smaller policies (AWS's "
            f"ReadOnlyAccess and ViewOnlyAccess never fit: readonly and viewonly are Cactus's own), keep only the "
            f"statements you need in an inline file, or take back grants saved for this workspace (the Web UI's "
            f"Permissions page)"
        )
    if len(document) > INLINE_POLICY_WARN_CHARS:
        warnings.append(f"session policy is {len(document)}/{INLINE_POLICY_MAX_CHARS} characters")
    return document, warnings


@dataclass
class RoleInline:
    """A cactus role's inline session policy, and the denies that did not fit in it (as scoped layers)."""

    document: str
    warnings: list[str]
    layers: list[str]


def compose_role_inline(
    deny_statements: list[dict[str, Any]],
    custom: Optional[dict[str, Any]] = None,
    grants: Optional[list[dict[str, Any]]] = None,
) -> RoleInline:
    """
    A cactus role's inline session policy: the tool's denies, the inline
    file's statements and the grants. The named policies are not in it: they
    go by ARN. Only denies is fine: the named policies allow.

    When the denies do not fit beside the rest in AssumeRole's 2,048
    characters, they go in scoped layers (sts:GetScopedCredentials) on the
    role session's credentials instead, up to MAX_SCOPE_LAYERS, and the inline
    policy allows that call: the role's revocation, session name and source
    identity carry over to them, but the services that refuse scoped
    credentials (MemoryDB, Quick, CloudSearch...) are then out of reach.

    Raises:
        PolicyError: the inline file and grants alone are over 2,048
            characters, or the denies do not fit three layers.
    """
    own = [*(_statements(custom) if custom else []), *(grants or [])]
    document = _document([*deny_statements, *own, RESCOPE_DENY])
    layers: list[str] = []
    if len(document) > INLINE_POLICY_MAX_CHARS:
        document = _document([*own, CEILING_SCOPE_ALLOW])
        if len(document) > INLINE_POLICY_MAX_CHARS:
            parts = [(what, len(_document(found))) for what, found in (
                ("inline file", _statements(custom) if custom else []), ("granted statements", grants)) if found]
            raise PolicyError(
                f"the inline session policy is {len(document)} characters; AssumeRole takes {INLINE_POLICY_MAX_CHARS} "
                f"({', '.join(f'{what} ~{size}' for what, size in parts)}). On a cactus role, name managed policies "
                f"instead (they go by ARN and cost no characters), keep only the statements you need in the inline "
                f"file, or take back saved grants")
        layers = pack_layers(deny_statements, guards=MAX_SCOPE_LAYERS)
    warnings = []
    if len(document) > INLINE_POLICY_WARN_CHARS:
        warnings.append(f"inline session policy is {len(document)}/{INLINE_POLICY_MAX_CHARS} characters")
    if layers:
        warnings.append("the guards do not fit the role's inline policy: they are added as scoped layers on the role's "
                        "session; MemoryDB, AWS Quick and CloudSearch do not accept scoped credentials, so they are out "
                        "of reach this session")
    return RoleInline(document, warnings, layers)


def _size(statements: list[dict[str, Any]]) -> int:
    return len(_document(statements))


def patterns_overlap(a: str, b: str) -> bool:
    """
    Whether some action name matches both IAM action patterns (`*` any run of characters, `?` one;
    case-insensitive, as IAM compares actions): `ec2:*` and `ec2:Delete*` do, `s3:Get*` and `s3:Delete*` do
    not. Exact, not a heuristic: a search for one string both patterns accept.
    """
    a, b = a.lower(), b.lower()

    @functools.lru_cache(maxsize=None)
    def meet(i: int, j: int) -> bool:
        if i == len(a) and j == len(b):
            return True
        if i < len(a) and a[i] == "*":
            # The star matches nothing, or takes in the next character the other pattern produces.
            return meet(i + 1, j) or (j < len(b) and meet(i, j + 1))
        if j < len(b) and b[j] == "*":
            return meet(i, j + 1) or (i < len(a) and meet(i + 1, j))
        if i == len(a) or j == len(b):
            return False
        return (a[i] == b[j] or a[i] == "?" or b[j] == "?") and meet(i + 1, j + 1)

    return meet(0, 0)


def pattern_covers(wider: str, narrower: str) -> bool:
    """
    Whether every action `narrower` matches, `wider` matches too (case-insensitive). Sound, never more:
    a `*` in `narrower` is taken in only by a `*` of `wider`, so `ec2:*` covers `ec2:Describe*` and
    `ec2:Describe*` covers `ec2:DescribeVpcs`, never the other way round.
    """
    q, p = wider.lower(), narrower.lower()

    @functools.lru_cache(maxsize=None)
    def match(i: int, j: int) -> bool:
        if i == len(q):
            return j == len(p)
        if q[i] == "*":
            return match(i + 1, j) or (j < len(p) and match(i, j + 1))
        if j == len(p) or p[j] == "*" or (p[j] == "?" and q[i] != "?"):
            return False
        return (q[i] == "?" or q[i] == p[j]) and match(i + 1, j + 1)

    return match(0, 0)


def _actions_of(statement: dict[str, Any]) -> list[str]:
    action = statement.get("Action")
    return [action] if isinstance(action, str) else list(action or [])


def compact_named(statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    The named policies' statements as the session layer carries them, smaller and allowing the same:
    an action another of them allows on every resource unconditioned (`ec2:DescribeVpcs` beside
    readonly's `ec2:Describe*`) is left out, and statements alike but for their actions become one.
    Only among the named policies, which stay for the whole session: a grant that is taken back later
    must not take away what a named policy allowed. Statements with a Sid, NotAction or a Deny are kept
    as they are. Measured in November 2026: readonly with each policy the start form offers fits one
    layer this way (readonly with AWSLambda_FullAccess, 2,488 characters copied as they are, is 1,898).
    """
    broad = [(i, j, p) for i, s in enumerate(statements)
             if s.get("Effect") == "Allow" and "Action" in s and "Sid" not in s and not s.get("Condition")
             and s.get("Resource") in ("*", ["*"]) for j, p in enumerate(_actions_of(s))]

    def covered(i: int, j: int, p: str) -> bool:
        for i2, j2, q in broad:
            if (i2, j2) == (i, j) or not pattern_covers(q, p):
                continue
            # The same actions written twice (or alike): the first one stays.
            if not pattern_covers(p, q) or (i2, j2) < (i, j):
                return True
        return False

    kept: list[dict[str, Any]] = []
    for i, statement in enumerate(statements):
        if statement.get("Effect") != "Allow" or "Action" not in statement or "Sid" in statement:
            kept.append(statement)
            continue
        actions = [p for j, p in enumerate(_actions_of(statement)) if not covered(i, j, p)]
        if actions:
            kept.append({**statement, "Action": actions if len(actions) > 1 else actions[0]})
    merged: list[dict[str, Any]] = []
    alike: dict[str, int] = {}
    for statement in kept:
        if statement.get("Effect") != "Allow" or "Action" not in statement or "Sid" in statement:
            merged.append(statement)
            continue
        key = json.dumps({k: v for k, v in statement.items() if k != "Action"}, sort_keys=True)
        if key in alike:
            target = merged[alike[key]]
            target["Action"] = list(dict.fromkeys([*_actions_of(target), *_actions_of(statement)]))
        else:
            alike[key] = len(merged)
            merged.append(dict(statement))
    return merged


def fit_denies(deny_statements: list[dict[str, Any]], session: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    The tool's denies, without the actions the session layer's statements can never allow: layers
    intersect, so an action no Allow of the session layer matches is refused whatever the other layers
    say, and denying it again only takes room. A `readonly` session then carries none of the destructive
    guard's deletes, and the room they took is the grants'; a grant that allows them brings them back
    (every grant recomposes the layers), and is refused when they no longer fit.

    Kept whole: a session with a NotAction Allow (it allows nearly everything), and every deny written
    with NotAction (MCP only) or without an Action list. Matching is by pattern alone: the resources and
    conditions of the Allows are ignored, which can only keep more.
    """
    allows = [s for s in session if s.get("Effect") == "Allow"]
    if any("NotAction" in s or "Action" not in s for s in allows):
        return list(deny_statements)
    allowed = [p for s in allows for p in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])]
    if "*" in allowed:
        return list(deny_statements)
    fitted = []
    for statement in deny_statements:
        actions = statement.get("Action")
        if statement.get("Effect") != "Deny" or actions is None:
            fitted.append(statement)
            continue
        listed = [actions] if isinstance(actions, str) else list(actions)
        kept = [p for p in listed if any(patterns_overlap(p, q) for q in allowed)]
        if kept:
            fitted.append({**statement, "Action": kept if isinstance(actions, list) else kept[0]})
    return fitted


def pack_layers(deny_statements: list[dict[str, Any]], ceiling: Optional[list[dict[str, Any]]] = None,
                session: Optional[list[dict[str, Any]]] = None, guards: int = MAX_GUARD_LAYERS,
                rescope: bool = True) -> list[str]:
    """
    Every layer, in the order GetScopedCredentials is called with them: up to
    `guards` guard layers (`Allow *` with the tool's denies), then the session
    layer (`session`'s statements, then the re-scoping deny, last). Without a
    `session` (a cactus role's extra layers) the last guard layer takes the
    re-scoping deny.

    A deny in any layer denies for the whole session, so where each one goes
    changes nothing but the size: they are packed biggest first into the
    first layer with room, guard layers before the session layer, whose room
    is left to the grants as long as the guard layers hold the rest. With a
    `ceiling`, the first layer allows its statements instead of everything
    (and sts:GetScopedCredentials, which the host calls on that layer's
    credentials to add the next one): layers intersect, so no later grant
    goes past it. A guard layer left with nothing to deny is dropped.

    Raises:
        PolicyError: the denies do not fit, or one would refuse the call that
            adds the next layer.
    """
    first = [*ceiling, CEILING_SCOPE_ALLOW] if ceiling else [GUARD_ALLOW]
    if ceiling and guards < 1:
        raise PolicyError("the ceiling needs a layer of its own, and the host's credentials leave none (an AWS "
                          "Credential Daemon boundary takes one of STS's three): drop the ceiling, or the boundary")
    if ceiling and _size(first) > INLINE_POLICY_MAX_CHARS:
        raise PolicyError(f"the ceiling is {_size(first)} characters; a guard layer takes "
                          f"{INLINE_POLICY_MAX_CHARS}: name a smaller policy, or write a compact one as a file")
    # Each bin: its opening statements, the denies packed into it, its closing statements.
    bins: list[tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]] = [
        (first if i == 0 else [GUARD_ALLOW], [], []) for i in range(guards)]
    if session is not None:
        bins.append((list(session), [], [RESCOPE_DENY]))
    elif rescope:
        bins[-1][2].append(RESCOPE_DENY)
    for statement in deny_statements:
        # The next layer is added with sts:GetScopedCredentials on a layer's own credentials:
        # a deny that covers it (even a conditional one: the host's call carries no MCP or service
        # keys) leaves the session without credentials, with an AccessDenied that names nothing.
        if statement.get("Effect") == "Deny" and statement_matches(statement, SCOPE_ACTION):
            raise PolicyError(f"deny statement {statement.get('Sid')!r} covers {SCOPE_ACTION}, which Cactus calls on "
                              f"the guard layer's credentials to add the session layer: leave it out (NotAction)")
    queue = sorted(deny_statements, key=lambda s: _size([s]), reverse=True)
    while queue:
        statement = queue.pop(0)
        for head, packed, tail in bins:
            if _size([*head, *packed, statement, *tail]) <= INLINE_POLICY_MAX_CHARS:
                packed.append(statement)
                break
        else:
            # Denying A and B is denying A, then B: a statement no layer has room for is cut in two (the
            # second half without the Sid, which must be unique within a document), to fill the gaps.
            actions = statement.get("Action")
            if isinstance(actions, list) and len(actions) > 1:
                half = len(actions) // 2
                queue[:0] = [{**statement, "Action": actions[:half]},
                             {k: v for k, v in statement.items() if k != "Sid"} | {"Action": actions[half:]}]
                continue
            total = _size(deny_statements)
            raise PolicyError(
                f"the session's denies ({total} characters) do not fit the {len(bins)} policy layers of "
                f"{INLINE_POLICY_MAX_CHARS} characters STS allows beside the session policy: name a smaller session "
                f"policy, take back saved grants, or lower a guard (escalation_guard, egress.exfiltration_guard, "
                f"destructive_guard)")
    # The session layer (or, without one, the last guard layer) always stays; empty guard layers go.
    kept = [b for i, b in enumerate(bins) if b[1] or b[2] or (i == 0 and ceiling)]
    return [_document([*head, *packed, *tail]) for head, packed, tail in kept]


def guard_layers(deny_statements: list[dict[str, Any]], ceiling: Optional[list[dict[str, Any]]] = None) -> list[str]:
    """The guard layers alone, with no session layer to spill into (what the denies need on their own)."""
    return pack_layers(deny_statements, ceiling, rescope=False)


def fill_guard_room(deny_statements: list[dict[str, Any]], spare: list[dict[str, Any]],
                    ceiling: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    """
    `deny_statements` and as much of `spare` as the guard layers still hold: each spare statement with the
    longest run of its actions, in their order, that pack_layers places beside the rest without the session
    layer growing, so the room of the grants is never taken. Stops at the first one that does not fit whole
    (the order is the priority). Sized with every deny whole, before fit_denies cuts what the session layer
    cannot allow: a grant that brings those back finds them room. A guard's level or a ceiling changes what fits.
    """
    kept = list(deny_statements)

    def session_size(statements: list[dict[str, Any]]) -> Optional[int]:
        try:
            return len(pack_layers(statements, ceiling, [])[-1])
        except PolicyError:
            return None

    baseline = session_size(kept) if spare else None
    if baseline is None:
        return kept

    def fits(statements: list[dict[str, Any]]) -> bool:
        size = session_size(statements)
        return size is not None and size <= baseline
    for statement in spare:
        actions = _actions_of(statement)
        low, high = 0, len(actions)
        while low < high:
            middle = (low + high + 1) // 2
            if fits([*kept, {**statement, "Action": actions[:middle]}]):
                low = middle
            else:
                high = middle - 1
        if low:
            kept.append({**statement, "Action": actions[:low]})
        if low < len(actions):
            break
    return kept


# --- everything together ----------------------------------------------------


def resolve_policy(
    spec: PolicySpec, account_id: str, iam_client: Any, grants: Optional[list[dict[str, Any]]] = None,
    deny_statements: Optional[list[dict[str, Any]]] = None, role: bool = False,
    ceiling: Optional[list[dict[str, Any]]] = None,
) -> ResolvedPolicy:
    """
    `role`: for a cactus role's AssumeRole (role_policy) rather than GetScopedCredentials.
    `ceiling`: `ceiling:`'s statements (resolve_ceiling), the first guard layer's allow.

    Raises:
        PolicyError: a name cannot be resolved or read, the inline file is
            bad, a layer is too large, or nothing is allowed.
    """
    deny = list(deny_statements) if deny_statements is not None else list(DEFAULT_DENY_STATEMENTS)
    custom = load_inline_file(spec.inline_file) if spec.inline_file else None
    grants = list(grants or [])
    if role:
        policy = role_policy(spec, account_id, iam_client, custom, grants, deny)
        if ceiling:
            policy.warnings.append("ceiling: not applied on a cactus role, whose own policy is the ceiling")
        return policy
    managed_arns = resolve_managed(spec.managed, account_id, iam_client)
    named = compact_named(managed_statements(managed_arns, iam_client))
    if not any(s.get("Effect") == "Allow" for s in [*named, *(_statements(custom) if custom else []), *grants]):
        raise PolicyError("the session policy contains no Allow statement: nothing would be permitted")
    inline_document, warnings = compose_inline(custom, grants, named)
    policy = ResolvedPolicy(
        managed_arns=managed_arns,
        inline_document=inline_document,
        inline_file=str(spec.inline_file) if spec.inline_file else None,
        warnings=warnings,
        custom=custom,
        grants=grants,
        deny_statements=deny,
        managed_statements=named,
        ceiling=list(ceiling or []),
    )
    policy.layers()  # fails before anything is issued
    return policy


def resolve_ceiling(ref: str, account_id: str, iam_client: Optional[Any]) -> list[dict[str, Any]]:
    """
    `ceiling:`'s statements: a JSON policy file's, or a named policy's (as a session policy names it,
    `readonly` included). Their Sids are dropped.

    Raises:
        PolicyError: it cannot be read, or allows nothing.
    """
    if ref.endswith(".json"):
        statements = [{k: v for k, v in s.items() if k != "Sid"}
                      for s in _statements(load_inline_file(Path(ref).expanduser()))]
    else:
        statements = managed_statements(resolve_managed([ref], account_id, iam_client), iam_client)
    if not any(s.get("Effect") == "Allow" for s in statements):
        raise PolicyError(f"ceiling {ref!r} allows nothing")
    return statements


def role_policy(spec: PolicySpec, account_id: str, iam_client: Any, custom: Optional[dict[str, Any]],
                grants: list[dict[str, Any]], deny: list[dict[str, Any]]) -> ResolvedPolicy:
    """
    A cactus role's session policy: the named policies by ARN, the rest inline.
    Their statements are still read, for the checks alone (the escalation
    guard's offer, the requests' review): a profile that cannot read IAM gets
    a warning, not a refusal, since AssumeRole needs only the ARNs.
    """
    managed_arns = resolve_managed(spec.managed, account_id, iam_client, role=True)
    warnings: list[str] = []
    # Cactus's own stand in, for the checks, for the AWS policy the role gets in their place (ReadOnlyAccess
    # is too large to read for nothing; `unrestricted`'s Allow * is what AdministratorAccess holds).
    own = [s for a in managed_arns if a in ROLE_CACTUS_ARNS for s in CACTUS_POLICIES[ROLE_CACTUS_ARNS[a]][0]()]
    try:
        named = own + (managed_statements([a for a in managed_arns if a not in ROLE_CACTUS_ARNS], iam_client)
                       if iam_client is not None else [])
    except PolicyError as e:
        named = own
        warnings.append(f"the named policies cannot be read ({e}); the checks see only the inline policy")
    if not managed_arns and not any(s.get("Effect") == "Allow" for s in [*(_statements(custom) if custom else []), *grants]):
        raise PolicyError("the session policy contains no Allow statement: nothing would be permitted")
    inline = compose_role_inline(deny, custom, grants)
    return ResolvedPolicy(
        managed_arns=managed_arns, inline_document=inline.document,
        inline_file=str(spec.inline_file) if spec.inline_file else None, warnings=[*warnings, *inline.warnings],
        custom=custom, grants=grants, deny_statements=deny, managed_statements=named, role=True,
        role_layers=inline.layers,
    )


def describe_inline(policy: ResolvedPolicy) -> str:
    """The inline column of the policy table: the file, the granted statements, the guards."""
    parts = []
    if policy.inline_file:
        parts.append(policy.inline_file)
    if policy.grants:
        parts.append(f"{len(policy.grants)} granted statement(s)")
    level = guard_level(policy.deny_statements)
    if level != "off":
        parts.append(f"escalation guard {level}")
    exfiltration = exfiltration_level(policy.deny_statements)
    if exfiltration != EXFILTRATION_OFF:
        parts.append(f"exfiltration guard {exfiltration}")
    if any(s.get("Sid") == MCP_ONLY_SID for s in policy.deny_statements):
        parts.append("AWS through MCP only")
    destructive = destructive_level(policy.deny_statements)
    if destructive != DESTRUCTIVE_OFF:
        parts.append(f"deletion guard {destructive}")
    if policy.ceiling:
        parts.append("ceiling")
    if parts:
        return " + ".join(parts)
    if any(s.get("Sid") == ASSUME_ROLE_DENY_SID for s in policy.deny_statements):
        return "(always-on denies only)"
    return "-"


def escalation_actions(policy: ResolvedPolicy) -> list[str]:
    """
    The IAM escalation actions (escalation.ESCALATION_ACTIONS) the session
    layer allows. The user's own permissions are the ceiling, and they are
    not read here: a session policy that allows IAM escalation is taken to
    mean what it says.
    """
    documents = [json.loads(policy.inline_document)] if policy.inline_document else []
    if policy.role and policy.managed_statements:  # passed by ARN, not in the inline document
        documents.append({"Statement": policy.managed_statements})
    return broad_iam_actions(documents, ESCALATION_ACTIONS)


def _managed_document(iam_client: Any, arn: str) -> dict[str, Any]:
    version = iam_client.get_policy(PolicyArn=arn)["Policy"]["DefaultVersionId"]
    document = iam_client.get_policy_version(PolicyArn=arn, VersionId=version)["PolicyVersion"]["Document"]
    return json.loads(document) if isinstance(document, str) else document


def describe_managed(arn: str) -> str:
    """Short form for tables: `readonly` and AWS managed by name, everything else as the ARN."""
    if arn in CACTUS_POLICIES:
        return f"{arn} (cactus)"
    return arn[len(AWS_MANAGED_PREFIX):].split("/")[-1] if arn.startswith(AWS_MANAGED_PREFIX) else arn
