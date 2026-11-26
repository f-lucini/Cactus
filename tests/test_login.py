"""The shared Claude login: two copies, newest wins; the newest of every copy (host included) is adopted."""

import json
import os

from cactus import login as login_module
from cactus.login import (CREDENTIALS_FILE, adopt_login, adopt_newest_login, host_login_paths, other_logins,
                          refresh_shared_login, sync_login)


# Taken before conftest's fixture stands in for it (no test asks OpenAI): its own logic is tested with the call stubbed.
REAL_CODEX_IDENTITY = login_module.codex_identity

LOGIN = '{"claudeAiOauth": {"accessToken": "a", "refreshToken": "r", "expiresAt": 1}}'
LOGGED_OUT = '{"claudeAiOauth": {"expiresAt": 0}, "organizationUuid": "o"}'


def login_with_expiry(expires_at: int) -> str:
    """Create a login JSON with a specific expiresAt timestamp (ms)."""
    return f'{{"claudeAiOauth": {{"accessToken": "a", "refreshToken": "r", "expiresAt": {expires_at}}}}}'


def write(path, text, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, ns=(mtime, mtime))


class TestSyncLogin:
    def test_nothing_on_either_side(self, tmp_path):
        assert sync_login(tmp_path / "shared", tmp_path / "local") is None
        assert not (tmp_path / "shared").exists() and not (tmp_path / "local").exists()

    def test_missing_local_gets_the_shared_copy(self, tmp_path):
        shared, local = tmp_path / "auth" / "c.json", tmp_path / "ws" / "c.json"
        write(shared, "shared", 1_000)
        assert sync_login(shared, local) == "to-local"
        assert local.read_text() == "shared"
        assert os.stat(local).st_mtime_ns == 1_000  # timestamps travel with the content
        assert sync_login(shared, local) is None

    def test_missing_shared_gets_the_local_copy(self, tmp_path):
        """First sign-in happens inside a container: the workspace copy is the only one."""
        shared, local = tmp_path / "auth" / "c.json", tmp_path / "ws" / "c.json"
        write(local, "signed in", 5_000)
        assert sync_login(shared, local) == "to-shared"
        assert shared.read_text() == "signed in"

    def test_newest_wins_in_both_directions(self, tmp_path):
        shared, local = tmp_path / "shared", tmp_path / "local"
        write(shared, "old", 1_000)
        write(local, "refreshed in the container", 2_000)
        assert sync_login(shared, local) == "to-shared"
        assert shared.read_text() == "refreshed in the container"

        write(shared, "refreshed by another session", 3_000)
        assert sync_login(shared, local) == "to-local"
        assert local.read_text() == "refreshed by another session"
        assert sync_login(shared, local) is None

    def test_a_logged_out_file_never_replaces_a_login(self, tmp_path):
        """A failed refresh (or /logout) empties the tokens; that must not spread to every workspace."""
        shared, local = tmp_path / "shared", tmp_path / "local"
        login = '{"claudeAiOauth": {"accessToken": "a", "refreshToken": "r", "expiresAt": 1}}'
        logged_out = '{"claudeAiOauth": {"expiresAt": 0}, "organizationUuid": "o"}'
        write(shared, login, 1_000)
        write(local, logged_out, 2_000)  # newer, from the container
        assert sync_login(shared, local) == "to-local"  # the login is put back
        assert local.read_text() == login and shared.read_text() == login
        assert sync_login(shared, local) is None

        # The other way round too: a logged-out shared copy loses to a workspace that is signed in.
        write(shared, logged_out, 3_000)
        assert sync_login(shared, local) == "to-shared"
        assert shared.read_text() == login

        # A real new login (tokens present) still wins as the newest.
        newer = '{"claudeAiOauth": {"accessToken": "b", "refreshToken": "s", "expiresAt": 2}}'
        write(local, newer, 4_000)
        assert sync_login(shared, local) == "to-shared"
        assert shared.read_text() == newer

    def test_has_login_needs_tokens(self, tmp_path):
        from cactus.login import has_login

        path = tmp_path / "c.json"
        assert not has_login(path)
        write(path, '{"claudeAiOauth": {"expiresAt": 0}}', 1_000)
        assert not has_login(path)
        write(path, "not json", 1_000)
        assert not has_login(path)
        write(path, '{"claudeAiOauth": {"refreshToken": "r"}}', 1_000)
        assert has_login(path)

    def test_same_content_only_aligns_timestamps(self, tmp_path):
        shared, local = tmp_path / "shared", tmp_path / "local"
        write(shared, "same", 1_000)
        write(local, "same", 2_000)
        assert sync_login(shared, local) is None
        assert os.stat(shared).st_mtime_ns == 2_000

    def test_copies_are_owner_only(self, tmp_path):
        shared, local = tmp_path / "shared", tmp_path / "local"
        write(shared, "x", 1_000)
        os.chmod(shared, 0o644)
        sync_login(shared, local)
        assert os.stat(local).st_mode & 0o777 == 0o600

    def test_symlinks_are_replaced_never_followed(self, tmp_path):
        """A symlink is what the previous versions left in claude-data; the container could plant one too."""
        outside = tmp_path / "outside"
        outside.write_text("do not touch")
        shared, local = tmp_path / "shared", tmp_path / "local"
        write(shared, "shared", 1_000)
        local.symlink_to(outside)

        assert sync_login(shared, local) == "to-local"

        assert not local.is_symlink() and local.read_text() == "shared"
        assert outside.read_text() == "do not touch"

    def test_a_symlinked_shared_copy_counts_as_missing(self, tmp_path):
        outside = tmp_path / "outside"
        outside.write_text("elsewhere")
        shared, local = tmp_path / "shared", tmp_path / "local"
        shared.symlink_to(outside)
        write(local, "local", 1_000)
        assert sync_login(shared, local) == "to-shared"
        assert not shared.is_symlink() and shared.read_text() == "local"
        assert outside.read_text() == "elsewhere"


