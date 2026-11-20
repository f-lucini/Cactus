"""The AWS spend priced on the host: CloudTrail events to resources, the Price List, the ledger, costly calls."""

import gzip
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cactus.pricing import (HOURS_PER_MONTH, SOURCE_API, SOURCE_PUBLIC, Ledger, PriceBook, costly_calls, extract,
                            on_demand_price, query_for)

FIXTURES = Path(__file__).parent / "fixtures" / "pricing"
START = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)


class FakePricing:
    """GetProducts over extracts of the real eu-west-1 price lists: the filters must hit real attributes."""

    def __init__(self, deny=False):
        self.data = json.loads((FIXTURES / "eu-west-1.json").read_text())
        self.calls = []
        self.deny = deny

    def get_products(self, ServiceCode, Filters, MaxResults=100, NextToken=None):
        self.calls.append((ServiceCode, Filters))
        if self.deny:
            raise RuntimeError("AccessDeniedException: not authorized to perform pricing:GetProducts")
        matched = []
        for entry in self.data.get(ServiceCode, []):
            attributes = {**entry["product"].get("attributes", {}), "productFamily": entry["product"].get("productFamily")}
            if all(f["Type"] == "TERM_MATCH" and attributes.get(f["Field"]) == f["Value"] for f in Filters):
                matched.append(json.dumps(entry))
        start = int(NextToken or 0)
        page = {"PriceList": matched[start:start + MaxResults]}
        if start + MaxResults < len(matched):
            page["NextToken"] = str(start + MaxResults)
        return page


def public_page(prices):
    rows = {f"{t} EU Ireland Linux": {"Instance Type": t, "Operating System": "Linux", "price": str(p)}
            for t, p in prices.items()}
    return gzip.compress(json.dumps({"regions": {"EU (Ireland)": rows}}).encode())


@pytest.fixture
def book(tmp_path):
    client = FakePricing()
    fetched = []
    made = PriceBook(["dev"], tmp_path, client_factory=lambda profile: client,
                     fetch=lambda url: fetched.append(url) or gzip.decompress(public_page({"t3.micro": 0.0114})))
    made.client, made.fetched = client, fetched
    return made


class TestPrices:
    @pytest.mark.parametrize("kind, spec, usd", [
        ("ec2", {"type": "t3.micro"}, 0.0114),
        ("ebs", {"gb": 20, "volume": "gp3"}, 0.088 * 20 / HOURS_PER_MONTH),
        ("nat", {}, 0.048),
        ("ipv4", {}, 0.005),
        ("vpc-endpoint", {"count": 2}, 0.022),
        ("elb", {"type": "application"}, 0.0252),
        ("elb", {"type": "network"}, 0.0252),
        ("rds", {"type": "db.t3.micro", "engine": "mysql", "multi_az": False}, 0.018),
        ("rds", {"type": "db.t3.micro", "engine": "postgres", "multi_az": True}, 0.039),
        ("rds", {"type": "db.r6g.large", "engine": "aurora-postgresql"}, 0.286),
        ("rds-storage", {"gb": 20, "engine": "mysql", "volume": "gp3", "multi_az": False}, 0.127 * 20 / HOURS_PER_MONTH),
        ("docdb", {"type": "db.r6g.large"}, 0.2907),
        ("neptune", {"type": "db.r6g.large"}, 0.3627),
        ("elasticache", {"type": "cache.t3.micro", "engine": "redis", "count": 2}, 0.036),
        ("eks", {}, 0.10),
        ("opensearch", {"type": "m5.large.search", "count": 2}, 0.316),
        ("redshift", {"type": "ra3.large", "count": 2}, 1.202),
        ("kms", {}, 1 / HOURS_PER_MONTH),
        ("secret", {}, 0.40 / HOURS_PER_MONTH),
        ("hosted-zone", {}, 0.50 / HOURS_PER_MONTH),
    ])
    def test_the_on_demand_price_from_the_price_list(self, book, kind, spec, usd):
        price = book.price(kind, spec, "eu-west-1")
        assert price is not None and price.usd_per_hour == pytest.approx(usd) and price.source == SOURCE_API

    def test_a_reserved_price_is_never_taken(self):
        entry = {"product": {"attributes": {}}, "terms": {
            "Reserved": {"a": {"priceDimensions": {"x": {"unit": "Hrs", "pricePerUnit": {"USD": "0.001"}}}}},
            "OnDemand": {"b": {"priceDimensions": {"y": {"unit": "Hrs", "pricePerUnit": {"USD": "0.5"}}}}}}}
        assert on_demand_price([json.dumps(entry)], lambda a: True)[0] == 0.5

    def test_unknown_resources_are_left_to_the_model(self, book):
        assert book.price("rds", {"type": "db.t3.micro", "engine": "oracle-ee"}, "eu-west-1") is None
        assert book.price("ec2", {"type": "t3.micro"}, "cn-north-1") is None
        assert query_for("lambda", {}, "eu-west-1") is None

    def test_cached_on_disk(self, book, tmp_path):
        book.price("nat", {}, "eu-west-1")
        calls = len(book.client.calls)
        again = PriceBook(["dev"], tmp_path, client_factory=lambda p: pytest.fail("asked again"))
        assert again.price("nat", {}, "eu-west-1").usd_per_hour == 0.048 and len(book.client.calls) == calls

    def test_without_the_permission_ec2_comes_from_the_public_data(self, tmp_path):
        denied = FakePricing(deny=True)
        book = PriceBook(["dev"], tmp_path, client_factory=lambda profile: denied,
                         fetch=lambda url: gzip.decompress(public_page({"m5.large": 0.107})))
        price = book.price("ec2", {"type": "m5.large"}, "eu-west-1")
        assert price.usd_per_hour == 0.107 and price.source == SOURCE_PUBLIC
        assert "could not be called" in book.notes[0]
        assert book.price("nat", {}, "eu-west-1") is None  # only EC2 there: the model estimates the rest
        assert len(denied.calls) == 1  # not asked again once refused

    def test_no_profile_no_api_call(self, tmp_path):
        book = PriceBook([], tmp_path, client_factory=lambda p: pytest.fail("no profile"),
                         fetch=lambda url: gzip.decompress(public_page({"t3.micro": 0.0114})))
        assert book.price("ec2", {"type": "t3.micro"}, "eu-west-1").source == SOURCE_PUBLIC

    def test_offline_is_no_price(self, tmp_path):
        def offline(url):
            raise OSError("no route")
        book = PriceBook([], tmp_path, fetch=offline)
        assert book.price("ec2", {"type": "t3.micro"}, "eu-west-1") is None and "no route" in book.notes[0]


