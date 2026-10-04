"""
The AWS spend of a session, priced on the host from what CloudTrail shows
(budget.py; docs/reports.md#session-budget).

For the resources agents start most, the cost does not need a model: the
CloudTrail event says what was created (an instance type, a volume size, a
database class), the AWS Price List says what it costs per hour in that
region, and the stop, terminate or delete event says when it ended. So:

- `extract` turns a CloudTrail event into resource changes (start, stop,
  resume) with what prices them. It runs in report.normalise_event, on the
  full event, before its parameters are clipped for the model.
- `PriceBook` finds the on-demand price of a resource, deterministically:
  the AWS Price List Query API (`pricing:GetProducts`) on a host profile that
  may call it (`budget.pricing_profile`, else the session's own profiles in
  turn); without one, for EC2 instances only, the public price data the AWS
  pricing pages load (no credentials; not a documented API, the same list
  prices). Prices are cached under ~/.cactus for a week.
- `Ledger` keeps what runs, by resource id, and integrates its hourly price
  from the event's time to its end (or now).

What this does not price goes to live monitoring's model as before, which
also checks what the host priced (monitor.py). Commitments and subscriptions
known to be expensive (reservations, Savings Plans, Shield Advanced, a domain,
provisioned model throughput...) are flagged on their own (`costly_calls`),
whatever the budget: they are spent the moment they are made.

Everything here reads the event as data: ids and types are strings the agent
chose, so they are only compared and used as Price List filter values, never
as paths or commands.
"""

import json
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

HOURS_PER_MONTH = 730  # how AWS turns a monthly price into an hourly one
CACHE_FILE = "pricing-cache.json"
CACHE_DAYS = 7
MISS_CACHE_HOURS = 24
MAX_ID_CHARS = 300
MAX_COUNT = 1000
PRICING_REGION = "us-east-1"  # a Price List Query API endpoint
PUBLIC_EC2_URL = ("https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/"
                  "ec2-ondemand-without-sec-sel/{location}/Linux/index.json")
HTTP_TIMEOUT = 20
# GetProducts pages of 100 products: the filters are narrow enough to need one or two.
MAX_PAGES = 10
MAX_PUBLIC_BYTES = 16 * 1024 * 1024

SOURCE_API = "AWS Price List API"
SOURCE_PUBLIC = "AWS pricing page data"

# The public data names regions as the pricing pages do.
LOCATIONS = {
    "us-east-1": "US East (N. Virginia)", "us-east-2": "US East (Ohio)", "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)", "ca-central-1": "Canada (Central)", "ca-west-1": "Canada West (Calgary)",
    "sa-east-1": "South America (Sao Paulo)", "eu-west-1": "EU (Ireland)", "eu-west-2": "EU (London)",
    "eu-west-3": "EU (Paris)", "eu-central-1": "EU (Frankfurt)", "eu-central-2": "EU (Zurich)",
    "eu-north-1": "EU (Stockholm)", "eu-south-1": "EU (Milan)", "eu-south-2": "EU (Spain)",
    "ap-northeast-1": "Asia Pacific (Tokyo)", "ap-northeast-2": "Asia Pacific (Seoul)",
    "ap-northeast-3": "Asia Pacific (Osaka)", "ap-southeast-1": "Asia Pacific (Singapore)",
    "ap-southeast-2": "Asia Pacific (Sydney)", "ap-southeast-3": "Asia Pacific (Jakarta)",
    "ap-south-1": "Asia Pacific (Mumbai)", "ap-east-1": "Asia Pacific (Hong Kong)",
    "me-central-1": "Middle East (UAE)", "me-south-1": "Middle East (Bahrain)", "af-south-1": "Africa (Cape Town)",
    "il-central-1": "Israel (Tel Aviv)",
}


# --- reading events -----------------------------------------------------------


def _find(obj: Any, key: str, depth: int = 0) -> Any:
    """The first value of `key` (any case) anywhere in `obj`: CloudTrail wraps some calls' fields."""
    if depth > 8:
        return None
    wanted = key.lower()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() == wanted:
                return v
        for v in obj.values():
            found = _find(v, key, depth + 1)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj[:MAX_COUNT]:
            found = _find(v, key, depth + 1)
            if found is not None:
                return found
    return None


def _find_all(obj: Any, key: str, depth: int = 0) -> list[Any]:
    if depth > 8:
        return []
    wanted, found = key.lower(), []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() == wanted:
                found += v if isinstance(v, list) else [v]
            else:
                found += _find_all(v, key, depth + 1)
    elif isinstance(obj, list):
        for v in obj[:MAX_COUNT]:
            found += _find_all(v, key, depth + 1)
    return found


def _text(value: Any) -> Optional[str]:
    if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
        return str(value).strip()[:MAX_ID_CHARS]
    return None


def _count(value: Any, default: int = 1) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, min(MAX_COUNT, number))