class TestHostileCopies:
    """The workspace's copy is written by the container."""

    def test_a_non_numeric_expiry_is_not_fatal_and_ranks_as_expired(self, tmp_path):
        shared, local = tmp_path / "shared", tmp_path / "local"
        write(shared, login_with_expiry(int(time_ms() + 3_600_000)), 1_000)
        write(local, '{"claudeAiOauth": {"accessToken": "x", "expiresAt": "soon"}}', 9_000)
        assert sync_login(shared, local) == "to-local"  # the real, valid login wins

    def test_a_made_up_far_future_expiry_does_not_win(self, tmp_path):
        shared, local = tmp_path / "shared", tmp_path / "local"
        write(shared, login_with_expiry(int(time_ms() + 3_600_000)), 1_000)
        write(local, login_with_expiry(int(9e15)), 9_000)
        assert sync_login(shared, local) == "to-local"
        assert "9000000000000000" not in shared.read_text()

    def test_a_symlink_to_a_host_file_is_never_copied(self, tmp_path):
        secret = tmp_path / "aws-credentials"
        secret.write_text('{"claudeAiOauth": {"accessToken": "a", "expiresAt": 1}}')
        shared, local = tmp_path / "shared", tmp_path / "local"
        local.symlink_to(secret)
        assert sync_login(shared, local) is None
        assert not shared.exists()
        assert adopt_newest_login(shared, [local]) is None and not shared.exists()


def time_ms() -> int:
    import time
    return int(time.time() * 1000)