def event(name, source="ec2.amazonaws.com", params=None, response=None, minutes=0, error=""):
    return {"event_id": f"{name}-{minutes}", "time": (START + timedelta(minutes=minutes)).isoformat(),
            "region": "eu-west-1", "source": source, "name": name, "error_code": error,
            "billing": extract(source, name, params, response, error)}


class TestEvents:
    def test_run_instances_one_resource_per_instance(self):
        changes = extract("ec2.amazonaws.com", "RunInstances", {"instanceType": "t3.micro"}, {"instancesSet": {"items": [
            {"instanceId": "i-1", "instanceType": "t3.micro"}, {"instanceId": "i-2"}]}})
        assert [(c["action"], c["id"], c["spec"]["type"]) for c in changes] == [
            ("start", "i-1", "t3.micro"), ("start", "i-2", "t3.micro")]

    def test_a_failed_call_starts_nothing(self):
        assert extract("ec2.amazonaws.com", "RunInstances", {}, None, "UnauthorizedOperation") == []

    def test_wrapped_fields_are_found(self):
        # Newer EC2 calls wrap their fields (CreateNatGatewayRequest / ...Response).
        changes = extract("ec2.amazonaws.com", "CreateNatGateway", {"CreateNatGatewayRequest": {"SubnetId": "s"}},
                          {"CreateNatGatewayResponse": {"natGateway": {"natGatewayId": "nat-1"}}})
        assert changes[0]["id"] == "nat-1"
        assert extract("ec2.amazonaws.com", "DeleteNatGateway", {"DeleteNatGatewayRequest": {"NatGatewayId": "nat-1"}},
                       None)[0]["id"] == "nat-1"

    def test_rds_instance_and_its_storage(self):
        changes = extract("rds.amazonaws.com", "CreateDBInstance", {
            "dBInstanceIdentifier": "db1", "dBInstanceClass": "db.t3.micro", "engine": "mysql", "allocatedStorage": 20,
            "storageType": "gp3"}, {})
        assert [(c["kind"], c["id"]) for c in changes] == [("rds", "db1"), ("rds-storage", "db1")]
        stopped = extract("rds.amazonaws.com", "StopDBInstance", {"dBInstanceIdentifier": "db1"}, {})
        assert {c["kind"] for c in stopped} == {"rds", "docdb", "neptune"}  # the storage keeps billing
        deleted = extract("rds.amazonaws.com", "DeleteDBInstance", {"dBInstanceIdentifier": "db1"}, {})
        assert "rds-storage" in {c["kind"] for c in deleted}

    def test_interface_endpoints_only(self):
        assert extract("ec2.amazonaws.com", "CreateVpcEndpoint", {"vpcEndpointType": "Gateway"}, {"vpcEndpointId": "e"}) == []
        [change] = extract("ec2.amazonaws.com", "CreateVpcEndpoint",
                           {"CreateVpcEndpointRequest": {"VpcEndpointType": "Interface", "SubnetId": ["a", "b"]}},
                           {"CreateVpcEndpointResponse": {"vpcEndpoint": {"vpcEndpointId": "vpce-1"}}})
        assert change["spec"] == {"count": 2}

    def test_a_secret_deleted_by_its_arn(self):
        [change] = extract("secretsmanager.amazonaws.com", "DeleteSecret",
                           {"secretId": "arn:aws:secretsmanager:eu-west-1:111111111111:secret:db/pass-AbCdEf"}, None)  # an ARN  # pragma: allowlist secret
        assert change["id"] == "db/pass"

    def test_an_unexpected_shape_prices_nothing(self):
        assert extract("ec2.amazonaws.com", "RunInstances", "not a dict", ["x"]) == []

    def test_normalised_events_carry_it(self):
        from cactus.report import normalise_event

        raw = {"EventId": "e1", "EventName": "CreateNatGateway", "EventSource": "ec2.amazonaws.com",
               "CloudTrailEvent": json.dumps({"awsRegion": "eu-west-1", "requestParameters": {"x": "y" * 2000},
                                              "responseElements": {"natGateway": {"natGatewayId": "nat-9"}}})}
        normalised = normalise_event(raw, "dev", "eu-west-1")
        assert normalised["billing"][0]["id"] == "nat-9" and len(normalised["request_parameters"]) < 1000


