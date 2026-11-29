"""Updates: the release check (GitHub stubbed) and `./install.sh --update` on real git repositories with SSH-signed tags."""

import json
import os
import shutil
import subprocess

import pytest

from cactus import updates
from cactus.config import Config, Layout

RELEASES = [
    {"tag_name": "v0.3.0", "name": "Cactus 0.3.0", "draft": False, "prerelease": False, "published_at": "2026-11-02T10:00:00Z",
     "html_url": "https://evil.example/", "body": "Highlights:\n- **Update check** in the Web UI\n"
                                                  "* [cactus update](https://evil.example) verifies the tag\n\n"
                                                  "### Security\n- egress proxy fix\n"},
    {"tag_name": "v0.2.0", "name": "Cactus 0.2.0", "draft": False, "prerelease": False, "published_at": "2026-10-20T10:00:00Z",
     "body": "- Upstream proxy\n"},
    {"tag_name": "v0.4.0-rc1", "draft": False, "prerelease": True, "body": "- not final"},
    {"tag_name": "v9.0.0", "draft": True, "prerelease": False, "body": "- a draft"},
    {"tag_name": "nightly", "draft": False, "prerelease": False, "body": "- not a version"},
    "junk",
]


@pytest.fixture
def layout(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "repository", lambda root=updates.CHECKOUT: "acme/cactus")
    monkeypatch.setattr(updates, "__version__", "0.1.0")
    return Layout(tmp_path / "home")


class TestCheck:
    def test_releases_are_checked_and_reduced_to_plain_text(self):
        releases = updates.parse_releases(RELEASES, "acme/cactus")
        assert [r["version"] for r in releases] == ["0.3.0", "0.2.0"]  # no draft, pre-release or other tag
        latest = releases[0]
        assert latest["highlights"] == ["Update check in the Web UI", "cactus update verifies the tag", "egress proxy fix"]
        assert latest["security"] and not releases[1]["security"]
        # The link is built from the repository and the tag, never taken from the answer.
        assert latest["url"] == "https://github.com/acme/cactus/releases/tag/v0.3.0"
        assert "evil" not in json.dumps(releases)

    def test_once_a_day_and_cached(self, layout):
        calls = []

        def get(repo):
            calls.append(repo)
            return RELEASES

        info = updates.check(Config(), layout, get=get)
        assert calls == ["acme/cactus"]
        assert (info["latest"], info["security"], [r["version"] for r in info["newer"]]) == ("0.3.0", True, ["0.3.0", "0.2.0"])
        assert updates.check(Config(), layout, get=get)["latest"] == "0.3.0" and len(calls) == 1  # not due again
        assert updates.check(Config(), layout, force=True, get=get) and len(calls) == 2           # "check now"
        assert oct((layout.base / updates.CACHE_FILE).stat().st_mode & 0o777) == "0o600"

    def test_off_means_no_request(self, layout):
        def get(repo):
            raise AssertionError("no request with update_check: false")

        info = updates.check(Config(update_check=False), layout, get=get)
        assert not info["enabled"] and info["newer"] == []
        assert updates.notice(Config(update_check=False), layout) is None

    def test_a_failure_is_recorded_not_raised(self, layout):
        def get(repo):
            raise OSError("network unreachable")

        info = updates.check(Config(), layout, get=get)
        assert "network unreachable" in info["error"] and info["newer"] == []

    def test_the_newest_can_be_dismissed_until_a_newer_one(self, layout):
        updates.check(Config(), layout, get=lambda repo: RELEASES[1:])
        assert not updates.status(Config(), layout)["dismissed"]
        updates.dismiss("0.2.0", layout)
        assert updates.status(Config(), layout)["dismissed"]
        updates.check(Config(), layout, force=True, get=lambda repo: RELEASES)
        assert not updates.status(Config(), layout)["dismissed"]

    def test_the_terminal_notice(self, layout):
        assert updates.notice(Config(), layout) is None
        updates.check(Config(), layout, get=lambda repo: RELEASES)
        assert updates.notice(Config(), layout) == ("Cactus 0.3.0 fixes a security issue (you have 0.1.0): "
                                                    f"run {updates.CHECKOUT / 'install.sh'} --update to see what "
                                                    "changes.")

    def test_install_sh_update_runs_the_check(self, layout, monkeypatch, capsys):
        """`./install.sh --update --check` hands over to updates.main: the releases, and nothing installed."""
        monkeypatch.setattr(updates, "check", lambda config, force=False: {
            "repository": "acme/cactus", "error": None, "current": "0.1.0",
            "newer": [{"version": "0.3.0", "security": True, "url": "https://github.com/acme/cactus/releases/tag/v0.3.0",
                       "highlights": ["egress proxy fix"]}]})
        monkeypatch.setattr(updates, "update", lambda *a, **k: pytest.fail("--check installs nothing"))
        assert updates.main(["--check", "-c", str(layout.base / "none.yaml")]) == 1  # a missing -c file: an error
        monkeypatch.setattr(updates.Config, "load", classmethod(lambda cls, **k: Config()))
        assert updates.main(["--check"]) == 0
        out = capsys.readouterr().out
        assert "Cactus 0.3.0 (security fix)" in out and "  - egress proxy fix" in out
        assert "run ./install.sh --update to install the latest" in out

    def test_a_release_already_installed_is_not_offered(self, layout, monkeypatch):
        updates.check(Config(), layout, get=lambda repo: RELEASES)
        monkeypatch.setattr(updates, "__version__", "0.3.0")
        assert updates.status(Config(), layout)["newer"] == [] and updates.notice(Config(), layout) is None

    @pytest.mark.parametrize("url, repo", [
        ("https://github.com/acme/cactus.git", "acme/cactus"),
        ("git@github.com:acme/cactus.git", "acme/cactus"),
        ("https://github.com/acme/cactus", "acme/cactus"),
        ("https://gitlab.com/acme/cactus.git", ""),
        ("https://github.com.evil.example/acme/cactus", ""),
    ])
    def test_the_repository_is_the_checkouts_origin_on_github(self, tmp_path, url, repo):
        root = tmp_path / "checkout"
        root.mkdir()
        (root / "pyproject.toml").write_text("")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "remote", "add", "origin", url], check=True)
        # An origin elsewhere is not a fork on GitHub: the project's own releases.
        assert updates.repository(root) == (repo or updates.RELEASES_REPOSITORY)