class TestAdoptNewestLogin:
    def test_host_paths_follow_claude_config_dir(self, monkeypatch, tmp_path):
        monkeypatch.setattr(login_module.Path, "home", classmethod(lambda cls: tmp_path))
        monkeypatch.setattr(login_module, "windows_home", lambda: None)  # not the real Windows login on WSL
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
        assert host_login_paths() == [tmp_path / ".claude" / CREDENTIALS_FILE]
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "custom"))
        assert host_login_paths() == [tmp_path / "custom" / CREDENTIALS_FILE, tmp_path / ".claude" / CREDENTIALS_FILE]

    def test_the_newest_login_with_tokens_is_copied_over_the_shared_one(self, tmp_path):
        shared = tmp_path / "auth" / CREDENTIALS_FILE
        older, newest, logged_out = tmp_path / "ws1", tmp_path / "host", tmp_path / "ws2"
        write(shared, LOGIN.replace('"a"', '"shared"'), 1_000)
        write(older, LOGIN.replace('"a"', '"older"'), 2_000)
        write(newest, LOGIN.replace('"a"', '"newest"'), 3_000)
        write(logged_out, LOGGED_OUT, 9_000)  # newest of all, but no tokens: never adopted
        assert adopt_newest_login(shared, [older, newest, logged_out, tmp_path / "missing"]) == newest
        assert '"newest"' in shared.read_text() and os.stat(shared).st_mtime_ns == 3_000
        assert adopt_newest_login(shared, [older, newest, logged_out]) is None  # already the newest

    def test_a_logged_out_shared_copy_is_replaced_by_an_older_login(self, tmp_path):
        shared, host = tmp_path / "auth" / CREDENTIALS_FILE, tmp_path / "host"
        write(shared, LOGGED_OUT, 5_000)
        write(host, LOGIN, 1_000)
        assert adopt_newest_login(shared, [host]) == host
        assert shared.read_text() == LOGIN

    def test_missing_shared_copy_takes_the_host_login(self, tmp_path):
        shared, host = tmp_path / "auth" / CREDENTIALS_FILE, tmp_path / "host"
        write(host, LOGIN, 1_000)
        assert adopt_newest_login(shared, [host]) == host
        assert shared.read_text() == LOGIN
        assert adopt_newest_login(tmp_path / "none", [tmp_path / "nothing"]) is None

    def test_refresh_looks_in_every_workspace_and_on_the_host(self, monkeypatch, tmp_path):
        shared = tmp_path / "auth" / CREDENTIALS_FILE
        workspaces = tmp_path / "workspaces"
        host = tmp_path / "host-claude" / CREDENTIALS_FILE  # what conftest points host_login_paths at
        write(shared, LOGIN.replace('"a"', '"shared"'), 1_000)
        write(workspaces / "h1" / "claude-data" / CREDENTIALS_FILE, LOGIN.replace('"a"', '"ws"'), 2_000)
        write(host, LOGIN.replace('"a"', '"host"'), 3_000)
        assert refresh_shared_login(shared, workspaces) == host
        assert '"host"' in shared.read_text()

        # Adopting is reading: a newer workspace login goes to the shared copy; writing it back to the host is
        # HostLoginWriter's, after its checks (TestHostLoginWriter).
        write(workspaces / "h2" / "claude-data" / CREDENTIALS_FILE, LOGIN.replace('"a"', '"ws2"'), 4_000)
        assert refresh_shared_login(shared, workspaces) == workspaces / "h2" / "claude-data" / CREDENTIALS_FILE
        assert '"ws2"' in shared.read_text() and '"host"' in host.read_text()
        assert refresh_shared_login(shared, tmp_path / "no-workspaces") is None

    def test_separate_never_looks_at_the_host(self, tmp_path):
        """auth.host_login: separate: the host's login is not a candidate."""
        shared = tmp_path / "auth" / CREDENTIALS_FILE
        write(tmp_path / "host-claude" / CREDENTIALS_FILE, LOGIN, 3_000)
        assert refresh_shared_login(shared, tmp_path / "workspaces", host=False) is None
        assert not shared.exists()

    def test_only_the_login_of_the_host_s_file_is_shared(self, tmp_path):
        """The host's file also holds its MCP servers' OAuth tokens: they never reach the shared copy."""
        shared = tmp_path / "auth" / CREDENTIALS_FILE
        host = tmp_path / "host-claude" / CREDENTIALS_FILE
        write(host, json.dumps({**json.loads(LOGIN), "mcpOAuth": {"server": {"accessToken": "mcp-secret"}}}), 3_000)
        assert refresh_shared_login(shared, tmp_path / "workspaces") == host
        assert json.loads(shared.read_text()) == json.loads(LOGIN)
        # A workspace's copy is the container's own: copied as it is.
        ws = tmp_path / "workspaces" / "h1" / "claude-data" / CREDENTIALS_FILE
        write(ws, json.dumps({**json.loads(login_with_expiry(9_999_999_999)), "mcpOAuth": {"x": {}}}), 4_000)


