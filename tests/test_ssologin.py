"""The SSO login watch: a warning half an hour before a login ends, a rotation once it is renewed (src/ssologin.py)."""

import hashlib
import json
from datetime import datetime, timedelta, timezone

from cactus import ssologin
from cactus.ssologin import LoginWatch, sso_login

NOW = datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc)
URL = "https://acme.awsapps.com/start"

CONFIG = {
    "profiles": {
        "legacy": {"sso_start_url": URL, "sso_account_id": "1", "sso_role_name": "Dev"},
        "dev": {"sso_session": "acme", "sso_account_id": "1", "sso_role_name": "Dev"},
        "prod": {"sso_session": "acme", "sso_account_id": "2", "sso_role_name": "Dev"},
        "chained": {"role_arn": "arn:aws:iam::3:role/x", "source_profile": "dev"},
        "keys": {"credential_process": "cat creds.json"},
    },
    "sso_sessions": {"acme": {"sso_start_url": URL, "sso_region": "eu-west-1"}},
}


def write_token(cache, key, expires, refreshable=False):
    token = {"startUrl": URL, "accessToken": "x", "expiresAt": expires.isoformat().replace("+00:00", "Z")}
    if refreshable:
        token.update(refreshToken="r", clientId="c", clientSecret="s",
                     registrationExpiresAt=(NOW + timedelta(days=60)).isoformat())
    cache.mkdir(exist_ok=True)
    # botocore's cache file name: SHA-1 as a name, not for security.
    (cache / (hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest() + ".json")).write_text(json.dumps(token))


def watch(tmp_path, profiles, events):
    return LoginWatch(profiles=profiles, config=lambda: CONFIG, cache_dir=tmp_path / "cache",
                      warn=lambda names, command, at: events.append(("warn", names, command)),
                      renewed=lambda names: events.append(("renewed", names)),
                      botocore_session=lambda name: None)


def test_what_a_profile_depends_on(tmp_path):
    cache = tmp_path / "cache"
    write_token(cache, URL, NOW + timedelta(hours=2))
    write_token(cache, "acme", NOW + timedelta(minutes=50), refreshable=True)
    legacy = sso_login("legacy", CONFIG, cache, NOW)
    assert legacy.key == URL and not legacy.refreshable and legacy.expires_at == NOW + timedelta(hours=2)
    chained = sso_login("chained", CONFIG, cache, NOW)  # through source_profile
    assert chained.key == "acme" and chained.profile == "dev" and chained.refreshable
    assert sso_login("keys", CONFIG, cache, NOW) is None  # not SSO: no end to watch
    assert sso_login("missing", CONFIG, cache, NOW) is None


def test_a_legacy_login_is_warned_about_once_half_an_hour_before_it_ends(tmp_path):
    events = []
    w = watch(tmp_path, ["legacy"], events)
    write_token(tmp_path / "cache", URL, NOW + timedelta(minutes=45))
    w.check(NOW)
    assert events == []
    w.check(NOW + timedelta(minutes=16))
    w.check(NOW + timedelta(minutes=17))
    assert events == [("warn", ["legacy"], "aws sso login --profile legacy")]


def test_a_new_login_after_the_warning_rotates_the_credentials(tmp_path):
    events = []
    w = watch(tmp_path, ["legacy"], events)
    write_token(tmp_path / "cache", URL, NOW + timedelta(minutes=10))
    w.check(NOW)
    write_token(tmp_path / "cache", URL, NOW + timedelta(hours=8))  # the user ran aws sso login
    w.check(NOW + timedelta(minutes=1))
    assert events == [("warn", ["legacy"], "aws sso login --profile legacy"), ("renewed", ["legacy"])]


def test_an_sso_session_that_refreshes_is_not_warned_about(tmp_path, monkeypatch):
    events, refreshed = [], []

    def refresh(botocore_session, profile):  # the login is still valid: botocore gets a new token
        refreshed.append(profile)
        write_token(tmp_path / "cache", "acme", NOW + timedelta(hours=1), refreshable=True)

    monkeypatch.setattr(ssologin, "refresh_early", refresh)
    write_token(tmp_path / "cache", "acme", NOW + timedelta(minutes=20), refreshable=True)
    watch(tmp_path, ["dev", "prod"], events).check(NOW)
    assert refreshed == ["dev"] and events == []


def test_an_sso_session_that_cannot_refresh_is_warned_about_once_for_all_its_profiles(tmp_path, monkeypatch):
    events, refreshed = [], []
    monkeypatch.setattr(ssologin, "refresh_early", lambda s, p: refreshed.append(p))  # the login is over
    write_token(tmp_path / "cache", "acme", NOW + timedelta(minutes=20), refreshable=True)
    w = watch(tmp_path, ["dev", "prod"], events)
    w.check(NOW)
    w.check(NOW + timedelta(minutes=1))
    assert events == [("warn", ["dev", "prod"], "aws sso login --profile dev")]
    assert refreshed == ["dev"]  # one attempt per token


def test_a_chained_profile_is_told_to_sign_in_with_the_profile_that_has_the_sso_settings(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(ssologin, "refresh_early", lambda s, p: None)
    write_token(tmp_path / "cache", "acme", NOW + timedelta(minutes=20), refreshable=True)
    watch(tmp_path, ["chained"], events).check(NOW)
    assert events == [("warn", ["chained"], "aws sso login --profile dev")]


def test_an_early_refresh_is_bounded_in_time():
    from botocore.session import Session
    session = Session()
    ssologin.refresh_early(session, "missing")  # best effort: no profile, nothing raised
    config = session.get_default_client_config()
    assert (config.connect_timeout, config.read_timeout, config.retries) == (5, 10, {"max_attempts": 1})


def test_the_rotator_keeps_going_when_the_watch_fails():
    from cactus.credentials import CredentialRotator
    calls = []

    def broken():
        calls.append(1)
        raise RuntimeError("config unreadable")

    rotator = CredentialRotator(renew=lambda: None, expiration=datetime.now(timezone.utc) + timedelta(hours=1),
                                on_tick=broken)
    rotator.SLEEP_INTERVAL = 0.01
    rotator.start()
    import time
    time.sleep(0.1)
    rotator.stop()
    assert len(calls) > 1


def test_sso_region_of_a_profile_without_a_region():
    """A profile with no region of its own: its sso-session's (or legacy sso_region), after source_profile."""
    from cactus.ssologin import sso_region

    full = {"profiles": {"dev": {"sso_session": "corp"}, "legacy": {"sso_start_url": "u", "sso_region": "eu-west-1"},
                         "chained": {"source_profile": "dev", "role_arn": "arn"}, "keys": {}},
            "sso_sessions": {"corp": {"sso_start_url": "u", "sso_region": "eu-central-1"}}}
    assert sso_region("dev", full) == "eu-central-1"
    assert sso_region("chained", full) == "eu-central-1"
    assert sso_region("legacy", full) == "eu-west-1"
    assert sso_region("keys", full) is None