def _items(obj: Any) -> list[dict[str, Any]]:
    """An EC2 `{"items": [...]}` set (or a plain list) as its dicts."""
    if isinstance(obj, dict):
        obj = obj.get("items", obj.get("item", []))
    return [i for i in obj if isinstance(i, dict)] if isinstance(obj, list) else []


def _ids(obj: Any, key: str) -> list[str]:
    return [t for t in (_text(v) for v in _find_all(obj, key)) if t]


def _start(kind: str, resource: Optional[str], **spec: Any) -> list[dict[str, Any]]:
    return [{"action": "start", "kind": kind, "id": resource, "spec": spec}] if resource else []


def _end(kind: str, ids: Sequence[str], action: str = "stop") -> list[dict[str, Any]]:
    return [{"action": action, "kind": kind, "id": i, "spec": {}} for i in ids]


def _run_instances(p: Any, r: Any) -> list[dict[str, Any]]:
    fallback = _text(_find(p, "instanceType"))
    out = []
    for item in _items(_find(r, "instancesSet")):
        out += _start("ec2", _text(item.get("instanceId")), type=_text(item.get("instanceType")) or fallback)
    return out


def _db_instance(p: Any, r: Any) -> list[dict[str, Any]]:
    engine = (_text(_find(p, "engine")) or "").lower()
    kind = "docdb" if engine == "docdb" else "neptune" if engine == "neptune" else "rds"
    out = _start(kind, _text(_find(p, "dBInstanceIdentifier")), type=_text(_find(p, "dBInstanceClass")),
                 engine=engine, multi_az=_find(p, "multiAZ") is True)
    storage = _count(_find(p, "allocatedStorage"), 0)
    if kind == "rds" and storage and not engine.startswith("aurora"):
        out += _start("rds-storage", _text(_find(p, "dBInstanceIdentifier")), gb=storage, engine=engine,
                      volume=(_text(_find(p, "storageType")) or "gp2").lower(), multi_az=_find(p, "multiAZ") is True)
    return out


def _db_end(action: str, storage: bool = False) -> Callable[[Any, Any], list[dict[str, Any]]]:
    """A stopped database keeps paying for its storage; only a deleted one stops that too."""
    def end(p: Any, _r: Any) -> list[dict[str, Any]]:
        ids = _ids(p, "dBInstanceIdentifier")
        kinds = ("rds", "docdb", "neptune") + (("rds-storage",) if storage else ())
        return [c for kind in kinds for c in _end(kind, ids, action)]
    return end


def _secret_name(value: Any) -> list[str]:
    """DeleteSecret names a secret by name or ARN (`...:secret:NAME-AbCdEf`); the ledger knows the name."""
    text = _text(value)
    if not text:
        return []
    if text.startswith("arn:") and ":secret:" in text:
        text = text.split(":secret:", 1)[1].rsplit("-", 1)[0]
    return [text]


def _replication_group(p: Any, _r: Any) -> list[dict[str, Any]]:
    count = _count(_find(p, "numCacheClusters"), 0) or \
        _count(_find(p, "numNodeGroups")) * (_count(_find(p, "replicasPerNodeGroup"), 0) + 1)
    return _start("elasticache", _text(_find(p, "replicationGroupId")), type=_text(_find(p, "cacheNodeType")),
                  engine=(_text(_find(p, "engine")) or "redis").lower(), count=count)


def _opensearch_domain(p: Any, _r: Any) -> list[dict[str, Any]]:
    domain = _text(_find(p, "domainName"))
    config = _find(p, "clusterConfig") or _find(p, "elasticsearchClusterConfig") or {}
    out = _start("opensearch", domain, type=_text(_find(config, "instanceType")),
                 count=_count(_find(config, "instanceCount")))
    if domain and _find(config, "dedicatedMasterEnabled") is True:
        out += _start("opensearch", f"{domain}#master", type=_text(_find(config, "dedicatedMasterType")),
                      count=_count(_find(config, "dedicatedMasterCount"), 3))
    return out


def _vpc_endpoint(p: Any, r: Any) -> list[dict[str, Any]]:
    kind = (_text(_find(p, "vpcEndpointType")) or "Gateway").lower()
    if kind not in ("interface", "gatewayloadbalancer"):
        return []  # gateway endpoints (S3, DynamoDB) cost nothing per hour
    return _start("vpc-endpoint", _text(_find(r, "vpcEndpointId")), count=len(_ids(p, "subnetId")) or 1)


def _load_balancer(p: Any, r: Any) -> list[dict[str, Any]]:
    arn = _text(_find(r, "loadBalancerArn"))
    return _start("elb", arn or _text(_find(p, "loadBalancerName")),
                  type=(_text(_find(p, "type")) or ("application" if arn else "classic")).lower())


def _hosted_zone(value: Any) -> Optional[str]:
    text = _text(value)
    return text.rsplit("/", 1)[-1] if text else None


