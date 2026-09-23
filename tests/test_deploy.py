"""`cactus setup FILE`: the setup file, the plan and the CloudFormation calls (deploy.py)."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from botocore.exceptions import ClientError

from cactus import cli, deploy
from cactus.config import Config
from cactus.deploy import SetupError, client_settings, describe_plan, load_setup, parse_setup, write_client_settings

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "setup"


def minimal(**overrides):
    data = {
        "target": "organization", "profile": "mgmt", "region": "eu-west-1",
        "roles": [{"name": "CactusDev", "policy": "PowerUserAccess", "permission_set": "Developers",
                   "ous": ["ou-abcd-dev00000"]}],
    }
    data.update(overrides)
    return data


def error(code, message="nope"):
    return ClientError({"Error": {"Code": code, "Message": message}}, "Op")


class TestSetupFile:
    @pytest.mark.parametrize("name", ["environments.yaml", "teams.yaml", "developer.yaml"])
    def test_the_shipped_examples_are_valid(self, name):
        plan = load_setup(EXAMPLES / name)
        assert plan.roles and describe_plan(plan)

    def test_a_role_is_the_template_with_its_parameters(self):
        [role] = parse_setup(minimal()).roles
        assert role.stack_name == "cactus-CactusDev"
        assert role.parameters() == {
            "RoleName": "CactusDev", "PermissionSetName": "Developers",
            "RolePolicyArn": "arn:aws:iam::aws:policy/PowerUserAccess",
            "RequireSourceIdentity": "false", "BindSourceIdentityToCaller": "true",
        }

    def test_policy_paths_and_arns(self):
        role = minimal()["roles"][0]
        plan = parse_setup(minimal(roles=[{**role, "policy": "job-function/ViewOnlyAccess"}]))
        assert plan.roles[0].policy_arn == "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"
        arn = "arn:aws:iam::123456789012:policy/Custom"
        assert parse_setup(minimal(roles=[{**role, "policy": arn}])).roles[0].policy_arn == arn

    def test_the_flag_profile_wins_over_the_file(self):
        assert parse_setup(minimal(), profile="other").profile == "other"
        with pytest.raises(SetupError, match="--profile"):
            parse_setup({k: v for k, v in minimal().items() if k != "profile"})

    @pytest.mark.parametrize("change, match", [
        ({"target": "everywhere"}, "target"),
        ({"region": "Europe"}, "region"),
        ({"bogus": 1}, "unknown keys"),
        ({"roles": []}, "non-empty"),
        ({"call_as": "ROOT"}, "call_as"),
        ({"stack_prefix": "1bad"}, "stack_prefix"),
    ])
    def test_invalid_files_are_refused(self, change, match):
        with pytest.raises(SetupError, match=match):
            parse_setup(minimal(**change))

    @pytest.mark.parametrize("change, match", [
        ({"name": "bad name"}, "IAM role name"),
        ({"policy": "Not A Policy!"}, "policy"),
        ({"permission_set": "x" * 40}, "permission_set"),
        ({"escalation_guard": "low"}, "unknown keys"),  # the role has no level: only sts:AssumeRole* is denied
        ({"ous": []}, "ous"),
        ({"ous": ["ou-../../etc"]}, "ous"),
        ({"require_source_identity": "yes"}, "true or false"),
        ({"session_policy": "ReadOnlyAccess"}, "needs profiles"),
        ({"profiles": ["../x"]}, "profiles"),
    ])
    def test_invalid_roles_are_refused(self, change, match):
        role = {**minimal()["roles"][0], **change}
        with pytest.raises(SetupError, match=match):
            parse_setup(minimal(roles=[role]))

    def test_ous_belong_to_the_organization_target(self):
        with pytest.raises(SetupError, match="organization only"):
            parse_setup(minimal(target="account"))

    def test_the_same_role_twice_needs_its_own_stack_names_and_distinct_ous(self):
        role = minimal()["roles"][0]
        with pytest.raises(SetupError, match="stack_name"):
            parse_setup(minimal(roles=[role, {**role, "ous": ["ou-abcd-prod0000"]}]))
        plan = parse_setup(minimal(roles=[{**role, "stack_name": "cactus-dev"},
                                          {**role, "policy": "ReadOnlyAccess", "stack_name": "cactus-prod",
                                           "ous": ["ou-abcd-prod0000"]}]))
        assert [r.stack_name for r in plan.roles] == ["cactus-dev", "cactus-prod"]
        with pytest.raises(SetupError, match="deployed twice"):
            parse_setup(minimal(roles=[{**role, "stack_name": "a"}, {**role, "stack_name": "b"}]))

    def test_athena_needs_the_trail_and_checks_every_name(self):
        base = {"profile": "logging", "cloudtrail_bucket": "org-trail", "organization_id": "o-abcdefghij"}
        assert parse_setup(minimal(athena=base)).athena.parameters()["TableName"] == "cloudtrail_logs"
        for change in ({"organization_id": "acme"}, {"cloudtrail_bucket": "UPPER"}, {"database": "x; DROP"},
                       {"kms_key_arn": "key"}):
            with pytest.raises(SetupError, match="athena"):
                parse_setup(minimal(athena={**base, **change}))


class TestClientSettings:
    def test_environments_map_each_profile_glob_to_its_role_and_policy(self):
        plan = load_setup(EXAMPLES / "environments.yaml")
        settings = client_settings(plan)
        assert settings["roles"] == {"dev-*": "CactusDevPowerUser", "preprod-*": "CactusPreprodReadOnly",
                                     "prod-*": "CactusProdViewOnly"}
        assert settings["policies"]["rules"][2] == {"match": ["prod-*"], "managed": ["job-function/ViewOnlyAccess"]}
        assert settings["logging_account"]["athena"]["enabled"] is True
        assert settings["logging_account"]["profile"] == "org-logging"
        # What setup writes is a valid organization file.
        Config._from_dict(settings)

    def test_one_role_everywhere_is_just_role_name(self):
        assert client_settings(load_setup(EXAMPLES / "developer.yaml")) == {"role_name": "CactusAgentRole"}

    def test_the_org_file_is_written_once_and_never_overwritten(self, tmp_path):
        plan = load_setup(EXAMPLES / "environments.yaml")
        path, text = write_client_settings(plan, tmp_path)
        assert path == tmp_path / "acme.yaml" and yaml.safe_load(path.read_text())["roles"]
        path.write_text("edited: by hand\n")
        again, _ = write_client_settings(plan, tmp_path)
        assert again is None and path.read_text() == "edited: by hand\n"


class FakeCfn:
    """Just enough CloudFormation: stacks and StackSets, each operation succeeding at once."""

    def __init__(self, stacks=None, stack_sets=None, access="ENABLED"):
        self.stacks = dict(stacks or {})
        self.stack_sets = dict(stack_sets or {})
        self.access = access
        self.calls = []

    def describe_organizations_access(self, CallAs):
        self.calls.append(("describe_organizations_access", CallAs))
        return {"Status": self.access}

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

    def describe_stack_set(self, StackSetName, CallAs):
        if StackSetName not in self.stack_sets:
            raise error("StackSetNotFoundException")
        return {"StackSet": {"StackSetName": StackSetName}}

    def create_stack_set(self, **kwargs):
        self.calls.append(("create_stack_set", kwargs["StackSetName"], kwargs))
        self.stack_sets[kwargs["StackSetName"]] = []

    def update_stack_set(self, **kwargs):
        self.calls.append(("update_stack_set", kwargs["StackSetName"], kwargs))
        return {"OperationId": "op-update"}

    def create_stack_instances(self, **kwargs):
        self.calls.append(("create_stack_instances", kwargs["StackSetName"], kwargs))
        self.stack_sets[kwargs["StackSetName"]] = list(kwargs["DeploymentTargets"]["OrganizationalUnitIds"])
        return {"OperationId": "op-instances"}

    def describe_stack_set_operation(self, StackSetName, OperationId, CallAs):
        return {"StackSetOperation": {"Status": "SUCCEEDED"}}

    def list_stack_instances(self, StackSetName, CallAs):
        return {"Summaries": [{"OrganizationalUnitId": ou} for ou in self.stack_sets[StackSetName] + ["ou-abcd-old00000"]]}


def factory(clients):
    """A boto3.Session stand-in: `clients[profile]` is that profile's CloudFormation client."""
    seen = []

    def session(profile_name=None, region_name=None):
        seen.append((profile_name, region_name))
        return SimpleNamespace(client=lambda service: clients[profile_name])

    session.seen = seen
    return session


