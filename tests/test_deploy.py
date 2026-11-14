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
        "roles": [{"name": "CactusDev", "policy": "PowerUserAccess", "trust": "Developers",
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
        role = {k: v for k, v in minimal()["roles"][0].items() if k not in ("policy", "trust")}
        setup = tmp_path / "setup.yaml"
        setup.write_text(yaml.safe_dump(minimal(roles=[{**role, "policy_file": "ceiling.json",
                                                        "trust": "arn:aws:iam::*:role/Ops"}])))
        [spec] = load_setup(setup).roles
        assert spec.trusted_arn == "arn:aws:iam::*:role/Ops" and spec.policy_document.startswith('{"Statement"')
        with pytest.raises(SetupError, match="one of them"):
            parse_setup(minimal(roles=[{**minimal()["roles"][0], "policy_file": "x.json"}]))
        with pytest.raises(SetupError, match="give trust"):
            parse_setup(minimal(roles=[{**role, "policy": "PowerUserAccess"}]))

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
        ({"trust": "x" * 40}, "trust"),
        ({"trust": None, "permission_set": "Developers"}, "unknown keys permission_set"),  # trust's earlier name
        ({"escalation_guard": "low"}, "unknown keys"),  # the role has no level: only sts:AssumeRole* is denied
        ({"ous": []}, "ous"),
        ({"ous": ["ou-../../etc"]}, "ous"),
        ({"require_source_identity": "yes"}, "true or false"),
        # The policy a session starts with is the user's own, not the deployment's.
        ({"session_policy": "ReadOnlyAccess"}, "unknown keys"),
        ({"profiles": ["../x"]}, "profiles"),
    ])
    def test_invalid_roles_are_refused(self, change, match):
        role = {k: v for k, v in {**minimal()["roles"][0], **change}.items() if v is not None}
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


REMOTE_ARN = "arn:aws:iam::123456789012:role/cactus-remote-InstanceRole-X"


