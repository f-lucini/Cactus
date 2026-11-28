"""The user's own layer on the tools image (`dockerfile:`, devcontainer.ensure_user_image)."""

import os
import subprocess
from pathlib import Path

import pytest

from cactus import devcontainer
from cactus.config import Config, Layout, parse_cleanup
from cactus.devcontainer import (DockerfileError, ensure_user_image, read_user_dockerfile, user_dockerfile,
                                 user_image_name)

POSIX = hasattr(os, "getuid")


def write(tmp_path, text, mode=0o600, dir_mode=0o700):
    layout = Layout(tmp_path)
    layout.dockerfiles.mkdir(mode=dir_mode, parents=True)
    os.chmod(layout.dockerfiles, dir_mode)
    path = layout.dockerfile("tools")
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)
    return path


class TestConfig:
    def test_a_name_never_a_path(self):
        assert Config._from_dict({"dockerfile": "python-3"}).dockerfile == "python-3"
        assert Config._from_dict({"dockerfile": None}).dockerfile is None
        for bad in ("../x", "a/b", "Py", "x.Dockerfile", "-x", "a--b" + "c" * 0 + "-", "x" * 41, 3):
            with pytest.raises(ValueError, match="dockerfile"):
                Config._from_dict({"dockerfile": bad})

    def test_the_file_is_under_cactus_own_dockerfiles(self, tmp_path):
        assert Layout(tmp_path).dockerfile("py") == tmp_path / "dockerfiles" / "py.Dockerfile"

    def test_cleanup(self):
        assert Config().cleanup.auto and Config().cleanup.images_days == 30
        parsed = parse_cleanup({"auto": False, "images_days": 0})
        assert (parsed.auto, parsed.images_days) == (False, 0)
        for bad in ({"images_days": -1}, {"images_days": "7"}, {"images_days": True}, {"other": 1}, "on"):
            with pytest.raises(ValueError, match="cleanup"):
                parse_cleanup(bad)


class TestReading:
    def test_instructions_without_from(self, tmp_path):
        text = "# tools\nRUN apt-get update \\\n  && apt-get install -y jq\nENV X=1\n"
        assert read_user_dockerfile(write(tmp_path, text)) == text

    @pytest.mark.parametrize("text", ["FROM ubuntu\n", "  from scratch\n", "RUN x\nFROM y AS z\n"])
    def test_from_is_refused(self, tmp_path, text):
        with pytest.raises(DockerfileError, match="no FROM"):
            read_user_dockerfile(write(tmp_path, text))

    def test_from_inside_a_continued_instruction_is_text(self, tmp_path):
        text = "RUN echo \\\n  # a comment\n  FROM is a word here\n"
        assert read_user_dockerfile(write(tmp_path, text)) == text

    def test_a_file_ending_inside_an_instruction_is_refused(self, tmp_path):
        with pytest.raises(DockerfileError, match="ends inside"):
            read_user_dockerfile(write(tmp_path, "RUN echo \\\n"))

    def test_missing(self, tmp_path):
        Layout(tmp_path).dockerfiles.mkdir()
        os.chmod(Layout(tmp_path).dockerfiles, 0o755)  # as `mkdir` makes it with umask 002 or 022
        os.chmod(tmp_path, 0o755)
        with pytest.raises(DockerfileError, match="does not exist"):
            read_user_dockerfile(Layout(tmp_path).dockerfile("tools"))

    @pytest.mark.skipif(not POSIX, reason="POSIX permissions")
    def test_a_symbolic_link_is_refused(self, tmp_path):
        target = tmp_path / "elsewhere.Dockerfile"
        target.write_text("RUN true\n")
        layout = Layout(tmp_path)
        layout.dockerfiles.mkdir(mode=0o700)
        layout.dockerfile("tools").symlink_to(target)
        with pytest.raises(DockerfileError, match="symbolic link"):
            read_user_dockerfile(layout.dockerfile("tools"))

    @pytest.mark.skipif(not POSIX, reason="POSIX permissions")
    def test_a_linked_directory_is_refused(self, tmp_path):
        real = tmp_path / "real"
        real.mkdir(mode=0o700)
        (real / "tools.Dockerfile").write_text("RUN true\n")
        os.chmod(real / "tools.Dockerfile", 0o600)
        (tmp_path / "cactus").mkdir()
        (tmp_path / "cactus" / "dockerfiles").symlink_to(real)
        with pytest.raises(DockerfileError, match="symbolic link"):
            read_user_dockerfile(Layout(tmp_path / "cactus").dockerfile("tools"))

    @pytest.mark.skipif(not POSIX, reason="POSIX permissions")
    @pytest.mark.parametrize("mode,dir_mode", [(0o620, 0o700), (0o602, 0o700), (0o600, 0o770)])
    def test_writable_by_others_is_refused(self, tmp_path, mode, dir_mode):
        os.chmod(tmp_path, 0o755)  # a ~/.cactus others can enter
        with pytest.raises(DockerfileError, match="writable by you alone"):
            read_user_dockerfile(write(tmp_path, "RUN true\n", mode, dir_mode))

    @pytest.mark.skipif(not POSIX, reason="POSIX permissions")
    def test_group_writable_inside_a_private_cactus_home_is_read(self, tmp_path):
        """Ubuntu's umask 002 makes `mkdir dockerfiles` 0775: no one else reaches it through a 0700 ~/.cactus."""
        os.chmod(tmp_path, 0o700)
        assert read_user_dockerfile(write(tmp_path, "RUN true\n", 0o664, 0o775)) == "RUN true\n"

    def test_size_and_encoding(self, tmp_path):
        with pytest.raises(DockerfileError, match="larger"):
            read_user_dockerfile(write(tmp_path, "#" * (devcontainer.MAX_DOCKERFILE_BYTES + 1)))
        path = write(tmp_path / "b", "")
        path.write_bytes(b"RUN \xff\n")
        with pytest.raises(DockerfileError, match="UTF-8"):
            read_user_dockerfile(path)


