"""profile_session (ssologin.py): a host profile's credentials resolved as the AWS CLI resolves them, its cache included."""

import hashlib
import json

import boto3
import pytest
from botocore.exceptions import BotoCoreError

from cactus import ssologin

START_URL = "https://acme.awsapps.com/start"


@pytest.fixture
def sso_profile(tmp_path, monkeypatch):
    """An SSO profile with no sign-in token at all (HOME is empty): only a cached role credential can answer."""
    aws = tmp_path / ".aws"
    aws.mkdir()
    (aws / "config").write_text(f"[profile dev]\nsso_start_url = {START_URL}\nsso_region = eu-west-1\n"
                                "sso_account_id = 123456789012\nsso_role_name = Dev\nregion = eu-west-1\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(aws / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(aws / "credentials"))
    for name in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    cache = tmp_path / "cli-cache"
    monkeypatch.setattr(ssologin, "CLI_CACHE_DIR", cache)
    return cache


def cached(cache, access_key, expiration):
    """What `aws` leaves in ~/.aws/cli/cache after GetRoleCredentials, under botocore's own key for the profile."""
    key = hashlib.sha1(json.dumps({"accountId": "123456789012", "roleName": "Dev", "startUrl": START_URL},  # nosec B324
                                  sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    cache.mkdir(exist_ok=True)
    (cache / f"{key}.json").write_text(json.dumps({"ProviderType": "sso", "Credentials": {
        "AccessKeyId": access_key, "SecretAccessKey": "secret", "SessionToken": "token", "Expiration": expiration}}))  # fake  # pragma: allowlist secret


def test_the_clis_cached_role_credentials_are_used_while_they_last(sso_profile):
    cached(sso_profile, "ASIACACHED", "2999-01-01T00:00:00Z")
    assert ssologin.profile_session("dev").get_credentials().access_key == "ASIACACHED"
    # boto3 alone keeps no such cache: with the sign-in token gone it has nothing, while `aws` still works.
    with pytest.raises(BotoCoreError):  # resolved when first used: the SSO provider's credentials are deferred
        boto3.Session(profile_name="dev").get_credentials().get_frozen_credentials()


def test_expired_cached_credentials_are_not_used(sso_profile):
    cached(sso_profile, "ASIAOLD", "2000-01-01T00:00:00Z")
    with pytest.raises(BotoCoreError):
        ssologin.profile_session("dev").get_credentials().get_frozen_credentials()


def test_a_stand_in_session_is_returned_as_it_is(monkeypatch):
    monkeypatch.setattr(boto3, "Session", lambda profile_name=None, region_name=None: ("fake", profile_name, region_name))
    assert ssologin.profile_session("dev", "eu-west-1") == ("fake", "dev", "eu-west-1")