class TestHostLoginWriter:
    """auth.host_login: share: a newer shared Claude login written back to the host, only for the host's account."""

    def make(self, tmp_path, host_scopes=("user:inference",), shared_scopes=("user:inference", "user:profile"),
              account="acct-1", host_text=None):
        from cactus.login import HostLoginWriter
        now = time_ms()
        shared = tmp_path / "auth" / CREDENTIALS_FILE
        host = tmp_path / "home" / ".claude" / CREDENTIALS_FILE
        write(shared, json.dumps({"claudeAiOauth": {"accessToken": "new", "refreshToken": "r2", "expiresAt": now + 3_600_000,
                                                    "scopes": list(shared_scopes), "extra": "dropped"}}), 2_000)
        write(host, host_text or json.dumps({"claudeAiOauth": {"accessToken": "old", "refreshToken": "r1",
                                                               "expiresAt": now - 1000, "scopes": list(host_scopes)},
                                             "mcpOAuth": {"s": {"accessToken": "keep"}}}), 1_000)
        (tmp_path / "home" / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "acct-1"}}))
        asked = []

        def verify(token):
            asked.append(token)
            return account
        return HostLoginWriter(verify=verify, paths=[host]), shared, host, asked

    def test_the_same_account_is_written_back_and_the_rest_of_the_file_kept(self, tmp_path):
        writer, shared, host, asked = self.make(tmp_path)
        assert writer.write_back(shared) == [host]
        data = json.loads(host.read_text())
        assert data["claudeAiOauth"]["accessToken"] == "new" and "extra" not in data["claudeAiOauth"]
        assert data["mcpOAuth"] == {"s": {"accessToken": "keep"}} and asked == ["new"]
        assert writer.write_back(shared) == []  # as new as the shared one now: nothing to do, nothing asked
        assert asked == ["new"]

    def test_another_account_is_never_written(self, tmp_path):
        writer, shared, host, _ = self.make(tmp_path, account="someone-else")
        before = host.read_text()
        assert writer.write_back(shared) == [] and host.read_text() == before and writer.notes

    def test_an_unanswered_check_writes_nothing(self, tmp_path):
        writer, shared, host, _ = self.make(tmp_path, account=None)
        assert writer.write_back(shared) == []

    def test_fewer_scopes_than_the_host_s_are_not_written(self, tmp_path):
        writer, shared, host, asked = self.make(tmp_path, host_scopes=("user:inference", "user:profile"),
                                                 shared_scopes=("user:inference",))
        assert writer.write_back(shared) == [] and asked == []

    def test_a_signed_out_or_missing_host_login_is_left_alone(self, tmp_path):
        writer, shared, host, asked = self.make(tmp_path, host_text=LOGGED_OUT)
        assert writer.write_back(shared) == [] and host.read_text() == LOGGED_OUT
        host.unlink()
        assert writer.write_back(shared) == [] and not host.exists() and asked == []

    def test_without_the_host_s_account_nothing_is_written(self, tmp_path):
        writer, shared, host, asked = self.make(tmp_path)
        (tmp_path / "home" / ".claude.json").unlink()
        assert writer.write_back(shared) == [] and asked == []

    def test_a_malformed_shared_login_is_not_written(self, tmp_path):
        writer, shared, host, asked = self.make(tmp_path)
        write(shared, json.dumps({"claudeAiOauth": {"accessToken": ["x"], "refreshToken": "r", "expiresAt": 9}}), 3_000)
        assert writer.write_back(shared) == [] and asked == []

    @staticmethod
    def jwt(**claims):
        import base64
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        return f"eyJhbGciOiJSUzI1NiJ9.{body}.sig"

    def codex(self, tmp_path, verified=("user-1", "acct-1"), shared_account="acct-1", host_tokens=True):
        from cactus.agents import CODEX
        from cactus.login import HostLoginWriter
        now = time_ms() // 1000
        auth = {"chatgpt_account_id": shared_account}
        shared = tmp_path / "auth" / "auth.json"
        host = tmp_path / "home" / ".codex" / "auth.json"
        write(shared, json.dumps({"OPENAI_API_KEY": None, "last_refresh": "2026-11-26T10:00:00Z", "tokens": {
            "access_token": self.jwt(sub="user-1", exp=now + 3600, **{"https://api.openai.com/auth": auth}),
            "refresh_token": "rt-new", "id_token": self.jwt(sub="user-1"), "account_id": shared_account}}), 2_000)
        host_data = {"OPENAI_API_KEY": "sk-host-key", "auth_mode": "chatgpt", "last_refresh": "old"}  # placeholder  # pragma: allowlist secret
        if host_tokens:
            host_data["tokens"] = {"access_token": self.jwt(sub="user-1", exp=now - 60), "refresh_token": "rt-old",
                                   "id_token": self.jwt(sub="user-1"), "account_id": "acct-1"}
        write(host, json.dumps(host_data), 1_000)
        return HostLoginWriter(verify=lambda token: verified, paths=[host], agent=CODEX), shared, host

    def test_codex_s_login_is_written_back_for_the_same_user_and_account(self, tmp_path):
        writer, shared, host = self.codex(tmp_path)
        assert writer.write_back(shared) == [host]
        data = json.loads(host.read_text())
        assert data["tokens"]["refresh_token"] == "rt-new" and data["last_refresh"] == "2026-11-26T10:00:00Z"
        assert data["OPENAI_API_KEY"] == "sk-host-key" and data["auth_mode"] == "chatgpt"  # the rest kept; a placeholder key  # pragma: allowlist secret

    def test_codex_s_login_of_another_user_or_account_is_never_written(self, tmp_path):
        for verified in (("user-2", "acct-1"), ("user-1", "acct-2"), None):
            writer, shared, host = self.codex(tmp_path, verified=verified)
            before = host.read_text()
            assert writer.write_back(shared) == [] and host.read_text() == before

    def test_codex_on_an_api_key_is_left_alone(self, tmp_path):
        writer, shared, host = self.codex(tmp_path, host_tokens=False)
        before = host.read_text()
        assert writer.write_back(shared) == [] and host.read_text() == before and not writer.notes

    def test_codex_identity_trusts_the_claims_only_of_a_token_the_issuer_accepted(self, monkeypatch):
        token = self.jwt(sub="user-1", **{"https://api.openai.com/auth": {"chatgpt_account_id": "acct-1"}})
        real = REAL_CODEX_IDENTITY  # conftest replaces it for every test: the one the module defines
        monkeypatch.setattr(login_module, "_ask_issuer", lambda url, t, timeout: {"sub": "user-1"})
        assert real(token) == ("user-1", "acct-1")
        monkeypatch.setattr(login_module, "_ask_issuer", lambda url, t, timeout: None)  # refused: a made-up token
        assert real(token) is None
        monkeypatch.setattr(login_module, "_ask_issuer", lambda url, t, timeout: {"sub": "someone-else"})
        assert real(token) is None

    def test_a_host_switched_to_another_account_after_a_write_back_is_said_and_left_alone(self, tmp_path):
        """
        The refresh token cannot be checked: a container may pair a good access token with another account's
        refresh token. The host's next refresh shows it: alerted, and that file is not written again.
        """
        writer, shared, host, asked = self.make(tmp_path)
        accounts = {"new": "acct-1", "host-refreshed": "acct-1", "planted": "acct-evil"}
        writer._verify = lambda token: asked.append(token) or accounts.get(token)
        assert writer.write_back(shared) == [host]
        # The host's own refresh, on the same account: asked once, fine.
        data = json.loads(host.read_text())
        data["claudeAiOauth"].update(accessToken="host-refreshed", expiresAt=time_ms() + 7_200_000)
        host.write_text(json.dumps(data))
        assert writer.write_back(shared) == [] and not writer.alerts and asked[-1] == "host-refreshed"
        # Then a refresh that landed on another account.
        data["claudeAiOauth"].update(accessToken="planted", expiresAt=time_ms() - 1)
        host.write_text(json.dumps(data))
        assert writer.write_back(shared) == [] and len(writer.alerts) == 1 and "another account" in writer.alerts[0]
        write(shared, json.dumps({"claudeAiOauth": {"accessToken": "newer", "refreshToken": "r3",
                                                    "expiresAt": time_ms() + 9_000_000}}), 3_000)
        accounts["newer"] = "acct-1"
        assert writer.write_back(shared) == [] and json.loads(host.read_text())["claudeAiOauth"]["accessToken"] == "planted"

    def test_an_account_that_cannot_be_told_after_a_write_back_raises_no_alert(self, tmp_path):
        writer, shared, host, _ = self.make(tmp_path)
        assert writer.write_back(shared) == [host]
        writer._verify = lambda token: None  # the issuer did not answer
        data = json.loads(host.read_text())
        data["claudeAiOauth"]["accessToken"] = "host-refreshed"
        host.write_text(json.dumps(data))
        assert writer.write_back(shared) == [] and not writer.alerts

    def test_a_host_file_rewritten_during_the_check_is_not_overwritten(self, tmp_path):
        writer, shared, host, _ = self.make(tmp_path)
        rewritten = json.dumps({"claudeAiOauth": {"accessToken": "host-own", "refreshToken": "r9", "expiresAt": 5}})

        def verify(token):
            host.write_text(rewritten)  # the host's Claude Code refreshed while Anthropic was asked
            return "acct-1"
        writer._verify = verify
        assert writer.write_back(shared) == [] and host.read_text() == rewritten

    def test_a_host_folder_that_cannot_be_written_is_a_note(self, tmp_path):
        writer, shared, host, _ = self.make(tmp_path)
        host.parent.chmod(0o500)
        try:
            assert writer.write_back(shared) == [] and any("cannot be written" in n for n in writer.notes)
        finally:
            host.parent.chmod(0o700)

    def test_a_linked_claude_json_names_no_account(self, tmp_path):
        writer, shared, host, asked = self.make(tmp_path)
        config = tmp_path / "home" / ".claude.json"
        real = tmp_path / "elsewhere.json"
        real.write_text(config.read_text())
        config.unlink()
        config.symlink_to(real)
        assert writer.write_back(shared) == [] and asked == [] and writer.notes

    def test_codex_s_id_token_must_name_the_confirmed_user_and_account(self, tmp_path):
        writer, shared, host = self.codex(tmp_path)
        data = json.loads(shared.read_text())
        data["tokens"]["id_token"] = self.jwt(sub="user-2")
        write(shared, json.dumps(data), 3_000)
        before = host.read_text()
        assert writer.write_back(shared) == [] and host.read_text() == before and writer.notes
        writer, shared, host = self.codex(tmp_path / "b")
        data = json.loads(shared.read_text())
        data["tokens"]["id_token"] = self.jwt(sub="user-1", **{"https://api.openai.com/auth": {"chatgpt_account_id": "x"}})
        write(shared, json.dumps(data), 3_000)
        assert writer.write_back(shared) == []

    def test_codex_s_account_id_written_is_the_confirmed_one(self, tmp_path):
        writer, shared, host = self.codex(tmp_path)
        data = json.loads(shared.read_text())
        data["tokens"]["account_id"] = "acct-other"  # what the file says; the token's claims and OpenAI say acct-1
        write(shared, json.dumps(data), 3_000)
        assert writer.write_back(shared) == [host]
        assert json.loads(host.read_text())["tokens"]["account_id"] == "acct-1"

    def test_host_codex_identity(self):
        token = self.jwt(sub="user-1")
        assert login_module.host_codex_identity(json.dumps(
            {"tokens": {"id_token": token, "account_id": "acct-1"}}).encode()) == ("user-1", "acct-1")
        assert login_module.host_codex_identity(json.dumps({"tokens": {"id_token": token}}).encode()) is None
        assert login_module.host_codex_identity(b"[1]") is None and login_module.host_codex_identity(b"{") is None

    def test_config(self, tmp_path):
        from cactus.config import Config
        path = tmp_path / "c.yaml"
        path.write_text("auth: {mode: login, host_login: share}\n")
        assert Config.load(config_path=path).auth.share_host_login is True
        path.write_text("auth: login\n")  # separate by default: the host's login is neither read nor written
        assert Config.load(config_path=path).auth.share_host_login is False
        path.write_text("auth: {mode: login, host_login: maybe}\n")
        import pytest
        with pytest.raises(ValueError, match="host_login"):
            Config.load(config_path=path)