# --- ./install.sh --update -------------------------------------------------

needs_tools = pytest.mark.skipif(not shutil.which("git") or not shutil.which("ssh-keygen"), reason="git and ssh-keygen")


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def keypair(path):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(path)], check=True)
    return path


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """An origin with a v0.1.0 release that lists one signer, and a clone of it at v0.1.0."""
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("[user]\n\tname = Test\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(updates, "__version__", "0.1.0")
    key, other = keypair(tmp_path / "release"), keypair(tmp_path / "other")
    origin = tmp_path / "origin"
    (origin / ".github").mkdir(parents=True)
    (origin / "pyproject.toml").write_text("[project]\nname = 'cactus'\n")
    (origin / ".github" / "release-signers").write_text(
        f'release@example namespaces="git" {(tmp_path / "release.pub").read_text()}')
    git(origin, "init", "-q")
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", "0.1.0")
    git(origin, "tag", "v0.1.0")
    git(tmp_path, "clone", "-q", str(origin), "checkout")
    (origin / "new.txt").write_text("0.2.0")
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", "0.2.0")

    def release(signing_key=key):
        if signing_key is None:
            git(origin, "tag", "-a", "v0.2.0", "-m", "v0.2.0")
        else:
            git(origin, "-c", "gpg.format=ssh", "-c", f"user.signingkey={signing_key}", "tag", "-s", "v0.2.0", "-m", "v0.2.0")

    return {"origin": origin, "root": tmp_path / "checkout", "release": release, "other": other,
            "layout": Layout(tmp_path / "home")}


@needs_tools
class TestUpdate:
    def run(self, repos, answer="y", **kwargs):
        installed, said = [], []

        def new_code(before, root):
            """What the version just installed runs (main --deployed-since): here, this checkout's code."""
            assert root == repos["root"] and updates.COMMIT.match(before)
            repos["since"] = before
            updates.deployed_notice(before, root, said.append)
            return True

        kwargs.setdefault("after", new_code)
        done = updates.update(Config(update_check=False), ask=lambda prompt: answer, out=said.append,
                              layout=repos["layout"], root=repos["root"], install=installed.append, **kwargs)
        return done, installed, "\n".join(said)

    def test_a_release_signed_by_a_listed_signer_is_installed_after_a_yes(self, repos):
        repos["release"]()
        done, installed, said = self.run(repos)
        assert done and installed == [repos["root"]]
        assert git(repos["root"], "rev-parse", "HEAD") == git(repos["origin"], "rev-parse", "v0.2.0^{commit}")
        assert git(repos["root"], "symbolic-ref", "--short", "HEAD") == "main"  # still on its branch
        assert "Cactus 0.2.0 (you have 0.1.0)" in said and "Warning" not in said

    def test_a_changed_template_says_what_to_deploy_again(self, repos):
        """The update changes the file, never the stack the user deployed from it."""
        (repos["origin"] / "templates").mkdir()
        (repos["origin"] / "templates" / "cactus-athena-audit.yaml").write_text("Resources: {}\n")
        (repos["origin"] / "templates" / "unrelated.yaml").write_text("x\n")
        git(repos["origin"], "add", ".")
        git(repos["origin"], "commit", "-q", "-m", "template")
        repos["release"]()
        before = git(repos["root"], "rev-parse", "HEAD")
        done, _installed, said = self.run(repos)
        assert done and repos["since"] == before  # the new code compares with the commit it replaced
        assert "changes what is deployed in AWS" in said
        assert "the Athena table (cactus-athena-audit): run cactus setup again" in said
        assert "companion" not in said and "cactus role" not in said

    def test_the_old_list_when_the_new_code_cannot_run(self, repos):
        """A version that cannot run (or has no --deployed-since): the replaced version's own list, not silence."""
        (repos["origin"] / "templates").mkdir()
        (repos["origin"] / "templates" / "cactus-companion.yaml").write_text("Resources: {}\n")
        git(repos["origin"], "add", ".")
        git(repos["origin"], "commit", "-q", "-m", "template")
        repos["release"]()
        done, _installed, said = self.run(repos, after=lambda before, root: False)
        assert done and "the sign-in companion's hosting" in said

    def test_the_new_code_runs_in_a_process_of_its_own(self, repos, monkeypatch):
        """This process runs the replaced version: the check is the installed checkout's, run as python -m."""
        ran = []

        class Done:
            returncode = 0

        monkeypatch.setattr(updates.subprocess, "run", lambda command, **k: ran.append((command, k)) or Done())
        sha = "a" * 40
        assert updates.deployed_since_new_code(sha, repos["root"]) is True
        assert ran == [([updates.sys.executable, "-m", "cactus.updates", "--deployed-since", sha],
                        {"cwd": repos["root"], "timeout": 120})]
        assert updates.deployed_since_new_code("HEAD; rm -rf ~", repos["root"]) is False and len(ran) == 1

    def test_main_deployed_since_says_what_changed(self, repos, monkeypatch, capsys):
        (repos["origin"] / "templates").mkdir()
        (repos["origin"] / "templates" / "cactus-athena-audit.yaml").write_text("Resources: {}\n")
        git(repos["origin"], "add", ".")
        git(repos["origin"], "commit", "-q", "-m", "template")
        before = git(repos["root"], "rev-parse", "HEAD")
        git(repos["root"], "pull", "-q", "--ff-only")
        monkeypatch.setattr(updates, "CHECKOUT", repos["root"])
        assert updates.main(["--deployed-since", before]) == 0
        assert "the Athena table (cactus-athena-audit)" in capsys.readouterr().out
        assert updates.main(["--deployed-since", "main"]) == 2  # a commit id, nothing git would read as an option

    def test_no_means_nothing_changes(self, repos):
        repos["release"]()
        before = git(repos["root"], "rev-parse", "HEAD")
        done, installed, said = self.run(repos, answer="")
        assert not done and not installed and git(repos["root"], "rev-parse", "HEAD") == before

    def test_a_signature_by_another_key_stops_the_update(self, repos):
        repos["release"](repos["other"])
        before = git(repos["root"], "rev-parse", "HEAD")
        with pytest.raises(updates.UpdateError, match="does not check out"):
            self.run(repos)
        assert git(repos["root"], "rev-parse", "HEAD") == before

    def test_without_ssh_keygen_it_says_what_to_install(self, repos, monkeypatch):
        """No ssh-keygen: a genuine release would fail its check, so the error names the missing tool instead."""
        repos["release"]()
        before = git(repos["root"], "rev-parse", "HEAD")
        which = shutil.which
        monkeypatch.setattr(updates.shutil, "which", lambda name: None if name == "ssh-keygen" else which(name))
        with pytest.raises(updates.UpdateError, match="needs ssh-keygen: install the OpenSSH client"):
            self.run(repos)
        assert git(repos["root"], "rev-parse", "HEAD") == before

    def test_a_signed_tag_under_another_name_stops_the_update(self, repos):
        """A genuine release's tag pushed again as a newer version: signed, but not as that version."""
        repos["release"]()
        git(repos["origin"], "update-ref", "refs/tags/v0.3.0", git(repos["origin"], "rev-parse", "v0.2.0"))
        before = git(repos["root"], "rev-parse", "HEAD")
        with pytest.raises(updates.UpdateError, match="another release's signed tag"):
            self.run(repos)
        assert git(repos["root"], "rev-parse", "HEAD") == before

    def test_an_unsigned_tag_stops_the_update(self, repos):
        repos["release"](None)
        with pytest.raises(updates.UpdateError, match="not a tag signed with SSH"):
            self.run(repos)

    def test_the_signers_come_from_the_version_installed(self, repos):
        """A release that lists its own key is still checked against the key the user already has."""
        (repos["origin"] / ".github" / "release-signers").write_text(
            f'evil@example namespaces="git" {repos["other"].with_suffix(".pub").read_text()}')
        git(repos["origin"], "commit", "-q", "-am", "new signer")
        repos["release"](repos["other"])
        with pytest.raises(updates.UpdateError, match="does not check out"):
            self.run(repos)

    def test_without_signers_the_user_is_warned_and_decides(self, repos):
        git(repos["root"], "rm", "-q", ".github/release-signers")
        git(repos["root"], "commit", "-q", "-m", "no signers")
        git(repos["origin"], "pull", "-q", "--no-rebase", "--no-edit", str(repos["root"]), "main")  # the release follows from it
        repos["release"]()
        done, installed, said = self.run(repos, answer="n")
        assert not done and "cannot be verified" in said
        # With -y nobody weighs the warning: not installed.
        with pytest.raises(updates.UpdateError, match="cannot be verified"):
            self.run(repos, assume_yes=True)
        assert not installed

    def test_nothing_to_do(self, repos):
        done, installed, said = self.run(repos)
        assert not done and "is the latest release" in said

    def test_local_changes_or_a_running_session_stop_it_first(self, repos):
        repos["release"]()
        (repos["root"] / "pyproject.toml").write_text("changed")
        with pytest.raises(updates.UpdateError, match="local changes"):
            self.run(repos)
        git(repos["root"], "checkout", "-q", "pyproject.toml")
        active = repos["layout"].active_file("abc")
        active.parent.mkdir(parents=True)
        active.write_text(json.dumps({"session_id": "cactus-0123456789abcdef", "pid": os.getpid()}))
        with pytest.raises(updates.UpdateError, match="stop the running sessions first"):
            self.run(repos)