class TestLedger:
    def test_start_stop_resume_cost(self, book):
        ledger = Ledger()
        run = event("RunInstances", params={}, response={"instancesSet": {"items": [
            {"instanceId": "i-1", "instanceType": "t3.micro"}]}})
        priced, missing = ledger.apply(run, book, START)
        assert priced[0]["usd_per_hour"] == 0.0114 and not missing
        ledger.apply(event("StopInstances", params={"instancesSet": {"items": [{"instanceId": "i-1"}]}}), book,
                     START + timedelta(hours=2))
        assert ledger.cost(START + timedelta(hours=5)) == (pytest.approx(0.0228), 0.0)
        ledger.apply(event("StartInstances", params={"instancesSet": {"items": [{"instanceId": "i-1"}]}}), book,
                     START + timedelta(hours=3))
        total, rate = ledger.cost(START + timedelta(hours=4))
        assert total == pytest.approx(0.0114 * 3) and rate == 0.0114

    def test_what_it_cannot_price_goes_to_the_model(self, book):
        ledger = Ledger()
        started_before = event("StartInstances", params={"instancesSet": {"items": [{"instanceId": "i-old"}]}})
        assert ledger.apply(started_before, book, START) == ([], True)
        oracle = event("CreateDBInstance", "rds.amazonaws.com", {"dBInstanceIdentifier": "o", "dBInstanceClass": "db.m5.large",
                                                                 "engine": "oracle-ee"})
        assert ledger.apply(oracle, book, START)[1] is True


class TestCostlyCalls:
    def test_commitments_are_flagged(self):
        events = [{"source": "shield.amazonaws.com", "name": "CreateSubscription", "error_code": "", "time": "t",
                   "region": "us-east-1"},
                  {"source": "route53domains.amazonaws.com", "name": "RegisterDomain", "error_code": "AccessDenied"},
                  {"source": "ec2.amazonaws.com", "name": "DescribeInstances", "error_code": ""}]
        [found] = costly_calls(events)
        assert found["severity"] == "high" and found["call"] == "shield:CreateSubscription"

    def test_in_the_report_and_its_notification(self):
        from cactus.notify import assess
        from cactus.report import deterministic_findings

        events = [{"event_id": "1", "time": "t", "profile": "p", "region": "us-east-1", "source": "savingsplans.amazonaws.com",
                   "name": "CreateSavingsPlan", "read_only": False, "error_code": "", "resources": []}]
        findings = deterministic_findings(events, {"truncated": False, "messages": []}, [])
        assert findings["costly_calls"][0]["call"] == "savingsplans:CreateSavingsPlan"
        notice = assess("s", findings, None)
        assert notice.severity == "high" and "Savings Plan" in " ".join(notice.reasons)


class TestBudgetOnTheHost:
    def test_the_monitor_window_is_priced_by_the_host_first(self, tmp_path, book):
        from types import SimpleNamespace

        from cactus.budget import BudgetWatch
        from cactus.config import Config, Layout

        layout = Layout(tmp_path / ".cactus")
        session = SimpleNamespace(
            config=Config._from_dict({"budget": {"aws_usd": 10}, "analysis": {"monitor_minutes": 5}}), layout=layout,
            session_id="cactus-0123456789abcdef", workspace_path="/w", session_dir=layout.session_dir("cactus-0123456789abcdef"),
            chat_sources=lambda: [])
        session.session_dir.mkdir(parents=True)
        watch = BudgetWatch(session, lambda a: None, book=book)
        nat = event("CreateNatGateway", response={"natGateway": {"natGatewayId": "nat-1"}})
        host = watch.apply_events([nat, event("DescribeVpcs")])
        assert host["priced"][0]["usd_per_hour"] == 0.048 and host["not_priced_event_ids"] == []
        usage = watch.check(START + timedelta(hours=10))
        assert usage["aws_usd"]["estimate"] == pytest.approx(0.48)
        assert usage["aws_usd"]["priced_by_host"]["resources"][0]["resource"] == "nat-1"
        # The model's estimate for the rest adds to it.
        watch.add_cost(START + timedelta(hours=10), {"one_time_usd": 1, "hourly_usd": 0, "basis": "a snapshot copy"})
        assert watch.check(START + timedelta(hours=10))["aws_usd"]["estimate"] == pytest.approx(1.48)