class TestRemoteTrust:
    """Remote sessions, the role way: the instances' role made first, or found roles updated to trust it."""

    def test_the_setup_file_names_a_profile_or_a_role(self):
        plan = parse_setup(minimal(remote=REMOTE_ARN))
        assert plan.remote is None and plan.roles[0].parameters()["RemoteTrustedRoleArn"] == REMOTE_ARN
        plan = parse_setup(minimal(remote="my-ec2"))
        assert (plan.remote.profile, plan.remote.role, plan.remote.region) == ("my-ec2", "CactusRemoteHost", None)
        assert parse_setup(minimal(remote="my-ec2=AcmeAgents")).remote.role == "AcmeAgents"
        assert parse_setup(minimal(remote={"profile": "my-ec2", "role": "AcmeAgents"})).remote.role == "AcmeAgents"
        assert plan.roles[0].remote_trust == ""  # filled in once the role exists (deploy)
        assert parse_setup(minimal(remote={"profile": "my-ec2", "region": "eu-south-1"})).remote.region == "eu-south-1"
        for bad in ("arn:aws:iam::*:role/*", {"profile": "my-ec2", "zone": "a"}, 12, "my-ec2=bad name", "=Role"):
            with pytest.raises(SetupError, match="remote"):
                parse_setup(minimal(remote=bad))
        role = minimal()["roles"][0]
        with pytest.raises(SetupError, match="unknown keys remote_trust"):
            parse_setup(minimal(roles=[{**role, "remote_trust": REMOTE_ARN}]))

    def test_the_flag_puts_the_instances_role_first_in_the_plan(self):
        plan, _ = plan_from_flags(sessions(), permission="my-sandbox=poweruser", remote="my-ec2=AcmeAgents")
        assert (plan.remote.profile, plan.remote.role) == ("my-ec2", "AcmeAgents")
        text = "\n".join(describe_plan(plan))
        assert "role AcmeAgents for the remote instances" in text
        assert text.index("cactus-remote") < text.index("cactus-CactusAgentRole") and "may assume CactusAgentRole" in text
        plan, _ = plan_from_flags(sessions(), permission="my-sandbox=poweruser", remote=REMOTE_ARN)
        assert plan.remote is None and REMOTE_ARN in "\n".join(describe_plan(plan))

    def test_deploy_makes_the_instances_role_then_the_roles_that_trust_it(self):
        plan = parse_setup(minimal(target="account", remote="my-ec2=AcmeAgents",
                                   roles=[{"name": "CactusDev", "policy": "PowerUserAccess", "trust": "Dev"}]))
        roles_cfn, remote_cfn = FakeCfn(), RemoteCfn()
        clients = {"mgmt": roles_cfn, "my-ec2": remote_cfn}
        deploy.deploy(plan, lambda profile_name=None, region_name=None: AwsSession(clients[profile_name]),
                      sleep=lambda _: None)
        [(_, name, request)] = [c for c in remote_cfn.calls if c[0] == "create_stack"]
        assert name == "cactus-remote"
        assert request["Parameters"] == [{"ParameterKey": "RoleName", "ParameterValue": "AcmeAgents"},
                                         {"ParameterKey": "CactusRoleArns",
                                          "ParameterValue": "arn:aws:iam::*:role/CactusDev"}]
        [(_, _, role)] = [c for c in roles_cfn.calls if c[0] == "create_stack"]
        params = {p["ParameterKey"]: p["ParameterValue"] for p in role["Parameters"]}
        assert params["RemoteTrustedRoleArn"] == REMOTE_ARN

    def test_the_instances_role_keeps_the_roles_it_could_assume(self):
        cfn = RemoteCfn(allowed="arn:aws:iam::*:role/CactusOld")
        deploy.deploy_remote_host(AwsSession(cfn), ["CactusNew"], sleep=lambda _: None)
        [(_, _, request)] = [c for c in cfn.calls if c[0] == "update_stack"]
        assert request["Parameters"][1]["ParameterValue"] == ("arn:aws:iam::*:role/CactusNew,"
                                                              "arn:aws:iam::*:role/CactusOld")

    def test_the_instances_role_is_never_renamed(self):
        """The cactus roles trust it by its ARN: a new name would leave them trusting a role that is gone."""
        cfn = RemoteCfn(allowed="arn:aws:iam::*:role/CactusOld", role="CactusRemoteHost")
        with pytest.raises(SetupError, match="PROFILE=CactusRemoteHost"):
            deploy.deploy_remote_host(AwsSession(cfn), ["CactusNew"], sleep=lambda _: None, role_name="Other")
        assert not cfn.calls

    def test_roles_are_found_by_their_parameters(self):
        role_params = [{"ParameterKey": k, "ParameterValue": "x"} for k in ("RoleName", "PermissionSetName",
                                                                              "RolePolicyArn")]
        cfn = FindCfn(
            stacks=[{"StackName": "cactus-CactusDev", "StackStatus": "CREATE_COMPLETE", "Parameters": role_params},
                    {"StackName": "StackSet-cactus-CactusOrg-1234", "StackStatus": "CREATE_COMPLETE",
                     "Parameters": role_params},
                    {"StackName": "other", "StackStatus": "CREATE_COMPLETE", "Parameters": []},
                    {"StackName": "cactus-Gone", "StackStatus": "ROLLBACK_COMPLETE", "Parameters": role_params}],
            stack_sets={"cactus-CactusOrg": {"Parameters": role_params + [
                {"ParameterKey": "RemoteTrustedRoleArn", "ParameterValue": REMOTE_ARN}],
                "PermissionModel": "SERVICE_MANAGED", "AutoDeployment": {"Enabled": True}},
                "unrelated": {"Parameters": []}})
        found, notes = deploy.find_roles(AwsSession(cfn), "dev")
        assert [(r.kind, r.name, r.remote_trust) for r in found] == [("stack", "cactus-CactusDev", ""),
                                                                    ("StackSet", "cactus-CactusOrg", REMOTE_ARN)]
        assert found[1].settings == {"PermissionModel": "SERVICE_MANAGED", "AutoDeployment": {"Enabled": True}}
        assert "StackSet-cactus-CactusOrg-1234" in notes[0]  # its StackSet's to update, never the stack itself

    def test_only_the_trust_changes(self):
        role = deploy.DeployedRole("stack", "cactus-CactusDev", "CactusDev", "dev", "eu-west-1", "",
                                   ["RoleName", "PermissionSetName", "RolePolicyArn", "Retired"])
        cfn = FakeCfn(stacks={"cactus-CactusDev": "CREATE_COMPLETE"})
        deploy.trust_remote(AwsSession(cfn), role, REMOTE_ARN, sleep=lambda _: None)
        [(_, _, request)] = cfn.calls
        assert request["Parameters"] == [{"ParameterKey": "RoleName", "UsePreviousValue": True},
                                         {"ParameterKey": "PermissionSetName", "UsePreviousValue": True},
                                         {"ParameterKey": "RolePolicyArn", "UsePreviousValue": True},
                                         {"ParameterKey": "RemoteTrustedRoleArn", "ParameterValue": REMOTE_ARN}]
        stack_set = deploy.DeployedRole("StackSet", "cactus-CactusOrg", "CactusOrg", "mgmt", "eu-west-1", "",
                                        ["RoleName"], "DELEGATED_ADMIN", {"PermissionModel": "SERVICE_MANAGED"})
        cfn = FakeCfn(stack_sets={"cactus-CactusOrg": []})
        deploy.trust_remote(AwsSession(cfn), stack_set, REMOTE_ARN, sleep=lambda _: None)
        [(_, _, request)] = cfn.calls
        assert request["CallAs"] == "DELEGATED_ADMIN" and request["PermissionModel"] == "SERVICE_MANAGED"
        assert request["Parameters"][-1] == {"ParameterKey": "RemoteTrustedRoleArn", "ParameterValue": REMOTE_ARN}

    def test_setup_remote_asks_before_each_role(self, monkeypatch, capsys, tmp_path):
        from cactus import remote

        found = [deploy.DeployedRole("stack", "cactus-A", "CactusA", "my-ec2", "eu-west-1", "", []),
                 deploy.DeployedRole("StackSet", "cactus-B", "CactusB", "mgmt", "eu-west-1", "", []),
                 deploy.DeployedRole("stack", "cactus-C", "CactusC", "my-ec2", "eu-west-1", REMOTE_ARN, [])]
        monkeypatch.setattr(remote, "aws_session", lambda profile, region: SimpleNamespace(
            profile=profile, region_name="eu-west-1", client=lambda service: FakeCfn()))
        monkeypatch.setattr(deploy, "find_roles", lambda session, profile: (
            [r for r in found if r.profile == profile], []))
        deployed = []
        monkeypatch.setattr(remote, "setup", lambda profile, region, names, role: deployed.append((names, role)) or {
            "InstanceRoleArn": REMOTE_ARN, "InstanceProfileArn": "arn:aws:iam::123456789012:instance-profile/x"})
        updated = []
        monkeypatch.setattr(deploy, "trust_remote", lambda session, role, arn: updated.append((session.profile, role.name)))
        answers = iter(["y", "n", "y"])  # the instances' role, cactus-A, cactus-B
        monkeypatch.setattr("builtins.input", lambda _: next(answers))
        config = tmp_path / "cactus.yaml"
        config.write_text("remote:\n  profile: my-ec2\n")
        assert cli.main(["setup", "remote", "-c", str(config), "--roles-in", "mgmt"]) == 0
        assert deployed == [(["CactusA", "CactusAgentRole", "CactusB", "CactusC"], "CactusRemoteHost")]
        assert updated == [("mgmt", "cactus-B")]  # cactus-A declined, cactus-C already trusts it
        assert "cactus-C" in capsys.readouterr().out