class TestDeploy:
    def test_organization_target_creates_stack_sets_on_the_ous(self, capsys):
        plan = load_setup(EXAMPLES / "environments.yaml")
        mgmt, logging = FakeCfn(), FakeCfn()
        deploy.deploy(plan, factory({"org-management": mgmt, "org-logging": logging}), sleep=lambda _: None)

        created = [c for c in mgmt.calls if c[0] == "create_stack_set"]
        assert [c[1] for c in created] == ["cactus-CactusDevPowerUser", "cactus-CactusPreprodReadOnly",
                                           "cactus-CactusProdViewOnly"]
        definition = created[2][2]
        assert definition["PermissionModel"] == "SERVICE_MANAGED" and definition["AutoDeployment"]["Enabled"]
        assert definition["Capabilities"] == ["CAPABILITY_NAMED_IAM"]
        params = {p["ParameterKey"]: p["ParameterValue"] for p in definition["Parameters"]}
        assert params["RolePolicyArn"] == "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"
        assert params["RequireSourceIdentity"] == "true" and "EscalationGuardLevel" not in params
        instances = [c[2] for c in mgmt.calls if c[0] == "create_stack_instances"]
        # One region only: the role is global, a second region would collide on its name.
        assert all(i["Regions"] == ["eu-west-1"] for i in instances)
        assert instances[0]["DeploymentTargets"] == {"OrganizationalUnitIds": ["ou-abcd-dev00000"]}
        # The Athena stack goes to the log archive account.
        [athena] = [c for c in logging.calls if c[0] == "create_stack"]
        assert athena[1] == "cactus-athena-audit"
        assert "ou-abcd-old00000" in capsys.readouterr().out  # left alone, but said

    def test_accounts_narrow_an_ou_to_some_of_its_accounts(self):
        """A foundation account (Network) inside a shared OU (Infrastructure)."""
        plan = load_setup(EXAMPLES / "teams.yaml")
        mgmt = FakeCfn()
        deploy.deploy(plan, factory({"org-management": mgmt}), sleep=lambda _: None)
        targets = {c[1]: c[2]["DeploymentTargets"] for c in mgmt.calls if c[0] == "create_stack_instances"}
        assert targets["cactus-CactusNetworkAdmin"] == {"OrganizationalUnitIds": ["ou-abcd-infra000"],
                                                       "Accounts": ["111111111111"], "AccountFilterType": "INTERSECTION"}
        assert targets["cactus-CactusSecurityAuditor"]["Accounts"] == ["333333333333"]
        minimal_targets = parse_setup(minimal()).roles[0]
        assert minimal_targets.accounts == []  # no filter: every account of the OUs
        role = minimal()["roles"][0]
        with pytest.raises(SetupError, match="12-digit"):
            parse_setup(minimal(roles=[{**role, "accounts": ["12345"]}]))

    def test_an_existing_stack_set_is_updated_then_extended(self):
        plan = parse_setup(minimal())
        mgmt = FakeCfn(stack_sets={"cactus-CactusDev": ["ou-abcd-dev00000"]})
        deploy.deploy(plan, factory({"mgmt": mgmt}), sleep=lambda _: None)
        assert [c[0] for c in mgmt.calls] == ["describe_organizations_access", "update_stack_set", "create_stack_instances"]

    def test_stack_sets_need_trusted_access(self):
        plan = parse_setup(minimal())
        with pytest.raises(SetupError, match="activate-organizations-access"):
            deploy.deploy(plan, factory({"mgmt": FakeCfn(access="DISABLED")}), sleep=lambda _: None)

    def test_a_failed_operation_stops_the_setup_with_its_reason(self):
        plan = parse_setup(minimal())
        mgmt = FakeCfn()
        mgmt.describe_stack_set_operation = lambda **_: {"StackSetOperation": {"Status": "FAILED"}}
        mgmt.list_stack_set_operation_results = lambda **_: {"Summaries": [
            {"Account": "111111111111", "Status": "FAILED", "StatusReason": "Role already exists"}]}
        with pytest.raises(SetupError, match="Role already exists"):
            deploy.deploy(plan, factory({"mgmt": mgmt}), sleep=lambda _: None)

    def test_account_target_creates_or_updates_plain_stacks(self, capsys):
        plan = load_setup(EXAMPLES / "developer.yaml")
        cfn = FakeCfn()
        deploy.deploy(plan, factory({"my-sandbox": cfn}), sleep=lambda _: None)
        [(_, name, request)] = cfn.calls
        assert name == "cactus-CactusAgentRole" and request["Capabilities"] == ["CAPABILITY_NAMED_IAM"]
        assert "PermissionsBoundary" in request["TemplateBody"]

        # Running setup again is safe: nothing to update is a success.
        deploy.deploy(plan, factory({"my-sandbox": cfn}), sleep=lambda _: None)
        assert "already up to date" in capsys.readouterr().out


class TestCli:
    def test_dry_run_shows_the_plan_and_deploys_nothing(self, monkeypatch, capsys):
        monkeypatch.setattr(deploy, "deploy", lambda *a, **k: pytest.fail("--dry-run must not deploy"))
        assert cli.main(["setup", str(EXAMPLES / "teams.yaml"), "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "cactus-CactusNetworkAdmin" in out and "job-function/NetworkAdministrator" in out
        assert "network: CactusNetworkAdmin" in out and "nothing was deployed" in out

    def test_an_invalid_file_is_an_error_before_any_aws_call(self, tmp_path, capsys):
        bad = tmp_path / "setup.yaml"
        bad.write_text("target: account\nregion: eu-west-1\nroles: []\n")
        assert cli.main(["setup", str(bad), "--profile", "x"]) == 1
        assert "roles must be a non-empty list" in capsys.readouterr().err

    def test_declining_the_plan_deploys_nothing(self, monkeypatch):
        monkeypatch.setattr(deploy, "deploy", lambda *a, **k: pytest.fail("declined"))
        monkeypatch.setattr("builtins.input", lambda _: "n")
        assert cli.main(["setup", str(EXAMPLES / "developer.yaml")]) == 1