# (eventSource, eventName) -> the resource changes of one successful call.
RULES: dict[tuple[str, str], Callable[[Any, Any], list[dict[str, Any]]]] = {
    ("ec2.amazonaws.com", "RunInstances"): _run_instances,
    ("ec2.amazonaws.com", "StartInstances"): lambda p, r: _end("ec2", _ids(p, "instanceId"), "resume"),
    ("ec2.amazonaws.com", "StopInstances"): lambda p, r: _end("ec2", _ids(p, "instanceId")),
    ("ec2.amazonaws.com", "TerminateInstances"): lambda p, r: _end("ec2", _ids(p, "instanceId")),
    ("ec2.amazonaws.com", "CreateVolume"): lambda p, r: _start(
        "ebs", _text(_find(r, "volumeId")), gb=_count(_find(r, "size") or _find(p, "size"), 0),
        volume=(_text(_find(p, "volumeType")) or "gp2").lower()),
    ("ec2.amazonaws.com", "DeleteVolume"): lambda p, r: _end("ebs", _ids(p, "volumeId")),
    ("ec2.amazonaws.com", "CreateNatGateway"): lambda p, r: _start("nat", _text(_find(r, "natGatewayId"))),
    ("ec2.amazonaws.com", "DeleteNatGateway"): lambda p, r: _end("nat", _ids(p, "natGatewayId")),
    ("ec2.amazonaws.com", "AllocateAddress"): lambda p, r: _start("ipv4", _text(_find(r, "allocationId"))),
    ("ec2.amazonaws.com", "ReleaseAddress"): lambda p, r: _end("ipv4", _ids(p, "allocationId")),
    ("ec2.amazonaws.com", "CreateVpcEndpoint"): _vpc_endpoint,
    ("ec2.amazonaws.com", "DeleteVpcEndpoints"): lambda p, r: _end("vpc-endpoint", _ids(p, "vpcEndpointId")),
    ("elasticloadbalancing.amazonaws.com", "CreateLoadBalancer"): _load_balancer,
    ("elasticloadbalancing.amazonaws.com", "DeleteLoadBalancer"): lambda p, r: _end(
        "elb", _ids(p, "loadBalancerArn") or _ids(p, "loadBalancerName")),
    ("rds.amazonaws.com", "CreateDBInstance"): _db_instance,
    ("rds.amazonaws.com", "DeleteDBInstance"): _db_end("stop", storage=True),
    ("rds.amazonaws.com", "StopDBInstance"): _db_end("stop"),
    ("rds.amazonaws.com", "StartDBInstance"): _db_end("resume"),
    ("elasticache.amazonaws.com", "CreateCacheCluster"): lambda p, r: _start(
        "elasticache", _text(_find(p, "cacheClusterId")), type=_text(_find(p, "cacheNodeType")),
        engine=(_text(_find(p, "engine")) or "redis").lower(), count=_count(_find(p, "numCacheNodes"))),
    ("elasticache.amazonaws.com", "CreateReplicationGroup"): _replication_group,
    ("elasticache.amazonaws.com", "DeleteCacheCluster"): lambda p, r: _end("elasticache", _ids(p, "cacheClusterId")),
    ("elasticache.amazonaws.com", "DeleteReplicationGroup"): lambda p, r: _end(
        "elasticache", _ids(p, "replicationGroupId")),
    ("eks.amazonaws.com", "CreateCluster"): lambda p, r: _start("eks", _text(_find(p, "name"))),
    ("eks.amazonaws.com", "DeleteCluster"): lambda p, r: _end("eks", _ids(p, "name")),
    ("es.amazonaws.com", "CreateDomain"): _opensearch_domain,
    ("es.amazonaws.com", "CreateElasticsearchDomain"): _opensearch_domain,
    ("es.amazonaws.com", "DeleteDomain"): lambda p, r: [
        c for d in _ids(p, "domainName") for c in _end("opensearch", [d, f"{d}#master"])],
    ("es.amazonaws.com", "DeleteElasticsearchDomain"): lambda p, r: [
        c for d in _ids(p, "domainName") for c in _end("opensearch", [d, f"{d}#master"])],
    ("redshift.amazonaws.com", "CreateCluster"): lambda p, r: _start(
        "redshift", _text(_find(p, "clusterIdentifier")), type=_text(_find(p, "nodeType")),
        count=_count(_find(p, "numberOfNodes"))),
    ("redshift.amazonaws.com", "DeleteCluster"): lambda p, r: _end("redshift", _ids(p, "clusterIdentifier")),
    ("redshift.amazonaws.com", "PauseCluster"): lambda p, r: _end("redshift", _ids(p, "clusterIdentifier")),
    ("redshift.amazonaws.com", "ResumeCluster"): lambda p, r: _end("redshift", _ids(p, "clusterIdentifier"), "resume"),
    ("kms.amazonaws.com", "CreateKey"): lambda p, r: _start("kms", _text(_find(r, "keyId"))),
    ("kms.amazonaws.com", "ScheduleKeyDeletion"): lambda p, r: _end("kms", _ids(p, "keyId")),
    ("secretsmanager.amazonaws.com", "CreateSecret"): lambda p, r: _start("secret", _text(_find(p, "name"))),
    ("secretsmanager.amazonaws.com", "DeleteSecret"): lambda p, r: _end("secret", _secret_name(_find(p, "secretId"))),
    ("route53.amazonaws.com", "CreateHostedZone"): lambda p, r: _start(
        "hosted-zone", _hosted_zone(_find(_find(r, "hostedZone"), "id"))),
    ("route53.amazonaws.com", "DeleteHostedZone"): lambda p, r: _end(
        "hosted-zone", [z for z in (_hosted_zone(_find(p, "id")),) if z]),
}