class TestOtherLogins:
    """What the analysis tries when the shared login is refused."""

    @staticmethod
    def login(token: str, expires_at: int) -> str:
        return json.dumps({"claudeAiOauth": {"accessToken": token, "refreshToken": "r", "expiresAt": expires_at}})

    def test_valid_other_logins_latest_expiring_first(self, tmp_path):
        now = time_ms()
        hour = 3600 * 1000
        shared = tmp_path / "shared"
        write(shared, self.login("refused", now + 8 * hour), 1)
        paths = {name: tmp_path / name for name in ("same", "expired", "expiring", "later", "sooner", "logged-out")}
        write(paths["same"], self.login("refused", now + hour), 1)  # a copy of the refused login
        write(paths["expired"], self.login("e", now - hour), 1)
        write(paths["expiring"], self.login("x", now + 60_000), 1)  # the CLI would refresh it
        write(paths["later"], self.login("l", now + 3 * hour), 1)
        write(paths["sooner"], self.login("s", now + hour), 1)
        write(paths["logged-out"], LOGGED_OUT, 1)
        candidates = [*paths.values(), tmp_path / "missing", shared]
        margin = 15 * 60 * 1000
        assert other_logins(shared, candidates, 3, margin) == [paths["later"], paths["sooner"]]
        assert other_logins(shared, candidates, 1, margin) == [paths["later"]]

    def test_adopt_login_replaces_a_later_expiring_one(self, tmp_path):
        shared, other = tmp_path / "shared", tmp_path / "other"
        write(shared, self.login("refused", time_ms() + 8 * 3600 * 1000), 1)
        write(other, self.login("works", time_ms() + 3600 * 1000), 1)
        assert adopt_login(shared, other)
        assert json.loads(shared.read_text())["claudeAiOauth"]["accessToken"] == "works"
        write(other, LOGGED_OUT, 1)
        assert not adopt_login(shared, other)  # never a file without tokens


