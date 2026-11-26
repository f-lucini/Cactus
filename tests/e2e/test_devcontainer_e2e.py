"""
End-to-end: the default session, with AWS.

It uses the real ~/.cactus, the host profile CACTUS_E2E_PROFILE (`default`;
it must have a valid `aws sso login`), Docker, and the Dev Containers CLI to
bring the generated devcontainer.json up exactly as VS Code would. Every check
then runs through `docker exec`.

AWS usage is limited to what a session needs: `sts:GetCallerIdentity` and
`sts:GetScopedCredentials` with the `readonly` session policy (plus one denied
`sts:AssumeRole` attempt from inside the container). No resource is created
or modified. Permission requests are enabled, but every request is denied
(the session has no terminal), so the policy never widens.
`cactus scan` is not exercised here: it needs CloudTrail delivery
time and a model.

    CACTUS_E2E=1 pytest tests/e2e/test_devcontainer_e2e.py -v -s

The first run builds the tools image (aws + terraform); allow a few minutes.
"""

import hashlib
import json
import os
import sys
import time

import pytest

from cactus.credentials import AWS_MOUNT
from cactus.devcontainer import REQUESTS_MOUNT, RESPONSES_MOUNT, network_name
from cactus.login import CREDENTIALS_FILE
from cactus.session import load_metadata

from .conftest import ALLOWED_CAPABILITIES, PROFILE, new_workspace, run, running_session, wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.aws]


@pytest.fixture(scope="module")
def session(aws_env, tmp_path_factory):
    """
    A real session on a temporary workspace. Renewal every tick makes rotation
    observable; `ask_access` is on by default, so `cactus-perm` can be
    exercised; the automatic report is off (CloudTrail delay, model).
    """
    workspace = new_workspace(tmp_path_factory, "e2e-workspace")
    # The checks call `aws` without --profile: a profile not named `default` is
    # made the container's [default] as well.
    default = "" if PROFILE == "default" else f"default_profile: {PROFILE}\n"
    config = (f"profiles: [{PROFILE}]\n{default}"
              "debug_renewal_seconds: 3590\nanalysis:\n  auto_minutes: 0\n")
    with running_session(aws_env, workspace, config) as state:
        assert (state["aws_dir"] / f"{PROFILE}.json").exists()
        yield state


