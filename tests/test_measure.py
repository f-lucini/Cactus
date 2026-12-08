"""session.measure_layers: the start form's meter of the session layer, worked out as a start does."""

import json
from types import SimpleNamespace

import pytest

from cactus import credsd
from cactus import session as session_module
from cactus.config import Config, EscalationConfig, Layout, PoliciesConfig, PolicySpec
from cactus.devcontainer import workspace_hash
from cactus.policies import INLINE_POLICY_MAX_CHARS, save_grant
from cactus.session import measure_layers


@pytest.fixture
def aws(monkeypatch):
    """Profiles with an account and no IAM: Cactus's own policies need none. Counts the STS calls."""
    calls = {"sts": 0, "iam": 0}
    session_module._MEASURE_CACHE.clear()

    def identity():
        calls["sts"] += 1
        return {"Account": "123456789012", "Arn": "arn:aws:sts::123456789012:assumed-role/Dev/jane.doe"}

    def client(name):
        calls["iam"] += 1
        raise AssertionError(f"no {name} client expected")

    sts = SimpleNamespace(meta=SimpleNamespace(service_model=SimpleNamespace(service_name="sts")),
                          get_caller_identity=identity)
    monkeypatch.setattr(session_module.Session, "_available_profiles", staticmethod(lambda: ["dev-a", "dev-b"]))
    monkeypatch.setattr(session_module, "profile_session",
                        lambda profile, region=None: SimpleNamespace(region_name="eu-west-1", client=client))
    monkeypatch.setattr(session_module, "sts_client", lambda boto_session, region: sts)
    # Not the host's AWS config (an AWS Credential Daemon source): a test names one when it wants it.
    monkeypatch.setattr(session_module.Session, "_profile_config", staticmethod(lambda profile: {}))
    return calls


def _measure(config, tmp_path, workspace=None, **kwargs):
    return measure_layers(config, workspace, Layout(tmp_path / ".cactus"), **kwargs)


def test_readonly_is_measured_without_iam(aws, tmp_path):
    [found] = _measure(Config(profiles=["dev-a"]), tmp_path)
    assert found["error"] is None and not found["role"]
    assert found["used"] + found["room"] == INLINE_POLICY_MAX_CHARS
    assert 0 < found["room"] < INLINE_POLICY_MAX_CHARS
    assert aws == {"sts": 1, "iam": 0}


def test_the_account_is_read_once_in_a_while(aws, tmp_path):
    config = Config(profiles=["dev-a"])
    _measure(config, tmp_path)
    _measure(config, tmp_path)
    assert aws["sts"] == 1


def test_a_glob_is_measured_per_profile(aws, tmp_path):
    found = _measure(Config(profiles=["dev-*"]), tmp_path)
    assert [m["profile"] for m in found] == ["dev-a", "dev-b"]


def test_a_role_counts_its_inline_policy_and_its_arns(aws, tmp_path):
    [found] = _measure(Config(profiles=["dev-a"], role_name="CactusAgentRole"), tmp_path)
    assert found["role"] and found["error"] is None and found["escalates"] == []
    assert found["used"] + found["room"] == INLINE_POLICY_MAX_CHARS and found["named"] == 1
    assert found["guard_layers"] == 0  # the denies fit its inline policy


def _at(level, managed, **kwargs):
    return Config(profiles=["dev-a"], escalation_guard=EscalationConfig.for_session(level),
                  policies=PoliciesConfig(default=PolicySpec(managed=managed)), **kwargs)


def test_the_guards_own_layers_take_their_denies_on_scoped_credentials(aws, tmp_path):
    """A guard's level leaves the session layer alone while its own layers have room; a role's inline policy not."""
    [off] = _measure(_at("off", ["unrestricted"]), tmp_path, guard_chosen=True)
    [high] = _measure(_at("high", ["unrestricted"]), tmp_path, guard_chosen=True)
    assert off["used"] == high["used"] and high["guard_used"] > off["guard_used"]
    # What readonly cannot allow is not denied at all (policies.fit_denies): only the rest takes guard room.
    [readonly_off] = _measure(_at("off", ["readonly"]), tmp_path, guard_chosen=True)
    [readonly_high] = _measure(_at("high", ["readonly"]), tmp_path, guard_chosen=True)
    [unrestricted_high] = [high]
    assert readonly_off["used"] == readonly_high["used"]
    assert readonly_high["guard_used"] < unrestricted_high["guard_used"]
    [role_off] = _measure(_at("off", ["readonly"], role_name="CactusAgentRole"), tmp_path, guard_chosen=True)
    [role_high] = _measure(_at("high", ["readonly"], role_name="CactusAgentRole"), tmp_path, guard_chosen=True)
    assert role_high["used"] > role_off["used"]