class TestExpiresAtBasedSelection:
    """Tests for the expiresAt-based token selection logic."""

    def test_valid_token_beats_expired_token_regardless_of_mtime(self, tmp_path, monkeypatch):
        """A valid (non-expired) token should be preferred over an expired one, even if older by mtime."""
        import time as time_module
        # Use a fixed "now" for predictable tests
        now_ms = 1_000_000_000_000  # some point in time
        monkeypatch.setattr(time_module, "time", lambda: now_ms / 1000)
        
        from cactus.login import newest_login
        
        expired = tmp_path / "expired.json"
        valid = tmp_path / "valid.json"
        
        # Expired token is newer by mtime but has expired expiresAt
        write(expired, login_with_expiry(now_ms - 1000), 5_000)  # expired, newer mtime
        write(valid, login_with_expiry(now_ms + 3600_000), 1_000)  # valid, older mtime
        
        # Valid token should win
        assert newest_login([expired, valid]) == valid

    def test_among_valid_tokens_latest_expiry_wins(self, tmp_path, monkeypatch):
        """Among valid tokens, the one with the latest expiresAt should win."""
        import time as time_module
        now_ms = 1_000_000_000_000
        monkeypatch.setattr(time_module, "time", lambda: now_ms / 1000)
        
        from cactus.login import newest_login
        
        short_lived = tmp_path / "short.json"
        long_lived = tmp_path / "long.json"
        
        # Both valid, but long_lived expires later
        write(short_lived, login_with_expiry(now_ms + 1_000_000), 5_000)  # expires in ~17 min
        write(long_lived, login_with_expiry(now_ms + 3_600_000), 1_000)  # expires in 1 hour
        
        # Longer expiry wins
        assert newest_login([short_lived, long_lived]) == long_lived

    def test_among_expired_tokens_newest_mtime_wins(self, tmp_path, monkeypatch):
        """Among expired tokens, the newest by mtime should win (refresh might still work)."""
        import time as time_module
        now_ms = 1_000_000_000_000
        monkeypatch.setattr(time_module, "time", lambda: now_ms / 1000)
        
        from cactus.login import newest_login
        
        older = tmp_path / "older.json"
        newer = tmp_path / "newer.json"
        
        # Both expired
        write(older, login_with_expiry(now_ms - 1000), 1_000)
        write(newer, login_with_expiry(now_ms - 2000), 5_000)  # expired longer ago but newer mtime
        
        # Newer mtime wins among expired
        assert newest_login([older, newer]) == newer

    def test_sync_prefers_valid_over_expired(self, tmp_path, monkeypatch):
        """sync_login should copy the valid token over the expired one."""
        import time as time_module
        now_ms = 1_000_000_000_000
        monkeypatch.setattr(time_module, "time", lambda: now_ms / 1000)
        
        shared = tmp_path / "shared.json"
        local = tmp_path / "local.json"
        
        # Shared has expired token (newer mtime), local has valid token (older mtime)
        write(shared, login_with_expiry(now_ms - 1000), 5_000)  # expired
        write(local, login_with_expiry(now_ms + 3600_000), 1_000)  # valid
        
        # Local (valid) should be copied to shared
        assert sync_login(shared, local) == "to-shared"
        assert str(now_ms + 3600_000) in shared.read_text()

    def test_adopt_prefers_valid_token_from_host(self, tmp_path, monkeypatch):
        """adopt_newest_login should pick the valid token from host over expired shared."""
        import time as time_module
        now_ms = 1_000_000_000_000
        monkeypatch.setattr(time_module, "time", lambda: now_ms / 1000)
        
        shared = tmp_path / "shared.json"
        host = tmp_path / "host.json"
        
        # Shared has expired token, host has valid token
        write(shared, login_with_expiry(now_ms - 1000), 5_000)
        write(host, login_with_expiry(now_ms + 3600_000), 1_000)
        
        assert adopt_newest_login(shared, [host]) == host
        assert str(now_ms + 3600_000) in shared.read_text()


