"""`cactus setup`: the flags, the setup file, the plan and the CloudFormation calls (deploy.py)."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from botocore.exceptions import ClientError

from cactus import cli, deploy
from cactus.config import Config
from cactus.deploy import (SetupError, client_settings, client_settings_text, describe_plan, load_setup,
                           parse_setup, plan_from_flags, write_client_settings)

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
            "RoleName": "CactusDev", "PermissionSetName": "Developers", "TrustedPrincipalArn": "",
            "RolePolicyArn": "arn:aws:iam::aws:policy/PowerUserAccess", "CeilingPolicyDocument": "",
            "RequireSourceIdentity": "false", "BindSourceIdentityToCaller": "true", "RemoteTrustedRoleArn": "",
        }

    def test_trust_and_a_policy_file_relative_to_the_setup_file(self, tmp_path):
        (tmp_path / "ceiling.json").write_text('{"Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}]}')
        role = {k: v for k, v in minimal()["roles"][0].items() if k not in ("policy", "permission_set")}
        setup = tmp_path / "setup.yaml"
        setup.write_text(yaml.safe_dump(minimal(roles=[{**role, "policy_file": "ceiling.json",
                                                        "trust": "arn:aws:iam::*:role/Ops"}])))
        [spec] = load_setup(setup).roles
        assert spec.trusted_arn == "arn:aws:iam::*:role/Ops" and spec.policy_document.startswith('{"Statement"')
        with pytest.raises(SetupError, match="one of them"):
            parse_setup(minimal(roles=[{**minimal()["roles"][0], "policy_file": "x.json"}]))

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
        # The policy a session starts with is the user's own, not the deployment's.
        ({"session_policy": "ReadOnlyAccess"}, "unknown keys"),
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
    def test_the_file_can_map_profile_globs_to_the_roles(self):
        plan = load_setup(EXAMPLES / "environments.yaml")
        settings = client_settings(plan)
        assert settings["roles"] == {"dev-*": "CactusDevPowerUser", "preprod-*": "CactusPreprodReadOnly",
                                     "prod-*": "CactusProdViewOnly"}
        # The policy a session starts with is never decided by the deployment.
        assert "policies" not in settings
        assert settings["logging_account"]["athena"]["enabled"] is True
        assert settings["logging_account"]["profile"] == "org-logging"
        # What setup writes is a valid organization file.
        Config._from_dict(settings)
        assert yaml.safe_load(client_settings_text(plan)) == settings

    def test_without_profiles_several_roles_leave_the_mapping_to_the_user(self):
        plan = load_setup(EXAMPLES / "teams.yaml")
        for role in plan.roles:
            role.profiles = []
        settings = client_settings(plan)
        # Which local profile reaches which account is not something a deployment knows.
        assert "roles" not in settings and "role_name" not in settings
        text = client_settings_text(plan)
        assert "#     \"profile-glob\": CactusSecurityAuditor    # ou-abcd-security" in text
        assert (yaml.safe_load(text) or {}) == settings

    def test_one_role_everywhere_is_just_role_name(self):
        assert client_settings(load_setup(EXAMPLES / "developer.yaml")) == {"role_name": "CactusAgentRole"}

    def test_the_org_file_is_written_once_and_never_overwritten(self, tmp_path):
        plan = load_setup(EXAMPLES / "environments.yaml")
        path, text = write_client_settings(plan, tmp_path)
        assert path == tmp_path / "acme.yaml" and yaml.safe_load(path.read_text())["roles"]
        path.write_text("edited: by hand\n")
        again, _ = write_client_settings(plan, tmp_path)
        assert again is None and path.read_text() == "edited: by hand\n"


SSO_CALLER = "arn:aws:sts::111122223333:assumed-role/AWSReservedSSO_Developers_1a2b3c4d5e6f0789/jane.doe"


class FakeSession:
    """A boto3.Session stand-in for the flags: who the profile is, where it is, which organization."""

    def __init__(self, arn=SSO_CALLER, region_name="eu-west-1", organization="o-abcdefghij",
                 account="111122223333", management_account="111122223333"):
        self.arn, self.region_name, self.organization = arn, region_name, organization
        self.account, self.management_account = account, management_account

    def client(self, service):
        if service == "sts":
            return SimpleNamespace(get_caller_identity=lambda: {"Arn": self.arn, "Account": self.account})
        if service == "organizations":
            if self.organization is None:
                raise error("AccessDeniedException", "not part of an organization")
            return SimpleNamespace(describe_organization=lambda: {"Organization": {
                "Id": self.organization, "MasterAccountId": self.management_account}})
        raise AssertionError(f"unexpected client {service}")


def sessions(**kwargs):
    """A session factory giving every profile the same identity."""
    return lambda profile_name=None, region_name=None: FakeSession(**kwargs)


class TestFlags:
    """`cactus setup` without a file: the plan comes from the flags and the deploying profile."""

    def test_one_account_is_the_default_role_with_the_ceiling_asked_for(self):
        plan, notes = plan_from_flags(sessions(), permission="my-sandbox=poweruser")
        assert (plan.target, plan.profile, plan.region) == ("account", "my-sandbox", "eu-west-1")
        [role] = plan.roles
        assert role.name == "CactusAgentRole" and role.stack_name == "cactus-CactusAgentRole" and role.ous == []
        assert role.parameters() == {"RoleName": "CactusAgentRole", "PermissionSetName": "Developers",
                                     "TrustedPrincipalArn": "", "CeilingPolicyDocument": "",
                                     "RolePolicyArn": "arn:aws:iam::aws:policy/PowerUserAccess",
                                     "RequireSourceIdentity": "false", "BindSourceIdentityToCaller": "true",
                                     "RemoteTrustedRoleArn": ""}
        # The two lookups the user has to be able to check before confirming.
        assert "Permission set Developers" in notes[0] and "-t" in notes[0]
        assert "Region eu-west-1, from profile my-sandbox." in notes
        assert client_settings(plan) == {"role_name": "CactusAgentRole"}

    def test_p_names_the_role_after_a_colon(self):
        plan, _ = plan_from_flags(sessions(), permission="my-sandbox:TeamRole=readonly")
        assert plan.profile == "my-sandbox" and [r.name for r in plan.roles] == ["TeamRole"]
        assert plan.roles[0].policy_arn == "arn:aws:iam::aws:policy/ReadOnlyAccess"
        assert client_settings(plan) == {"role_name": "TeamRole"}
        assert plan_from_flags(sessions(), permission="my-sandbox:TeamRole=readonly", role="TeamRole")[0].roles[0].name == "TeamRole"
        with pytest.raises(SetupError, match="two roles"):
            plan_from_flags(sessions(), permission="my-sandbox:TeamRole=readonly", role="Other")
        with pytest.raises(SetupError, match="not an IAM role name"):
            plan_from_flags(sessions(), permission="my-sandbox:bad role=readonly")
        with pytest.raises(SetupError, match="/n is for cactus start"):
            plan_from_flags(sessions(), permission="my-sandbox=readonly/n")

    @pytest.mark.parametrize("flag, expected", [
        ("my-sandbox=poweruser", "arn:aws:iam::aws:policy/PowerUserAccess"),
        ("my-sandbox=readonly", "arn:aws:iam::aws:policy/ReadOnlyAccess"),
        ("my-sandbox=viewonly", "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess"),
        ("my-sandbox=AWSLambda_FullAccess", "arn:aws:iam::aws:policy/AWSLambda_FullAccess"),
        ("my-sandbox=arn:aws:iam::123456789012:policy/Own", "arn:aws:iam::123456789012:policy/Own"),
    ])
    def test_a_ceiling_is_a_short_form_a_name_or_an_arn(self, flag, expected):
        plan, _ = plan_from_flags(sessions(), permission=flag)
        assert plan.roles[0].policy_arn == expected

    def test_organizational_units_sharing_a_ceiling_share_one_role(self):
        plan, _ = plan_from_flags(sessions(), management="org-management", ous=[
            "ou-abcd-dev00000=poweruser", "ou-abcd-preprod0=readonly", "ou-abcd-prod0000=readonly"])
        assert plan.target == "organization" and plan.profile == "org-management" and plan.call_as == "SELF"
        assert [(r.name, r.ous) for r in plan.roles] == [
            ("CactusPowerUserAccess", ["ou-abcd-dev00000"]),
            ("CactusReadOnlyAccess", ["ou-abcd-preprod0", "ou-abcd-prod0000"]),
        ]
        # Several roles: the client is told what to map its profiles to, and nothing is decided for it.
        assert client_settings(plan) == {}
        assert '"profile-glob": CactusReadOnlyAccess' in client_settings_text(plan)

    def test_an_account_that_is_not_the_management_one_deploys_as_a_delegated_administrator(self):
        """Nothing to pass: the caller's account against the organization's own says which it is."""
        plan, notes = plan_from_flags(sessions(account="999988887777"), management="cfn-admin",
                                      ous=["r-abcd=readonly"])
        assert plan.call_as == "DELEGATED_ADMIN"
        assert "delegated CloudFormation administrator" in notes[-1]
        plan, notes = plan_from_flags(sessions(), management="org-management", ous=["r-abcd=readonly"])
        assert plan.call_as == "SELF" and "Organization o-abcdefghij" in notes[-1]

    def test_the_role_can_be_named(self):
        plan, _ = plan_from_flags(sessions(), permission="my-sandbox=readonly", role="AgentSandbox")
        assert plan.roles[0].name == "AgentSandbox" and plan.roles[0].stack_name == "cactus-AgentSandbox"
        assert client_settings(plan) == {"role_name": "AgentSandbox"}
        with pytest.raises(SetupError, match="names one role"):
            plan_from_flags(sessions(), management="m", ous=["r-abcd=readonly", "ou-abcd-dev00000=poweruser"],
                            role="AgentSandbox")

    def test_one_ceiling_everywhere_keeps_the_default_role_name(self):
        plan, _ = plan_from_flags(sessions(), management="org-management",
                                  ous=["r-abcd=poweruser"], org="acme")
        assert [(r.name, r.ous) for r in plan.roles] == [("CactusAgentRole", ["r-abcd"])]
        assert plan.client_org == "acme" and client_settings(plan) == {"role_name": "CactusAgentRole"}

    def test_the_permission_set_can_be_named_when_it_is_not_the_one_signed_in_with(self):
        plan, notes = plan_from_flags(sessions(arn="arn:aws:iam::111122223333:user/deployer"),
                                      management="org-management", ous=["r-abcd=readonly"],
                                      trust="Developers")
        assert plan.roles[0].permission_set == "Developers"
        assert not any("Permission set" in note for note in notes)  # nothing was guessed

    def test_athena_reads_the_organization_id_from_the_deploying_profile(self):
        plan, notes = plan_from_flags(sessions(), management="org-management", ous=["r-abcd=readonly"],
                                      athena="org-logging=my-org-trail")
        assert plan.athena.profile == "org-logging" and plan.athena.cloudtrail_bucket == "my-org-trail"
        assert plan.athena.organization_id == "o-abcdefghij"
        assert "Organization o-abcdefghij, from profile org-management." in notes
        athena = client_settings(plan)["logging_account"]["athena"]
        assert athena["enabled"] is True and athena["organization_id"] == "o-abcdefghij"
        # Without a profile of its own, the trail's account is the deploying one.
        plan, _ = plan_from_flags(sessions(), permission="solo=readonly", athena="my-trail")
        assert plan.athena.profile == "solo"

    @pytest.mark.parametrize("flags, match", [
        ({}, "nothing to deploy"),
        ({"permission": "a=readonly", "management": "b"}, "one or the other"),
        ({"permission": "a=readonly", "ous": ["r-abcd=readonly"]}, "-m <management profile>"),
        ({"management": "b"}, "needs at least one -o"),
        ({"management": "b", "ous": ["ou-../../etc=readonly"]}, "organizational unit id"),
        ({"management": "b", "ous": ["r-abcd=readonly", "r-abcd=poweruser"]}, "two ceilings"),
        ({"permission": "my sandbox=readonly"}, "AWS profile name"),
        ({"permission": "a=Not A Policy!"}, "the ceiling"),
        # The policy is never guessed: it is the role's own, the most a session there can ever do.
        ({"permission": "my-sandbox"}, "-p my-sandbox=POLICY"),
        ({"management": "b", "ous": ["r-abcd"]}, "-o r-abcd=POLICY"),
        ({"permission": "a=readonly", "trust": "x" * 40}, "-t must be the name"),
        ({"permission": "a=readonly", "trust": "arn:aws:iam::1:role/x"}, "IAM role or user ARN"),
        ({"permission": "a=readonly", "org": "../acme"}, "--org"),
        ({"permission": "a=readonly", "athena": "UPPER"}, "the bucket"),
        ({"permission": "a=readonly", "role": "bad name"}, "-r must be an IAM role name"),
    ])
    def test_flags_that_contradict_each_other_or_are_invalid(self, flags, match):
        with pytest.raises(SetupError, match=re.escape(match)):
            plan_from_flags(sessions(), **flags)

    def test_a_caller_that_is_not_an_identity_center_session_is_trusted_as_itself(self):
        plan, notes = plan_from_flags(sessions(arn="arn:aws:iam::111122223333:user/deployer"),
                                      permission="my-sandbox=readonly")
        assert plan.roles[0].trusted_arn == "arn:aws:iam::111122223333:user/deployer"
        assert any("not an IAM Identity Center session" in note for note in notes)
        plan, _ = plan_from_flags(sessions(arn="arn:aws:sts::111122223333:assumed-role/Deployer/me"),
                                  management="org-management", ous=["r-abcd=readonly"])
        # In an organization the role is in every account: its own principal there.
        assert plan.roles[0].trusted_arn == "arn:aws:iam::*:role/Deployer"
        assert plan.roles[0].parameters()["TrustedPrincipalArn"] == "arn:aws:iam::*:role/Deployer"

    def test_the_trust_can_be_an_arn_with_wildcards(self):
        plan, _ = plan_from_flags(sessions(), permission="my-sandbox=readonly", trust="arn:aws:iam::*:role/Dev*")
        assert plan.roles[0].trusted_arn == "arn:aws:iam::*:role/Dev*" and plan.roles[0].permission_set == ""
        assert "principals arn:aws:iam::*:role/Dev*" in "\n".join(describe_plan(plan))

    def test_a_ceiling_from_a_policy_file(self, tmp_path):
        policy = tmp_path / "lambda-dev.json"
        policy.write_text('{"Version": "2012-10-17",\n "Statement": [{"Effect": "Allow", "Action": "lambda:*", '
                          '"Resource": "*"}]}')
        plan, _ = plan_from_flags(sessions(), permission=f"my-sandbox={policy}")
        params = plan.roles[0].parameters()
        assert params["CeilingPolicyDocument"].startswith('{"Version":"2012-10-17","Statement"')
        assert params["RolePolicyArn"].startswith("arn:aws:iam::aws:policy/")  # unused, still valid
        assert "CactusAgentRole-Ceiling" in "\n".join(describe_plan(plan))
        plan, _ = plan_from_flags(sessions(), management="org-management", ous=[f"r-abcd={policy}", "ou-abcd-x1234567=readonly"])
        assert sorted(r.name for r in plan.roles) == ["CactusReadOnlyAccess", "Cactuslambdadev"]
        policy.write_text('{"Statement": []}')
        with pytest.raises(SetupError, match="with a Statement"):
            plan_from_flags(sessions(), permission=f"my-sandbox={policy}")

    def test_a_profile_without_a_region_is_asked_about_never_given_one(self):
        asked = []
        plan, _ = plan_from_flags(sessions(region_name=None), permission="my-sandbox=readonly",
                                  ask=lambda q: asked.append(q) or "us-east-1")
        assert plan.region == "us-east-1" and "my-sandbox has no region" in asked[0]
        # Nothing to ask on (a script, --yes), or an answer that is not a region.
        with pytest.raises(SetupError, match="no region for profile my-sandbox"):
            plan_from_flags(sessions(region_name=None), permission="my-sandbox=readonly")
        with pytest.raises(SetupError, match="not an AWS region"):
            plan_from_flags(sessions(region_name=None), permission="my-sandbox=readonly", ask=lambda q: "Europe")
        # --region says it outright, and then nothing is asked or reported.
        plan, notes = plan_from_flags(sessions(region_name=None), permission="my-sandbox=readonly",
                                      region="us-east-1", ask=lambda q: pytest.fail("--region was given"))
        assert plan.region == "us-east-1" and not any("Region" in note for note in notes)

    def test_athena_outside_an_organization_says_what_to_do(self):
        with pytest.raises(SetupError, match="use a setup file"):
            plan_from_flags(sessions(organization=None), permission="my-sandbox=readonly", athena="my-trail")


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

    def delete_stack(self, StackName):
        self.calls.append(("delete_stack", StackName))
        del self.stacks[StackName]

    def get_waiter(self, name):
        return SimpleNamespace(wait=lambda **kwargs: self.calls.append(("wait", name, kwargs["StackName"])))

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

    def test_a_stack_whose_first_creation_failed_is_created_again(self):
        # CloudFormation refuses to update a stack in ROLLBACK_COMPLETE: setup deletes it first.
        plan = load_setup(EXAMPLES / "developer.yaml")
        cfn = FakeCfn(stacks={"cactus-CactusAgentRole": "ROLLBACK_COMPLETE"})
        deploy.deploy(plan, factory({"my-sandbox": cfn}), sleep=lambda _: None)
        assert [c[:2] for c in cfn.calls] == [("delete_stack", "cactus-CactusAgentRole"),
                                              ("wait", "stack_delete_complete"),
                                              ("create_stack", "cactus-CactusAgentRole")]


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

    def test_the_flags_deploy_without_a_file_after_the_user_confirms(self, monkeypatch, capsys):
        monkeypatch.setattr("boto3.Session", lambda profile_name=None, region_name=None: FakeSession())
        deployed = []
        monkeypatch.setattr(deploy, "deploy", lambda plan, *a, **k: deployed.append(plan))
        monkeypatch.setattr("builtins.input", lambda _: "y")
        assert cli.main(["setup", "-p", "my-sandbox=readonly"]) == 0
        [plan] = deployed
        assert plan.target == "account" and plan.roles[0].policy_arn.endswith("/ReadOnlyAccess")
        out = capsys.readouterr().out
        assert "Permission set Developers" in out and "assumable from permission set Developers" in out

    def test_a_file_and_the_flags_are_not_mixed(self, capsys):
        assert cli.main(["setup", str(EXAMPLES / "developer.yaml"), "-p", "my-sandbox"]) == 1
        assert "use the file or the flags" in capsys.readouterr().err

    def test_org_is_the_one_flag_a_file_takes(self, tmp_path, monkeypatch, capsys):
        """Where the client settings go is the reader's business, not the deployment's."""
        monkeypatch.setattr(deploy, "deploy", lambda *a, **k: None)
        monkeypatch.setattr(cli.Config, "load", lambda **k: SimpleNamespace(orgs_dir=tmp_path))
        assert cli.main(["setup", str(EXAMPLES / "developer.yaml"), "--org", "acme", "--yes"]) == 0
        assert (tmp_path / "acme.yaml").exists()
        assert "acme" in capsys.readouterr().out

    def test_declining_the_plan_deploys_nothing(self, monkeypatch):
        monkeypatch.setattr(deploy, "deploy", lambda *a, **k: pytest.fail("declined"))
        monkeypatch.setattr("builtins.input", lambda _: "n")
        assert cli.main(["setup", str(EXAMPLES / "developer.yaml")]) == 1


def test_the_remote_trust_is_a_role_arn_of_one_account(tmp_path):
    from cactus.deploy import SetupError, load_setup

    base = {"target": "account", "profile": "dev", "region": "eu-west-1", "roles": [{"name": "CactusDev", "policy": "PowerUserAccess",
                                                              "permission_set": "Developers"}]}
    good = tmp_path / "good.yaml"
    good.write_text(yaml.safe_dump({**base, "roles": [{**base["roles"][0],
                                   "remote_trust": "arn:aws:iam::123456789012:role/cactus-remote-InstanceRole-X"}]}))
    assert load_setup(good).roles[0].parameters()["RemoteTrustedRoleArn"].endswith("InstanceRole-X")
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump({**base, "roles": [{**base["roles"][0], "remote_trust": "arn:aws:iam::*:role/*"}]}))
    with pytest.raises(SetupError, match="remote_trust"):
        load_setup(bad)
