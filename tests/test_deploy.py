"""`cactus setup`: the flags, the setup file, the plan and the CloudFormation calls (deploy.py)."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from cactus import cli, deploy
from cactus.deploy import (SetupError, client_settings, client_settings_text, describe_plan, load_setup,
                           parse_setup, plan_from_flags, write_client_settings)

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "setup"


def minimal(**overrides):
    data = {"profile": "org-logging", "region": "eu-west-1",
            "athena": {"profile": "org-logging", "cloudtrail_bucket": "trail-bucket", "organization_id": "o-abcdefghij"}}
    data.update(overrides)
    return data


def error(code, message="nope"):
    return ClientError({"Error": {"Code": code, "Message": message}}, "Op")


class TestSetupFile:
    def test_the_shipped_example_is_valid(self):
        plan = load_setup(EXAMPLES / "athena.yaml")
        assert plan.athena.cloudtrail_bucket == "my-org-cloudtrail-logs" and plan.client_org == "acme"

    def test_the_flag_profile_wins_over_the_file(self):
        assert parse_setup(minimal(), profile="other").profile == "other"

    def test_roles_are_no_longer_deployed(self):
        """A setup file of an earlier Cactus says what changed instead of deploying half of it."""
        with pytest.raises(SetupError, match="no longer deploys a role"):
            parse_setup(minimal(roles=[{"name": "CactusDev"}], target="organization"))

    @pytest.mark.parametrize("data, message", [
        ([], "YAML mapping"),
        (minimal(region="Europe"), "region"),
        ({"profile": "x", "region": "eu-west-1"}, "nothing to deploy"),
        (minimal(extra=1), "unknown keys"),
        (minimal(athena={"profile": "log", "cloudtrail_bucket": "b!", "organization_id": "o-abcdefghij"}),
         "cloudtrail_bucket"),
        (minimal(client={"org": "a b"}), "client.org"),
    ])
    def test_invalid_files_are_refused(self, data, message):
        with pytest.raises(SetupError, match=message):
            parse_setup(data)


class TestClientSettings:
    def test_the_logging_account_and_nothing_else(self):
        settings = client_settings(parse_setup(minimal()))
        assert list(settings) == ["logging_account"]
        assert settings["logging_account"]["athena"]["cloudtrail_bucket"] == "trail-bucket"
        assert "role" not in client_settings_text(parse_setup(minimal()))

    def test_the_org_file_is_written_once_and_never_overwritten(self, tmp_path):
        plan = parse_setup(minimal(client={"org": "acme"}))
        path, _ = write_client_settings(plan, tmp_path)
        assert path == tmp_path / "acme.yaml" and "logging_account" in path.read_text()
        path.write_text("edited\n")
        assert write_client_settings(plan, tmp_path)[0] is None and path.read_text() == "edited\n"


class FakeSession:
    def __init__(self, region="eu-west-1", organization="o-abcdefghij"):
        self.region_name, self.organization = region, organization

    def client(self, service):
        assert service == "organizations"
        if self.organization is None:
            return SimpleNamespace(describe_organization=lambda: (_ for _ in ()).throw(error("AWSOrganizationsNotInUseException")))
        return SimpleNamespace(describe_organization=lambda: {"Organization": {"Id": self.organization}})


class TestFlags:
    def test_athena_reads_the_organization_id_from_the_profile(self):
        plan, notes = plan_from_flags(lambda profile_name: FakeSession(), athena="org-logging=trail-bucket", org="acme")
        assert plan.athena.organization_id == "o-abcdefghij" and plan.client_org == "acme"
        assert plan.region == "eu-west-1" and any("Organization o-abcdefghij" in n for n in notes)
        assert "Athena table cactus_cloudtrail_db.cloudtrail_logs" in "\n".join(describe_plan(plan))

    @pytest.mark.parametrize("athena, message", [
        (None, "nothing to deploy"),
        ("trail-bucket", "PROFILE=BUCKET"),
        ("org-logging=Bad_Bucket", "bucket"),
    ])
    def test_invalid_flags(self, athena, message):
        with pytest.raises(SetupError, match=message):
            plan_from_flags(lambda profile_name: FakeSession(), athena=athena)

    def test_a_profile_without_a_region_is_asked_about_never_given_one(self):
        plan, _ = plan_from_flags(lambda profile_name: FakeSession(region=None), athena="log=trail-bucket",
                                  ask=lambda question: "eu-south-1")
        assert plan.region == "eu-south-1"
        with pytest.raises(SetupError, match="--region"):
            plan_from_flags(lambda profile_name: FakeSession(region=None), athena="log=trail-bucket")

    def test_athena_outside_an_organization_says_what_to_do(self):
        with pytest.raises(SetupError, match="setup file"):
            plan_from_flags(lambda profile_name: FakeSession(organization=None), athena="log=trail-bucket")


class FakeCfn:
    """Just enough CloudFormation: stacks, each operation succeeding at once."""

    def __init__(self, stacks=None):
        self.stacks = dict(stacks or {})
        self.calls = []

    def describe_stacks(self, StackName):
        if StackName not in self.stacks:
            raise error("ValidationError", f"Stack with id {StackName} does not exist")
        return {"Stacks": [{"StackStatus": self.stacks[StackName]}]}

    def create_stack(self, **kwargs):
        self.calls.append(("create_stack", kwargs["StackName"], kwargs))
        self.stacks[kwargs["StackName"]] = "CREATE_COMPLETE"

    def update_stack(self, **kwargs):
        self.calls.append(("update_stack", kwargs["StackName"], kwargs))
        raise error("ValidationError", "No updates are to be performed.")

    def delete_stack(self, StackName):
        self.calls.append(("delete_stack", StackName))
        del self.stacks[StackName]

    def get_waiter(self, name):
        return SimpleNamespace(wait=lambda **kwargs: self.calls.append(("wait", name, kwargs["StackName"])))


def factory(cfn):
    """A boto3.Session stand-in: CloudFormation, and Lake Formation's settings (not governed)."""
    lakeformation = SimpleNamespace(get_data_lake_settings=lambda: {"DataLakeSettings": {
        "CreateDatabaseDefaultPermissions": [{"Principal": {"DataLakePrincipalIdentifier": "IAM_ALLOWED_PRINCIPALS"}}]}})
    return lambda profile_name=None, region_name=None: SimpleNamespace(
        client=lambda service: {"cloudformation": cfn, "lakeformation": lakeformation}[service])