class TestCodexLogin:
    """Codex's auth.json is shared like Claude's login: the access token's expiry decides."""

    @staticmethod
    def auth(exp=None, api_key=None, refresh="r"):
        import base64
        import json
        payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
        tokens = {"id_token": "i", "access_token": f"h.{payload}.s", "refresh_token": refresh} if exp else {}
        return json.dumps({"OPENAI_API_KEY": api_key, "tokens": tokens or None, "last_refresh": "2026-09-01T00:00:00Z"})

    def test_the_later_expiry_wins_whatever_the_mtime(self, tmp_path):
        import time
        from cactus.agents import CODEX
        now = int(time.time())
        shared, local = tmp_path / "shared" / "auth.json", tmp_path / "local" / "auth.json"
        write(shared, self.auth(exp=now + 3600), 2_000)
        write(local, self.auth(exp=now + 7200), 1_000)
        assert sync_login(shared, local, CODEX) == "to-shared"
        assert login_module.has_login(shared, CODEX)

    def test_an_api_key_is_a_login_and_logged_out_is_not(self, tmp_path):
        from cactus.agents import CODEX
        key = tmp_path / "key.json"
        write(key, self.auth(api_key="sk-x"), 1_000)  # fake  # pragma: allowlist secret
        assert login_module.has_login(key, CODEX)
        out = tmp_path / "out.json"
        write(out, '{"OPENAI_API_KEY": null, "tokens": null}', 2_000)
        assert not login_module.has_login(out, CODEX)
        assert sync_login(key, out, CODEX) == "to-local"  # a logged-out file never replaces a login

    def test_an_expiry_too_far_ahead_ranks_as_expired(self, tmp_path):
        import time
        from cactus.agents import CODEX
        now = int(time.time())
        forged, real = tmp_path / "forged.json", tmp_path / "real.json"
        write(forged, self.auth(exp=now + 400 * 86400), 3_000)
        write(real, self.auth(exp=now + 3600), 1_000)
        assert login_module.newest_login([forged, real], CODEX) == real

    def test_refresh_looks_in_codex_data(self, tmp_path):
        import time
        from cactus.agents import CODEX
        shared = tmp_path / "codex-auth" / "auth.json"
        workspace = tmp_path / "workspaces" / "h1" / "codex-data" / "auth.json"
        write(workspace, self.auth(exp=int(time.time()) + 3600), 1_000)
        assert refresh_shared_login(shared, tmp_path / "workspaces", CODEX) == workspace