def _custom(tmp_path, actions):
    inline = tmp_path / "mine.json"
    inline.write_text(json.dumps({"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": actions, "Resource": "*"}]}))
    return PoliciesConfig(default=PolicySpec(managed=[], inline_file=inline))


@pytest.mark.parametrize("role_name", [None, "CactusAgentRole"])
def test_escalation_is_read_from_the_statements_not_the_names(aws, tmp_path, role_name):
    """A custom policy with iam:* escalates like AdministratorAccess does: the start raises the guard for it."""
    [found] = _measure(Config(profiles=["dev-a"], role_name=role_name, policies=_custom(tmp_path, ["iam:*"])), tmp_path)
    assert found["error"] is None and "iam:PassRole" in found["escalates"]
    [plain] = _measure(Config(profiles=["dev-a"], role_name=role_name, policies=_custom(tmp_path, ["s3:GetObject"])),
                       tmp_path)
    assert plain["escalates"] == []


@pytest.mark.parametrize("role_name", [None, "CactusAgentRole"])
def test_escalation_does_not_depend_on_the_guards_level(aws, tmp_path, role_name):
    """Read before the guard's own denies: at medium they take the actions back, and the form's warning went away."""
    found = {level: _measure(Config(profiles=["dev-a"], role_name=role_name, policies=_custom(tmp_path, ["iam:*"]),
                                    escalation_guard=EscalationConfig.for_session(level)), tmp_path,
                             guard_chosen=True)[0]["escalates"]
             for level in ("off", "low", "medium", "high")}
    assert found["off"] and all(actions == found["off"] for actions in found.values())


def test_saved_grants_take_room(aws, tmp_path):
    workspace = tmp_path / "project"
    workspace.mkdir()
    config = Config(profiles=["dev-a"])
    [before] = _measure(config, tmp_path, str(workspace))
    save_grant(Layout(tmp_path / ".cactus").workspace_policy_file(workspace_hash(str(workspace.resolve())), "dev-a"),
               [{"Effect": "Allow", "Action": "s3:PutObject", "Resource": "arn:aws:s3:::acme-bucket/*"}])
    [after] = _measure(config, tmp_path, str(workspace))
    assert after["grants"] == 1 and after["used"] > before["used"]


def test_what_does_not_fit_says_why(aws, tmp_path):
    inline = tmp_path / "big.json"
    inline.write_text(json.dumps({"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": f"s3:GetObject{n}", "Resource": f"arn:aws:s3:::acme-bucket-{n}/*"}
        for n in range(40)]}))
    config = Config(profiles=["dev-a"], policies=PoliciesConfig(default=PolicySpec(managed=["readonly"],
                                                                                   inline_file=inline)))
    [found] = _measure(config, tmp_path)
    assert found["error"] and found["used"] is None


def _daemon(monkeypatch, boundary, command_tail=""):
    """The profile served by AWS Credential Daemon (tests/test_credsd.py's fake `creds`)."""
    from tests.test_credsd import CREDS, FakeCreds, profile

    fake = FakeCreds(boundary)
    monkeypatch.setattr(credsd.subprocess, "run", fake)
    monkeypatch.setattr(session_module.Session, "_profile_config",
                        staticmethod(lambda name: profile(f"{CREDS} get --credential w{command_tail}")))
    return fake