def test_the_generated_dockerfile():
    text = user_dockerfile("cactus-devcontainer", "root", "RUN apt-get install -y jq\n")
    lines = text.splitlines()
    assert lines[1] == "FROM cactus-devcontainer" and lines[2] == "RUN apt-get install -y jq"
    assert lines[-1] == "USER root"  # the tools image's user back, whatever the layer set
    assert user_image_name("cactus-devcontainer-cli", "py") == "cactus-devcontainer-cli-user-py"


class Docker:
    def __init__(self, key=None, build_ok=True):
        self.calls, self.key, self.build_ok, self.context = [], key, build_ok, None

    def __call__(self, *args, timeout=None, env=None):
        self.calls.append(args)
        if args[:2] == ("image", "inspect") and args[-1] == "tools":
            return subprocess.CompletedProcess(args, 0, "sha256:t root\n", "")
        if args[:2] == ("image", "inspect") and "cactus.user-key" in args[3]:
            return subprocess.CompletedProcess(args, 0 if self.key else 1, f"{self.key or ''}\n", "")
        if args[0] == "build":
            context = Path(args[-1])
            self.context = sorted(p.name for p in context.iterdir())
            self.dockerfile = (context / "Dockerfile").read_text()
            return subprocess.CompletedProcess(args, 0 if self.build_ok else 1, "", "" if self.build_ok else "E: no")
        if args[:2] == ("image", "inspect"):
            return subprocess.CompletedProcess(args, 0, "sha256:new\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")


def test_built_with_its_dockerfile_alone_no_pull_and_labels(monkeypatch):
    docker = Docker()
    monkeypatch.setattr(devcontainer, "_docker", docker)
    image, message = ensure_user_image("tools", "py", "RUN true\n")
    assert image == "tools-user-py" and "built" in message
    [build] = [c for c in docker.calls if c[0] == "build"]
    assert "--pull" not in build and docker.context == ["Dockerfile"]  # nothing of the host's to COPY
    assert "cactus.user-image=tools-user-py" in build and any(a.startswith("cactus.user-key=") for a in build)
    assert docker.dockerfile.splitlines()[1] == "FROM tools"


def test_reused_when_neither_the_file_nor_the_tools_image_changed(monkeypatch):
    import hashlib
    import json
    key = hashlib.sha256(json.dumps(["sha256:t", "RUN true\n"]).encode()).hexdigest()
    docker = Docker(key=key)
    monkeypatch.setattr(devcontainer, "_docker", docker)
    assert ensure_user_image("tools", "py", "RUN true\n")[1].endswith("ready.")
    assert not any(c[0] == "build" for c in docker.calls)


def test_a_failed_build_stops_the_start(monkeypatch):
    monkeypatch.setattr(devcontainer, "_docker", Docker(build_ok=False))
    with pytest.raises(DockerfileError, match="build failed"):
        ensure_user_image("tools", "py", "RUN false\n")


class TestSession:
    """Session._build_image: the layer goes between the tools image and the editor's, and is recorded."""

    @pytest.fixture
    def session(self, monkeypatch, quiet_host, layout, workspace):
        from cactus import session as session_module
        from .test_session import make_session

        monkeypatch.setattr(session_module, "ensure_devcontainer_image", lambda *a, **k: (False, "Tools image: ready."))
        monkeypatch.setattr(session_module, "image_identity",
                            lambda name: {"name": name, "id": f"sha256:{name}", "created": "2026-11-28T00:00:00Z"})
        return make_session(Config._from_dict({"dockerfile": "py", "profiles": "none"}), workspace, layout,
                            launch_ide=False)

    def test_the_layer_is_built_on_the_tools_image_and_recorded(self, session, monkeypatch, layout):
        from cactus import session as session_module

        write(layout.base, "RUN true\n").rename(layout.dockerfile("py"))
        built = {}

        def ensure(tools, name, content):
            built.update(tools=tools, name=name, content=content)
            return f"{tools}-user-{name}", "Your image: built."
        monkeypatch.setattr(session_module, "ensure_user_image", ensure)
        session._build_image()
        tools = session_module.devcontainer_image(session.config.agent_cli, session.config.tools, session.agents,
                                                  session.config.aws_mcp)
        assert built == {"tools": tools, "name": "py", "content": "RUN true\n"}
        assert session._image == f"{tools}-user-py"
        assert session.metadata.images["user"]["dockerfile"] == "py"
        assert session.metadata.images["user"]["dockerfile_sha256"] and session.metadata.images["tools"]["id"]
        session._mark_active()
        assert session._images_hold is None  # the images lock goes once the session is live

    def test_a_missing_or_refused_file_stops_the_start(self, session):
        from cactus.session import SessionError

        with pytest.raises(SessionError, match="dockerfile py: .*does not exist"):
            session._build_image()
        session.stop()
        assert session._images_hold is None