class TestKiroLogin:
    """Kiro's own AI in the container: its token, and the client registration an IdC token names, nothing else."""

    CLIENT = "f45221bd0b4cd23cee26f03b6cb7072a020aed0f"  # a client id's hash  # pragma: allowlist secret

    @staticmethod
    def token(minutes=60, client=CLIENT, refresh="r"):
        from datetime import datetime, timedelta, timezone
        expires = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
        return json.dumps({"accessToken": "a", "refreshToken": refresh, "expiresAt": expires, "authMethod": "IdC",
                           "provider": "Enterprise", "clientIdHash": client, "region": "eu-west-1"})

    def test_the_token_and_its_registration_are_copied_and_nothing_else(self, tmp_path, monkeypatch):
        from cactus.login import KIRO_LOGIN
        home = tmp_path / "home"
        monkeypatch.setattr(login_module.Path, "home", classmethod(lambda cls: home))
        monkeypatch.setattr(login_module, "windows_home", lambda: None)
        monkeypatch.setattr(login_module, "host_login_paths", host_login_paths)  # the real lookup, in a fake home
        cache = home / ".aws" / "sso" / "cache"
        write(cache / "kiro-auth-token.json", self.token(), 1_000)
        write(cache / f"{self.CLIENT}.json", '{"clientId": "c", "clientSecret": "s", "expiresAt": "x"}', 1_000)
        write(cache / "0123456789abcdef0123456789abcdef01234567.json", '{"accessToken": "an SSO profile"}', 1_000)
        assert host_login_paths(KIRO_LOGIN) == [cache / "kiro-auth-token.json"]

        shared = tmp_path / "kiro-auth" / "kiro-auth-token.json"
        assert refresh_shared_login(shared, tmp_path / "workspaces", KIRO_LOGIN) == cache / "kiro-auth-token.json"
        assert sorted(p.name for p in shared.parent.iterdir()) == [f"{self.CLIENT}.json", "kiro-auth-token.json"]

        local = tmp_path / "workspaces" / "h1" / "kiro-data" / "kiro-auth-token.json"
        assert sync_login(shared, local, KIRO_LOGIN) == "to-local"
        assert (local.parent / f"{self.CLIENT}.json").read_text() == (cache / f"{self.CLIENT}.json").read_text()

        # Kiro refreshed in the container: the new token goes to the shared copy, never to the host.
        write(local, self.token(minutes=55, refresh="new"), 5_000)
        host_before = (cache / "kiro-auth-token.json").read_text()
        write(local, self.token(minutes=90, refresh="new"), 5_000)
        assert sync_login(shared, local, KIRO_LOGIN) == "to-shared"
        assert '"new"' in shared.read_text() and (cache / "kiro-auth-token.json").read_text() == host_before

    def test_a_bad_client_hash_or_registration_is_not_followed(self, tmp_path):
        from cactus.login import KIRO_LOGIN
        local = tmp_path / "kiro-data" / "kiro-auth-token.json"
        write(local, self.token(client="../../.ssh/id_rsa"), 1_000)
        shared = tmp_path / "kiro-auth" / "kiro-auth-token.json"
        assert sync_login(shared, local, KIRO_LOGIN) == "to-shared"
        assert [p.name for p in shared.parent.iterdir()] == ["kiro-auth-token.json"]
        write(local, self.token(minutes=120), 2_000)
        write(local.parent / f"{self.CLIENT}.json", '{"not": "a registration"}', 2_000)
        assert sync_login(shared, local, KIRO_LOGIN) == "to-shared"
        assert [p.name for p in shared.parent.iterdir()] == ["kiro-auth-token.json"]

    def test_expiry(self, tmp_path):
        from cactus.login import KIRO_LOGIN
        valid, far, out = tmp_path / "v.json", tmp_path / "f.json", tmp_path / "o.json"
        write(valid, self.token(minutes=30), 1_000)
        write(far, self.token(minutes=60 * 24 * 30), 2_000)  # further ahead than Kiro issues: ranks as expired
        write(out, json.dumps({"accessToken": "", "refreshToken": ""}), 3_000)
        assert login_module.newest_login([far, valid, out], KIRO_LOGIN) == valid
        assert not login_module.has_login(out, KIRO_LOGIN)