class TestCredentialsInsideContainer:
    def test_identity_is_the_users_own_session(self, session):
        """Scoped credentials keep the identity of the session they come from: only their key differs."""
        identity = json.loads(session["container"].sh("aws sts get-caller-identity --output json").stdout)
        assert identity["Arn"] == session["host_identity"]["Arn"]
        inside = json.loads(session["container"].sh(f"cat {AWS_MOUNT}/{PROFILE}.json").stdout)
        assert inside["AccessKeyId"] in load_metadata(session["layout"].session_dir(session["session_id"])).access_key_ids

    def test_metadata_records_the_resolved_policy(self, session):
        meta = load_metadata(session["layout"].session_dir(session["session_id"]))
        policy = meta.session_policies[PROFILE]
        assert policy["managed"] == ["readonly"]
        # No deny on sts:AssumeRo*: `readonly` can never allow it, and a deny of what the session layer
        # cannot allow only takes room (policies.fit_denies). An account that runs remote instances keeps
        # the denies that keep the agent off them, in a guard layer (Allow *, then the denies).
        sids = {s.get("Sid") for layer in policy["guard"] for s in layer["Statement"]}
        assert sids in (set(), {None, "DenyRemoteHost"}), sids
        assert "s3:Get*" in policy["inline"]["Statement"][0]["Action"]
        assert meta.access_keys[PROFILE][0] == meta.access_key_ids[0]

    def test_role_assumption_is_denied_inside(self, session):
        """The guard layer's deny blocks sts:AssumeRole: new role credentials would carry none of the layers."""
        account = session["host_identity"]["Account"]
        result = session["container"].sh(
            f"aws sts assume-role --role-arn arn:aws:iam::{account}:role/cactus-e2e-hop --role-session-name hop",
            check=False,
        )
        assert result.returncode != 0
        # `readonly` does not allow it either, so STS names no explicit deny: denied is what matters here.
        assert "AccessDenied" in result.stderr, result.stderr

    def test_only_the_session_profile_is_visible(self, session):
        profiles = session["container"].sh("aws configure list-profiles").stdout.split()
        assert set(profiles) == {"default", PROFILE}

    def test_aws_dir_is_the_session_one(self, session):
        """~/.aws holds the session config and credential files only; nothing from the host ~/.aws."""
        container = session["container"]
        assert AWS_MOUNT == "/home/vscode/.aws"
        entries = set(container.sh(f"ls -A {AWS_MOUNT}").stdout.split())
        assert entries == {"config", f"{PROFILE}.json"}
        assert container.sh(f"cat {AWS_MOUNT}/config").stdout == (session["aws_dir"] / "config").read_text()
        for path in ("~/.aws/credentials", "~/.aws/sso"):
            assert container.sh(f"test ! -e {path} && echo ok").stdout.strip() == "ok", path

    def test_tools_are_installed_at_the_default_locations(self, session):
        """
        AWS CLI + Terraform + git from the prebuilt tools image; the Claude CLI too, since these sessions start
        with `--ide none` (running_session), where the agents run from their CLI (agent_cli is set for them).
        """
        container = session["container"]
        assert container.sh("command -v aws").stdout.strip() == "/usr/local/bin/aws"
        assert container.sh("aws --version").stdout.startswith("aws-cli/2.")
        assert container.sh("command -v terraform").stdout.strip() == "/usr/local/bin/terraform"
        assert container.sh("terraform version").stdout.startswith("Terraform v")
        assert container.sh("git --version").stdout.startswith("git version")
        assert container.sh("command -v claude", check=False).returncode == 0

    def test_environment(self, session):
        env = dict(line.split("=", 1) for line in session["container"].sh("env").stdout.splitlines() if "=" in line)
        assert "AWS_CONFIG_FILE" not in env and "AWS_SHARED_CREDENTIALS_FILE" not in env
        assert env["AWS_EC2_METADATA_DISABLED"] == "true"
        assert env["CLAUDE_CONFIG_DIR"] == "/home/vscode/.claude"
        assert env["NPM_CONFIG_IGNORE_SCRIPTS"] == "true"

    def test_credential_file_matches_host(self, session):
        host = json.loads((session["aws_dir"] / f"{PROFILE}.json").read_text())
        inside = json.loads(session["container"].sh(f"cat {AWS_MOUNT}/{PROFILE}.json").stdout)
        assert inside["AccessKeyId"] == host["AccessKeyId"]

    def test_rotation_delivers_a_new_key_that_works(self, session):
        session_dir = session["layout"].session_dir(session["session_id"])

        def renewed():
            meta = load_metadata(session_dir)
            return meta and len(meta.access_key_ids) >= 2 and meta

        meta = wait_for(renewed, timeout=120, what="a second AccessKeyId in meta.json", interval=2)
        latest = meta.access_key_ids[-1]
        wait_for(
            lambda: json.loads((session["aws_dir"] / f"{PROFILE}.json").read_text())["AccessKeyId"] == latest,
            timeout=30, what="credential file to carry the new key",
        )
        inside = json.loads(session["container"].sh(f"cat {AWS_MOUNT}/{PROFILE}.json").stdout)
        assert inside["AccessKeyId"] == latest
        identity = json.loads(session["container"].sh("aws sts get-caller-identity --output json").stdout)
        assert identity["Arn"] == session["host_identity"]["Arn"]