class AwsSession:
    """A boto3.Session stand-in for the role way: one CloudFormation client, who the profile is."""

    def __init__(self, cfn, region_name="eu-west-1"):
        self.cfn, self.region_name = cfn, region_name

    def client(self, service):
        if service == "sts":
            return SimpleNamespace(get_caller_identity=lambda: {"Arn": "arn:aws:sts::123456789012:assumed-role/r/x"})
        return self.cfn


class RemoteCfn(FakeCfn):
    """The instances' stack: its parameter and its outputs once created."""

    def __init__(self, allowed=None, role=None):
        super().__init__(stacks={"cactus-remote": "CREATE_COMPLETE"} if allowed else None)
        self.allowed, self.role = allowed, role

    def describe_stacks(self, StackName):
        described = super().describe_stacks(StackName)["Stacks"][0]
        described["Parameters"] = [{"ParameterKey": "CactusRoleArns", "ParameterValue": self.allowed or ""}]
        if self.role:
            described["Parameters"].append({"ParameterKey": "RoleName", "ParameterValue": self.role})
        described["Outputs"] = [{"OutputKey": "InstanceRoleArn", "OutputValue": REMOTE_ARN}]
        return {"Stacks": [described]}


class FindCfn:
    """Stacks and StackSets to list; a delegated administrator's view is refused."""

    def __init__(self, stacks, stack_sets):
        self.stacks, self.stack_sets = stacks, stack_sets

    def get_paginator(self, name):
        def paginate(**kwargs):
            if name == "describe_stacks":
                return [{"Stacks": self.stacks}]
            if kwargs["CallAs"] == "DELEGATED_ADMIN":
                raise error("ValidationError", "Account is not a registered delegated administrator")
            return [{"Summaries": [{"StackSetName": n} for n in self.stack_sets]}]
        return SimpleNamespace(paginate=paginate)

    def describe_stack_set(self, StackSetName, CallAs):
        return {"StackSet": self.stack_sets[StackSetName]}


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