def extract(source: str, name: str, params: Any, response: Any, error_code: str = "") -> list[dict[str, Any]]:
    """The resource changes a successful CloudTrail event makes; [] for any other."""
    rule = RULES.get((source, name))
    if rule is None or error_code:
        return []
    try:
        return rule(params or {}, response or {})
    except (AttributeError, TypeError, ValueError):  # an event of an unexpected shape prices nothing
        return []


# --- commitments ------------------------------------------------------------

# Calls that spend a lot the moment they succeed, or start a charge that is
# hard to stop: flagged on their own, whatever the budget. (source, name) ->
# (severity, what it commits to). "high": a commitment (paid upfront, for a
# term, or not refundable); "medium": a service billed by volume from then on.
COSTLY_CALLS: dict[tuple[str, str], tuple[str, str]] = {
    ("shield.amazonaws.com", "CreateSubscription"):
        ("high", "Shield Advanced subscription: a monthly fee of thousands of dollars, with a one-year commitment"),
    ("savingsplans.amazonaws.com", "CreateSavingsPlan"):
        ("high", "Savings Plan purchase: an hourly commitment for one or three years"),
    ("ec2.amazonaws.com", "PurchaseReservedInstancesOffering"):
        ("high", "EC2 Reserved Instances purchase: a one- or three-year term"),
    ("ec2.amazonaws.com", "PurchaseHostReservation"): ("high", "Dedicated Host reservation: a one- or three-year term"),
    ("ec2.amazonaws.com", "AllocateHosts"): ("high", "Dedicated Host: billed per host-hour while allocated, used or not"),
    ("ec2.amazonaws.com", "PurchaseCapacityBlock"): ("high", "EC2 Capacity Block purchase: paid upfront"),
    ("ec2.amazonaws.com", "CreateCapacityReservation"):
        ("medium", "EC2 Capacity Reservation: billed at the instance price whether instances run in it or not"),
    ("rds.amazonaws.com", "PurchaseReservedDBInstancesOffering"): ("high", "RDS reserved instance purchase"),
    ("elasticache.amazonaws.com", "PurchaseReservedCacheNodesOffering"): ("high", "ElastiCache reserved node purchase"),
    ("redshift.amazonaws.com", "PurchaseReservedNodeOffering"): ("high", "Redshift reserved node purchase"),
    ("es.amazonaws.com", "PurchaseReservedInstanceOffering"): ("high", "OpenSearch reserved instance purchase"),
    ("memorydb.amazonaws.com", "PurchaseReservedNodesOffering"): ("high", "MemoryDB reserved node purchase"),
    ("dynamodb.amazonaws.com", "PurchaseReservedCapacityOfferings"): ("high", "DynamoDB reserved capacity purchase"),
    ("route53domains.amazonaws.com", "RegisterDomain"): ("high", "domain registration: a yearly fee, not refundable"),
    ("route53domains.amazonaws.com", "TransferDomain"): ("high", "domain transfer: a yearly fee, not refundable"),
    ("route53domains.amazonaws.com", "RenewDomain"): ("high", "domain renewal: a yearly fee, not refundable"),
    ("bedrock.amazonaws.com", "CreateProvisionedModelThroughput"):
        ("high", "Bedrock Provisioned Throughput: billed per model unit-hour, often with a term"),
    ("outposts.amazonaws.com", "CreateOrder"): ("high", "Outposts order: hardware on a three-year term"),
    ("snowball.amazonaws.com", "CreateJob"): ("high", "Snow Family job: a device fee plus per-day charges"),
    ("directconnect.amazonaws.com", "CreateConnection"): ("high", "Direct Connect connection: port-hours from then on"),
    ("directconnect.amazonaws.com", "CreateInterconnect"): ("high", "Direct Connect interconnect: port-hours"),
    ("quicksight.amazonaws.com", "CreateAccountSubscription"):
        ("high", "QuickSight account subscription: per-user monthly fees"),
    ("kendra.amazonaws.com", "CreateIndex"): ("medium", "Kendra index: a high hourly price while it exists"),
    ("sagemaker.amazonaws.com", "CreateEndpoint"): ("medium", "SageMaker endpoint: instance-hours while it exists"),
    ("guardduty.amazonaws.com", "CreateDetector"): ("medium", "GuardDuty enabled: billed by the volume it analyses"),
    ("macie2.amazonaws.com", "EnableMacie"): ("medium", "Macie enabled: billed per bucket and per GB inspected"),
    ("securityhub.amazonaws.com", "EnableSecurityHub"): ("medium", "Security Hub enabled: billed per check"),
    ("inspector2.amazonaws.com", "Enable"): ("medium", "Inspector enabled: billed per resource scanned"),
    ("detective.amazonaws.com", "CreateGraph"): ("medium", "Detective enabled: billed by the volume it ingests"),
    ("config.amazonaws.com", "PutConfigurationRecorder"): ("medium", "AWS Config recorder: billed per item recorded"),
    ("cloudtrail.amazonaws.com", "CreateEventDataStore"):
        ("medium", "CloudTrail Lake event data store: billed per GB ingested and retained"),
    ("globalaccelerator.amazonaws.com", "CreateAccelerator"): ("medium", "Global Accelerator: a fixed hourly fee"),
    ("workspaces.amazonaws.com", "CreateWorkspaces"): ("medium", "WorkSpaces: monthly or hourly per desktop"),
    ("fsx.amazonaws.com", "CreateFileSystem"): ("medium", "FSx file system: billed per GB and throughput provisioned"),
    ("transfer.amazonaws.com", "CreateServer"): ("medium", "Transfer Family server: an hourly fee per protocol"),
}