class TestConfinement:
    def test_credential_mount_is_read_only(self, session):
        result = session["container"].sh(f"touch {AWS_MOUNT}/x", check=False)
        assert result.returncode != 0
        assert "Read-only file system" in result.stderr

    def test_devcontainer_dir_is_read_only(self, session):
        name = session["workspace"].name
        result = session["container"].sh(f"touch /workspaces/{name}/.devcontainer/x", check=False)
        assert result.returncode != 0
        assert "Read-only file system" in result.stderr

    def test_git_config_and_hooks_are_read_only(self, session):
        if not (session["workspace"] / ".git").is_dir():
            pytest.skip("git not available on the host")
        name = session["workspace"].name
        for path in (".git/config", ".git/hooks/pre-commit"):
            result = session["container"].sh(f"echo x >> /workspaces/{name}/{path}", check=False)
            assert result.returncode != 0, path
            assert "Read-only file system" in result.stderr, path

    def test_workspace_is_writable(self, session):
        name = session["workspace"].name
        session["container"].sh(f"echo hi > /workspaces/{name}/from-container.txt")
        assert (session["workspace"] / "from-container.txt").read_text() == "hi\n"

    def test_login_is_a_plain_file_synced_by_the_host(self, session):
        """No auth mount, no symlink: the workspace copy equals the shared one, and a rewrite flows back."""
        container = session["container"]
        info = container.inspect()
        assert not any("claude-auth" in m["Source"] for m in info["Mounts"])
        shared = session["layout"].claude_auth / CREDENTIALS_FILE
        if not shared.is_file():
            pytest.skip("no shared Claude login on this host (sign in once in a session)")
        # Compared by digest: a failure must not print the tokens.
        digest = lambda text: hashlib.sha256(text.encode()).hexdigest()  # noqa: E731
        assert digest(container.sh(f"cat ~/.claude/{CREDENTIALS_FILE}").stdout) == digest(shared.read_text())
        assert container.sh(f"test -L ~/.claude/{CREDENTIALS_FILE} || echo plain").stdout.strip() == "plain"

        # Claude Code rewrites the file on a token refresh (new inode), with a later expiry: the host
        # copies it back within a second (the better login wins; the same expiry changes nothing).
        # This is the real ~/.cactus, so the content and the timestamp are put back afterwards (a
        # newer shared copy would otherwise be pushed into every other workspace).
        original, mtime = shared.read_text(), os.stat(shared).st_mtime_ns
        local = session["layout"].claude_data_dir(session["ws_hash"]) / CREDENTIALS_FILE
        path = f"~/.claude/{CREDENTIALS_FILE}"
        expires = max(int(json.loads(original)["claudeAiOauth"].get("expiresAt") or 0), int(time.time() * 1000)) + 60_000
        # Rewritten in the container, so that the tokens never appear on a command line (or in a failure).
        rewrite = (f"import json, os\np = os.path.expanduser('{path}')\nd = json.load(open(p))\n"
                   f"d['claudeAiOauth']['expiresAt'] = {expires}\nopen(p + '.new', 'w').write(json.dumps(d))\n"
                   f"os.replace(p + '.new', p)\n")
        try:
            container.sh(f"python3 - <<'EOF'\n{rewrite}EOF")
            wait_for(lambda: json.loads(shared.read_text())["claudeAiOauth"]["expiresAt"] == expires,
                     timeout=10, what="the refreshed login to reach claude-auth")
        finally:
            for _ in range(3):  # the sync tick may land between the two utime calls; then just do it again
                shared.write_text(original)
                local.write_text(original)
                os.utime(shared, ns=(mtime, mtime))
                os.utime(local, ns=(mtime, mtime))
                time.sleep(1.5)
                if os.stat(shared).st_mtime_ns == mtime and shared.read_text() == original:
                    break
            restored = os.stat(shared).st_mtime_ns == mtime and shared.read_text() == original
            assert restored, "the shared login was not put back as it was"

    def test_sudo_is_not_possible(self, session):
        """No sudoers entry for the container user, and no-new-privileges would block setuid anyway."""
        container = session["container"]
        assert container.sh("sudo -n true", check=False).returncode != 0
        assert container.sh("test -e /etc/sudoers.d/vscode", check=False).returncode != 0

    def test_docker_hardening_and_labels(self, session):
        info = session["container"].inspect()
        host_config = info["HostConfig"]
        assert session["container"].confinement() == (ALLOWED_CAPABILITIES, True)
        # The networks it is on, not HostConfig.NetworkMode: Podman reports "bridge" there for any bridge network.
        assert set(info["NetworkSettings"]["Networks"]) == {network_name(session["ws_hash"])}
        assert not host_config["Privileged"]
        assert info["Config"]["Labels"]["devcontainer.local_folder"] == str(session["workspace"])
        assert not any("docker.sock" in m["Source"] for m in info["Mounts"])
        assert not any(m["Source"].endswith("/.aws") for m in info["Mounts"])

    def test_effective_capabilities_are_minimal(self, session):
        cap_eff = session["container"].sh("grep CapEff /proc/self/status").stdout.split()[-1]
        # The exec'd process must not carry anything beyond the bounding set.
        assert int(cap_eff, 16) & ~ALLOWED_CAPABILITIES == 0, cap_eff