def test_a_daemon_boundary_leaves_the_guards_one_layer(aws, tmp_path, monkeypatch):
    """As at a start (Session._credential_daemon): the boundary takes one of STS's three layers."""
    from tests.test_credsd import BOUNDARY

    config = _at("high", ["unrestricted"], destructive_guard="on")
    [plain] = _measure(config, tmp_path, guard_chosen=True)
    fake = _daemon(monkeypatch, BOUNDARY)
    [served] = _measure(config, tmp_path, guard_chosen=True)
    assert plain["error"] is None and served["error"] is None
    assert plain["guard_layers"] == 2 and served["guard_layers"] == 1
    assert plain["guard_room"] == 2 and served["guard_room"] == 1  # the meter's scale: one layer left to the guards
    assert served["used"] > plain["used"]  # what the second guard layer held spills into the session layer
    _measure(config, tmp_path, guard_chosen=True)
    assert len(fake.calls) == 1  # the boundary is read once in a while, not at every change of the form


def test_a_daemon_leaving_too_few_layers_is_the_error(aws, tmp_path, monkeypatch):
    from tests.test_credsd import BOUNDARY

    _daemon(monkeypatch, BOUNDARY, f" --policy '{json.dumps(BOUNDARY)}'")
    [found] = _measure(_at("high", ["unrestricted"], destructive_guard="on"), tmp_path, guard_chosen=True)
    assert "AWS Credential Daemon adds 2 scoped layer" in found["error"] and found["used"] is None


def test_a_role_ignores_the_daemon_layers_but_not_its_refusal(aws, tmp_path, monkeypatch):
    from tests.test_credsd import BOUNDARY  # allows sts:GetScopedCredentials, not sts:AssumeRole

    _daemon(monkeypatch, BOUNDARY)
    [found] = _measure(Config(profiles=["dev-a"], role_name="CactusAgentRole"), tmp_path)
    assert "its boundary does not allow sts:AssumeRole" in found["error"]


def test_a_profile_s_own_guards_are_measured_as_a_start_applies_them(aws, tmp_path):
    """profile_guards: each profile's meter counts its own levels, the others the session's."""
    config = Config(profiles=["dev-a", "dev-b"], escalation_guard=EscalationConfig.for_session("off"),
                    policies=PoliciesConfig(default=PolicySpec(managed=["unrestricted"])),
                    profile_guards={"dev-b": {"escalation_guard": "high", "destructive_guard": "on"}})
    a, b = _measure(config, tmp_path, guard_chosen=True)
    [alone] = _measure(Config(profiles=["dev-b"], escalation_guard=EscalationConfig.for_session("high"),
                              destructive_guard="on", policies=PoliciesConfig(default=PolicySpec(managed=["unrestricted"]))),
                       tmp_path, guard_chosen=True)
    assert a["error"] is None and b["error"] is None
    assert b["guard_used"] > a["guard_used"]
    assert (b["used"], b["guard_used"], b["guard_layers"]) == (alone["used"], alone["guard_used"], alone["guard_layers"])


def test_a_profile_s_own_escalation_level_is_not_raised(aws, tmp_path):
    """An escalating policy raises the session's guard at a start, never a level the profile sets itself."""
    netadmin = PoliciesConfig(default=PolicySpec(managed=["netadmin"]))
    [raised] = _measure(Config(profiles=["dev-a"], policies=netadmin), tmp_path)
    [own] = _measure(Config(profiles=["dev-a"], policies=netadmin,
                            profile_guards={"dev-a": {"escalation_guard": "off"}}), tmp_path)
    [chosen] = _measure(Config(profiles=["dev-a"], policies=netadmin), tmp_path, guard_chosen=True)
    assert (own["used"], own["guard_used"]) == (chosen["used"], chosen["guard_used"])
    assert raised["guard_used"] + raised["used"] > own["guard_used"] + own["used"]


def test_an_escalating_policy_counts_the_raised_guard(aws, tmp_path):
    config = Config(profiles=["dev-a"], policies=PoliciesConfig(default=PolicySpec(managed=["netadmin"])))
    [raised] = _measure(config, tmp_path)
    [chosen] = _measure(config, tmp_path, guard_chosen=True)
    assert raised["error"] is None and chosen["error"] is None
    assert raised["used"] >= chosen["used"]