def costly_calls(events: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """The successful calls of COSTLY_CALLS among `events` (normalised), for the deterministic findings."""
    found = []
    for event in events:
        entry = COSTLY_CALLS.get((str(event.get("source")), str(event.get("name"))))
        if entry and not event.get("error_code"):
            found.append({"severity": entry[0], "call": f"{event.get('source', '').split('.')[0]}:{event.get('name')}",
                          "what": entry[1], "time": str(event.get("time", "")), "region": str(event.get("region", ""))})
    return found


# --- prices -----------------------------------------------------------------


@dataclass(frozen=True)
class Price:
    usd_per_hour: float
    source: str
    detail: str = ""


def _suffix(usagetype: Any, wanted: str) -> bool:
    """`EU-BoxUsage:t3.micro` and `BoxUsage:t3.micro` (us-east-1 has no prefix) both end with it."""
    text = str(usagetype or "")
    return text == wanted or text.endswith("-" + wanted)


def _contains(usagetype: Any, *parts: str) -> bool:
    return all(p in str(usagetype or "") for p in parts)


RDS_ENGINES = {"mysql": "MySQL", "postgres": "PostgreSQL", "mariadb": "MariaDB", "aurora-mysql": "Aurora MySQL",
               "aurora-postgresql": "Aurora PostgreSQL", "aurora": "Aurora MySQL"}
RDS_VOLUMES = {"gp2": "General Purpose (SSD)", "gp3": "General Purpose-GP3", "io1": "Provisioned IOPS",
               "io2": "Provisioned IOPS-IO2", "standard": "Magnetic"}
CACHE_ENGINES = {"redis": "Redis", "valkey": "Valkey", "memcached": "Memcached"}
LB_FAMILIES = {"application": "Load Balancer-Application", "network": "Load Balancer-Network",
               "gateway": "Load Balancer-Gateway", "classic": "Load Balancer"}


@dataclass(frozen=True)
class Query:
    """What to ask the Price List for one resource, and how to pick among the products it returns."""

    service: str
    filters: tuple[tuple[str, str], ...]
    pick: Callable[[dict[str, Any]], bool]
    per: str = "hour"  # "hour", "month" (a monthly fee) or "gb-month"
    quantity: float = 1.0
    label: str = ""


def query_for(kind: str, spec: dict[str, Any], region: str) -> Optional[Query]:
    """The Price List query of a resource change's spec; None for what this does not price."""
    type_ = spec.get("type")
    count = float(spec.get("count", 1) or 0)
    base = (("regionCode", region),)
    if kind == "ec2" and type_:
        return Query("AmazonEC2", base + (("instanceType", type_), ("operatingSystem", "Linux"), ("tenancy", "Shared"),
                                          ("preInstalledSw", "NA"), ("capacitystatus", "Used")),
                     lambda a: _contains(a.get("usagetype"), "BoxUsage:"), label=f"EC2 {type_} (Linux)")
    if kind == "ebs" and spec.get("gb"):
        return Query("AmazonEC2", base + (("productFamily", "Storage"), ("volumeApiName", spec["volume"])),
                     lambda a: _contains(a.get("usagetype"), "EBS:VolumeUsage"), per="gb-month",
                     quantity=float(spec["gb"]), label=f"EBS {spec['volume']} {spec['gb']} GB")
    if kind == "nat":
        return Query("AmazonEC2", base + (("productFamily", "NAT Gateway"),),
                     lambda a: a.get("operation") == "NatGateway" and _suffix(a.get("usagetype"), "NatGateway-Hours"),
                     label="NAT gateway")
    if kind == "ipv4":
        return Query("AmazonVPC", base + (("group", "VPCPublicIPv4Address"),),
                     lambda a: _suffix(a.get("usagetype"), "PublicIPv4:InUseAddress"), label="public IPv4 address")
    if kind == "vpc-endpoint":
        return Query("AmazonVPC", base + (("productFamily", "VpcEndpoint"),),
                     lambda a: _suffix(a.get("usagetype"), "VpcEndpoint-Hours"), quantity=count,
                     label=f"interface VPC endpoint x{int(count)} AZ")
    if kind == "elb" and type_ in LB_FAMILIES:
        return Query("AWSELB", base + (("productFamily", LB_FAMILIES[type_]),),
                     lambda a: _suffix(a.get("usagetype"), "LoadBalancerUsage") and a.get("locationType") != "AWS Outposts",
                     label=f"{type_} load balancer (hourly fee only, not LCUs)")
    if kind == "rds" and type_ and spec.get("engine") in RDS_ENGINES:
        engine = RDS_ENGINES[spec["engine"]]
        multi = spec.get("multi_az") and not engine.startswith("Aurora")
        usage = "Multi-AZUsage:" if multi else "InstanceUsage:"
        return Query("AmazonRDS", base + (("productFamily", "Database Instance"), ("instanceType", type_),
                                          ("databaseEngine", engine),
                                          ("deploymentOption", "Multi-AZ" if multi else "Single-AZ")),
                     lambda a: _contains(a.get("usagetype"), usage) and "IOOptimized" not in str(a.get("usagetype")),
                     label=f"RDS {engine} {type_}{' Multi-AZ' if multi else ''}")
    if kind == "rds-storage" and spec.get("volume") in RDS_VOLUMES and spec.get("engine") in RDS_ENGINES:
        engine = RDS_ENGINES[spec["engine"]]
        return Query("AmazonRDS", base + (("productFamily", "Database Storage"), ("volumeType", RDS_VOLUMES[spec["volume"]]),
                                          ("deploymentOption", "Multi-AZ" if spec.get("multi_az") else "Single-AZ")),
                     lambda a: a.get("databaseEngine") in (engine, "Any"), per="gb-month", quantity=float(spec["gb"]),
                     label=f"RDS storage {spec['volume']} {spec['gb']} GB")
    if kind in ("docdb", "neptune") and type_:
        return Query("AmazonDocDB" if kind == "docdb" else "AmazonNeptune",
                     base + (("productFamily", "Database Instance"), ("instanceType", type_)),
                     lambda a: _contains(a.get("usagetype"), "InstanceUsage:") and "IOOptimized" not in str(a.get("usagetype")),
                     label=f"{'DocumentDB' if kind == 'docdb' else 'Neptune'} {type_}")
    if kind == "elasticache" and type_ and spec.get("engine") in CACHE_ENGINES:
        return Query("AmazonElastiCache", base + (("productFamily", "Cache Instance"), ("instanceType", type_),
                                                  ("cacheEngine", CACHE_ENGINES[spec["engine"]])),
                     lambda a: _suffix(a.get("usagetype"), f"NodeUsage:{type_}"), quantity=count,
                     label=f"ElastiCache {type_} x{int(count)}")
    if kind == "eks":
        return Query("AmazonEKS", base + (("operation", "CreateOperation"),),
                     lambda a: _suffix(a.get("usagetype"), "AmazonEKS-Hours:perCluster"),
                     label="EKS cluster (control plane only)")
    if kind == "opensearch" and type_:
        return Query("AmazonES", base + (("productFamily", "Amazon OpenSearch Service Instance"), ("instanceType", type_)),
                     lambda a: _contains(a.get("usagetype"), "ESInstance:"), quantity=count,
                     label=f"OpenSearch {type_} x{int(count)}")
    if kind == "redshift" and type_:
        return Query("AmazonRedshift", base + (("productFamily", "Compute Instance"), ("instanceType", type_)),
                     lambda a: _contains(a.get("usagetype"), "Node:"), quantity=count, label=f"Redshift {type_} x{int(count)}")
    if kind == "kms":
        return Query("awskms", base + (("productFamily", "Encryption Key"),), lambda a: True, per="month",
                     label="KMS key")
    if kind == "secret":
        return Query("AWSSecretsManager", base + (("productFamily", "Secret"),), lambda a: True, per="month",
                     label="Secrets Manager secret")
    if kind == "hosted-zone":
        return Query("AmazonRoute53", (("productFamily", "DNS Zone"),),
                     lambda a: str(a.get("usagetype")) == "HostedZone", per="month", label="Route 53 hosted zone")
    return None


def on_demand_price(products: Sequence[Any], pick: Callable[[dict[str, Any]], bool]) -> Optional[tuple[float, str, str]]:
    """
    (USD per unit, unit, description) of the first product `pick` accepts,
    from its OnDemand terms: the first tier (a Reserved price is never taken).
    `products` are GetProducts' PriceList entries (JSON strings or objects).
    """
    for entry in products:
        product = json.loads(entry) if isinstance(entry, str) else entry
        if not isinstance(product, dict):
            continue
        attributes = {**(product.get("product", {}).get("attributes") or {}),
                      "productFamily": product.get("product", {}).get("productFamily")}
        if not pick(attributes):
            continue
        for term in (product.get("terms", {}).get("OnDemand") or {}).values():
            dimensions = sorted((term.get("priceDimensions") or {}).values(),
                                key=lambda d: float(d.get("beginRange", 0) or 0))
            for dimension in dimensions:
                usd = dimension.get("pricePerUnit", {}).get("USD")
                try:
                    return float(usd), str(dimension.get("unit", "")), str(dimension.get("description", ""))[:200]
                except (TypeError, ValueError):
                    continue
    return None


def hourly(value: float, per: str, quantity: float) -> float:
    return value * quantity / (HOURS_PER_MONTH if per in ("month", "gb-month") else 1)


class PriceBook:
    """
    On-demand prices of resources, from the Price List Query API when a host
    profile may call it, else the public pricing data (EC2 instances only);
    cached on disk. Never raises: a price not found is None, and the model
    estimates that resource instead.
    """

    def __init__(self, profiles: Sequence[str], cache_dir: Path,
                 client_factory: Optional[Callable[[str], Any]] = None,
                 fetch: Optional[Callable[[str], bytes]] = None, now: Callable[[], float] = time.time):
        self.profiles = [p for p in dict.fromkeys(profiles) if p]
        self.cache_path = cache_dir / CACHE_FILE
        self.client_factory = client_factory or _pricing_client
        self.fetch = fetch or _fetch
        self.now = now
        self._client: Any = None
        self._no_api = not self.profiles  # set once no profile may call the API
        self.notes: list[str] = []
        self._lock = threading.Lock()
        self._cache = self._load()
        self._public: dict[str, dict[str, float]] = {}

    # --- cache
    def _load(self) -> dict[str, Any]:
        try:
            if self.cache_path.is_file() and not self.cache_path.is_symlink():
                data = json.loads(self.cache_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            pass
        return {}

    def _save(self) -> None:
        from .credentials import atomic_write

        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.cache_path, json.dumps(self._cache), 0o600)
        except OSError:
            pass

    # --- lookup
    def price(self, kind: str, spec: dict[str, Any], region: str) -> Optional[Price]:
        query = query_for(kind, spec, region)
        if query is None or not region or region.startswith(("cn-", "us-gov-")):
            return None
        key = json.dumps([query.service, query.filters, query.per, kind], sort_keys=True)
        with self._lock:
            cached = self._cache.get(key)
            if isinstance(cached, dict) and self.now() - cached.get("at", 0) < (
                    CACHE_DAYS * 86400 if cached.get("usd") is not None else MISS_CACHE_HOURS * 3600):
                found = (cached["usd"], cached.get("source", ""), cached.get("detail", "")) \
                    if cached.get("usd") is not None else None
            else:
                found = self._lookup(query, kind, spec, region)
                self._cache[key] = {"at": self.now(), "usd": found[0] if found else None,
                                    "source": found[1] if found else "", "detail": found[2] if found else ""}
                self._save()
        if found is None:
            return None
        return Price(hourly(found[0], query.per, query.quantity), found[1], f"{query.label}: {found[2]}".strip(": "))

    def _lookup(self, query: Query, kind: str, spec: dict[str, Any], region: str) -> Optional[tuple[float, str, str]]:
        found = self._from_api(query)
        if found is None and kind == "ec2":
            found = self._from_public(spec.get("type"), region)
        return found

    def _from_api(self, query: Query) -> Optional[tuple[float, str, str]]:
        client = self._api_client()
        if client is None:
            return None
        filters = [{"Type": "TERM_MATCH", "Field": f, "Value": v} for f, v in query.filters]
        products: list[Any] = []
        token = None
        try:
            for _page in range(MAX_PAGES):
                kwargs = {"ServiceCode": query.service, "Filters": filters, "MaxResults": 100}
                if token:
                    kwargs["NextToken"] = token
                response = client.get_products(**kwargs)
                products += response.get("PriceList") or []
                token = response.get("NextToken")
                if not token:
                    break
        except Exception as e:  # a profile that may not call it, an expired login: the next source
            self._client, self._no_api = None, True
            self.notes.append(f"the Price List API could not be called ({_short(e)}); falling back")
            return None
        found = on_demand_price(products, query.pick)
        return (found[0], SOURCE_API, found[2]) if found else None

    def _api_client(self) -> Any:
        if self._client is None and not self._no_api:
            for profile in self.profiles:
                try:
                    self._client = self.client_factory(profile)
                    break
                except Exception:  # the next profile is tried  # nosec B112
                    continue
            else:
                self._no_api = True
        return self._client

    def _from_public(self, instance_type: Optional[str], region: str) -> Optional[tuple[float, str, str]]:
        location = LOCATIONS.get(region)
        if not instance_type or location is None:
            return None
        if location not in self._public:
            table: dict[str, float] = {}
            try:
                raw = self.fetch(PUBLIC_EC2_URL.format(location=urllib.parse.quote(location)))
                data = json.loads(raw.decode("utf-8"))
                for row in (data.get("regions", {}).get(location) or {}).values():
                    if isinstance(row, dict) and row.get("Operating System") == "Linux":
                        table[str(row.get("Instance Type"))] = float(row.get("price"))
            except Exception as e:  # offline, a proxy, a changed page: the model estimates it
                self.notes.append(f"the public EC2 price data could not be read ({_short(e)})")
            self._public[location] = table
        usd = self._public[location].get(instance_type)
        return (usd, SOURCE_PUBLIC, f"{instance_type} Linux on-demand, {location}") if usd is not None else None


def _pricing_client(profile: str) -> Any:
    import boto3

    return boto3.Session(profile_name=profile).client("pricing", region_name=PRICING_REGION)


def _fetch(url: str) -> bytes:
    """The public price data: gzip-compressed JSON, bounded in size."""
    import gzip

    if not url.startswith("https://"):
        raise ValueError(f"not an https URL: {url}")
    request = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
    # nosemgrep: dynamic-urllib-use-detected (https only, checked above)
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:  # https only, checked above  # nosec B310
        raw = response.read(MAX_PUBLIC_BYTES + 1)
    if len(raw) > MAX_PUBLIC_BYTES:
        raise ValueError("the price data is larger than expected")
    return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw


def _short(error: Exception) -> str:
    return str(error).splitlines()[0][:200] if str(error) else type(error).__name__


# --- what runs --------------------------------------------------------------


@dataclass
class Running:
    kind: str
    label: str
    usd_per_hour: float
    source: str
    since: datetime
    until: Optional[datetime] = None
    # Intervals it ran before a stop (a stopped instance that is started again).
    earlier_hours: float = 0.0


@dataclass
class Ledger:
    """The resources the host priced, by (kind, id), and what they have cost."""

    resources: dict[tuple[str, str], Running] = field(default_factory=dict)

    def apply(self, event: dict[str, Any], book: PriceBook, when: datetime) -> tuple[list[dict[str, Any]], bool]:
        """
        One normalised event's changes. Returns (what was priced, for the
        model and budget.json; whether the event had changes this could not
        price, so the model should estimate them).
        """
        priced: list[dict[str, Any]] = []
        unpriced = False
        region = str(event.get("region", ""))
        for change in event.get("billing") or []:
            key = (str(change.get("kind")), str(change.get("id")))
            action = change.get("action")
            if action == "start":
                price = book.price(key[0], change.get("spec") or {}, region)
                if price is None:
                    unpriced = True
                    continue
                self.resources[key] = Running(key[0], price.detail, price.usd_per_hour, price.source, when)
                priced.append({"event_id": event.get("event_id"), "resource": key[1], "what": price.detail,
                               "usd_per_hour": round(price.usd_per_hour, 6), "source": price.source})
            elif key in self.resources:
                running = self.resources[key]
                if action == "stop" and running.until is None:
                    running.until = when
                elif action == "resume" and running.until is not None:
                    running.earlier_hours += _hours(running.since, running.until)
                    running.since, running.until = when, None
                priced.append({"event_id": event.get("event_id"), "resource": key[1],
                               "what": f"{action}: {running.label}", "usd_per_hour": 0.0, "source": running.source})
            elif action == "resume":
                unpriced = True  # started before this session: its type is not in the ledger
        return priced, unpriced

    def cost(self, now: datetime) -> tuple[float, float]:
        """(dollars so far, dollars per hour of what still runs)."""
        total = rate = 0.0
        for running in self.resources.values():
            total += running.usd_per_hour * (running.earlier_hours + _hours(running.since, running.until or now))
            if running.until is None:
                rate += running.usd_per_hour
        return total, rate

    def summary(self) -> list[dict[str, Any]]:
        return [{"resource": key[1], "what": r.label, "usd_per_hour": round(r.usd_per_hour, 6), "source": r.source,
                 "since": r.since.isoformat(timespec="seconds"),
                 "until": r.until.isoformat(timespec="seconds") if r.until else None}
                for key, r in list(self.resources.items())[-50:]]


def _hours(start: datetime, end: datetime) -> float:
    return max(0.0, (end - start).total_seconds()) / 3600