class TestSandboxContextAndPermissionRequests:
    def test_managed_instructions_are_mounted_read_only(self, session):
        container = session["container"]
        text = container.sh("cat /etc/claude-code/CLAUDE.md").stdout
        assert session["session_id"] in text and "cactus-perm request" in text
        assert container.sh("touch /etc/claude-code/x", check=False).returncode != 0

    def test_request_round_trip_is_denied_without_a_terminal(self, session):
        """The container writes a request, the host answers (EOF on stdin = deny), `wait` reads it back."""
        container = session["container"]
        request = json.dumps({
            "reason": "e2e: exercise the channel",
            "statements": [{"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "*"}],
            "expected_calls": ["aws s3 ls"],
        })
        request_id = container.sh(f"printf '%s' '{request}' | cactus-perm request").stdout.strip()
        assert request_id.isdigit()
        answer = json.loads(container.sh(f"cactus-perm wait {request_id}", timeout=90).stdout)
        assert answer["id"] == request_id
        assert answer["status"] == "denied", answer
        assert "no terminal" in answer["message"]

        assert container.sh(f"touch {RESPONSES_MOUNT}/x", check=False).returncode != 0  # responses are read-only
        log = [json.loads(line) for line in session["layout"].permission_log(session["session_id"]).read_text().splitlines()]
        assert [e["id"] for e in log] == [request_id] and log[0]["status"] == "denied"
        assert not (session["layout"].requests_dir(session["session_id"]) / f"req-{request_id}.json").exists()

    def test_malformed_request_is_rejected(self, session):
        container = session["container"]
        # No statements: nothing to grant (a bad reason alone is only noted for the user).
        request_id = container.sh("echo '{\"reason\": 1}' | cactus-perm request").stdout.strip()
        answer = json.loads(container.sh(f"cactus-perm wait {request_id}", timeout=90).stdout)
        assert answer["status"] == "rejected" and "'statements'" in answer["message"]

    def test_symlink_in_requests_is_ignored(self, session):
        container = session["container"]
        container.sh(f"ln -sf /etc/passwd {REQUESTS_MOUNT}/req-1.json")
        answer = json.loads(container.sh("cactus-perm wait 1", timeout=90).stdout)
        assert answer["status"] == "rejected" and "not a regular file" in answer["message"], answer


class TestStop:
    def test_stop_removes_every_trace(self, session):
        """Runs last: after this the session is gone."""
        layout, ws_hash, workspace, proc = session["layout"], session["ws_hash"], session["workspace"], session["proc"]

        run([sys.executable, "-m", "cactus", "stop", str(workspace)], timeout=120)
        proc.wait(timeout=60)

        assert proc.returncode == 0
        assert not session["aws_dir"].exists()
        assert not layout.active_file(ws_hash).exists()
        containers = run(["docker", "ps", "-aq", "--filter", f"label=devcontainer.local_folder={workspace}"]).stdout
        assert containers.strip() == ""
        assert run(["docker", "network", "inspect", network_name(ws_hash)], check=False).returncode != 0
        meta = load_metadata(layout.session_dir(session["session_id"]))
        assert meta.end_time is not None
        assert len(meta.access_key_ids) >= 2
        assert meta.caller_arns == {PROFILE: session["host_identity"]["Arn"]}