class TestDeploy:
    def test_the_athena_stack_in_the_log_archive_account(self, capsys):
        cfn = FakeCfn()
        deploy.deploy(parse_setup(minimal()), factory(cfn), sleep=lambda _: None)
        [(_, name, request)] = cfn.calls
        assert name == "cactus-athena-audit"
        params = {p["ParameterKey"]: p["ParameterValue"] for p in request["Parameters"]}
        assert params["CloudTrailBucket"] == "trail-bucket" and params["OrganizationId"] == "o-abcdefghij"
        # Running setup again is safe: nothing to update is a success.
        deploy.deploy(parse_setup(minimal()), factory(cfn), sleep=lambda _: None)
        assert "already up to date" in capsys.readouterr().out

    def test_a_stack_whose_first_creation_failed_is_created_again(self):
        cfn = FakeCfn(stacks={"cactus-athena-audit": "ROLLBACK_COMPLETE"})
        deploy.deploy(parse_setup(minimal()), factory(cfn), sleep=lambda _: None)
        assert [c[:2] for c in cfn.calls] == [("delete_stack", "cactus-athena-audit"),
                                              ("wait", "stack_delete_complete"),
                                              ("create_stack", "cactus-athena-audit")]


class TestCli:
    def test_dry_run_shows_the_plan_and_deploys_nothing(self, monkeypatch, capsys):
        monkeypatch.setattr(deploy, "deploy", lambda *a, **k: pytest.fail("--dry-run must not deploy"))
        assert cli.main(["setup", str(EXAMPLES / "athena.yaml"), "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "cactus-athena-audit" in out and "logging_account" in out and "nothing was deployed" in out

    def test_a_file_and_the_flags_are_not_mixed(self, capsys):
        assert cli.main(["setup", str(EXAMPLES / "athena.yaml"), "-a", "log=bucket-x"]) == 1
        assert "use the file or the flags" in capsys.readouterr().err

    def test_declining_the_plan_deploys_nothing(self, monkeypatch, capsys):
        monkeypatch.setattr(deploy, "deploy", lambda *a, **k: pytest.fail("declined"))
        monkeypatch.setattr("builtins.input", lambda prompt: "n")
        assert cli.main(["setup", str(EXAMPLES / "athena.yaml")]) == 1
        assert "Nothing deployed" in capsys.readouterr().out


class TestCompanionHosting:
    URL = "https://d111111abcdef8.cloudfront.net/"

    def test_made_then_its_one_page_sent(self):
        from cactus.companion import page

        sent = []
        outputs = [{"OutputKey": "Url", "OutputValue": self.URL},
                   {"OutputKey": "BucketName", "OutputValue": "cactus-companion-bucket-x"}]

        class Cfn(FakeCfn):
            def describe_stacks(self, StackName):
                described = super().describe_stacks(StackName)["Stacks"][0]
                described["Outputs"] = outputs
                return {"Stacks": [described]}

        cfn = Cfn()
        s3 = SimpleNamespace(put_object=lambda **kw: sent.append((kw["Key"], kw["ContentType"], kw["Body"])))
        session = SimpleNamespace(client=lambda name: {"cloudformation": cfn, "s3": s3}[name])
        assert deploy.deploy_companion(session, sleep=lambda _: None) == self.URL
        assert [c[1] for c in cfn.calls if c[0] == "create_stack"] == ["cactus-companion"]
        assert sent == [("index.html", "text/html; charset=utf-8", page())]  # this release's page, one file
        assert deploy.companion_url(session) == self.URL

    def test_removed_with_every_version_of_its_page(self):
        deleted, stacks = [], {"cactus-companion": {"StackStatus": "CREATE_COMPLETE", "Outputs": [
            {"OutputKey": "BucketName", "OutputValue": "cactus-companion-bucket-x"}]}}

        def describe_stacks(StackName):
            if StackName not in stacks:
                raise error("ValidationError", "does not exist")
            return {"Stacks": [stacks[StackName]]}

        cfn = SimpleNamespace(describe_stacks=describe_stacks, delete_stack=lambda StackName: stacks.pop(StackName))
        pages = [{"Versions": [{"Key": "index.html", "VersionId": "v1"}], "DeleteMarkers": [
            {"Key": "index.html", "VersionId": "d1"}]}]
        s3 = SimpleNamespace(get_paginator=lambda name: SimpleNamespace(paginate=lambda **kw: pages),
                             delete_objects=lambda **kw: deleted.extend(kw["Delete"]["Objects"]))
        session = SimpleNamespace(client=lambda name: {"cloudformation": cfn, "s3": s3}[name])
        assert deploy.companion_url(session) is None  # made, but no address: not usable
        assert deploy.remove_companion(session, sleep=lambda _: None)
        assert deleted == [{"Key": "index.html", "VersionId": "v1"}, {"Key": "index.html", "VersionId": "d1"}]
        assert not deploy.remove_companion(session, sleep=lambda _: None)  # nothing left
        assert deploy.companion_url(session) is None

class TestLakeFormation:
    """The Athena stack under Lake Formation: its own database handed back to IAM, nothing else touched."""

    @pytest.mark.parametrize("defaults, governs", [
        ([], True),  # no default permission for new databases: Lake Formation decides
        ([{"Principal": {"DataLakePrincipalIdentifier": "IAM_ALLOWED_PRINCIPALS"}, "Permissions": ["ALL"]}], False),
    ])
    def test_read_from_the_accounts_settings(self, defaults, governs):
        client = SimpleNamespace(get_data_lake_settings=lambda: {"DataLakeSettings": {
            "CreateDatabaseDefaultPermissions": defaults}})
        assert deploy.lake_formation_governs(client) is governs

    def test_unreadable_settings_change_nothing(self):
        def refused():
            raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "GetDataLakeSettings")
        assert deploy.lake_formation_governs(SimpleNamespace(get_data_lake_settings=refused)) is False

    def test_the_stack_is_told(self):
        spec = deploy.AthenaSpec(profile="log", cloudtrail_bucket="trail-bucket", organization_id="o-abcdefghij")
        assert spec.parameters()["LakeFormationIamAccess"] == "false"
        spec.lake_formation = True
        assert spec.parameters()["LakeFormationIamAccess"] == "true"