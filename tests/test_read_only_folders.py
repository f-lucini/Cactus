"""`read_only_folders`: other folders the agent may read, mounted read-only, refused where a workspace would be."""

import json

import pytest

from cactus.config import Config, parse_read_only_folders
from cactus.context import read_only_lines
from cactus.devcontainer import READ_ONLY_ROOT, WorkspaceSafetyError, generate_devcontainer_json, read_only_mounts


@pytest.fixture
def places(tmp_path):
    home = tmp_path / "home" / "me"
    workspace, docs, other_docs = home / "work" / "app", home / "work" / "docs", home / "elsewhere" / "docs"
    for d in (workspace, docs, other_docs, home / ".aws", home / ".cactus"):
        d.mkdir(parents=True)
    return home, workspace, docs, other_docs


class TestConfig:
    def test_parsed(self):
        assert parse_read_only_folders(["~/a", " /b "]) == ["~/a", "/b"]
        assert parse_read_only_folders("~/a") == ["~/a"]
        assert Config._from_dict({"read_only_folders": ["~/docs"]}).read_only_folders == ["~/docs"]

    @pytest.mark.parametrize("bad", [[""], [1], {"a": 1}, ["/a,target=/etc"], ['/a"b'], ["/x"] * 11])
    def test_refused(self, bad):
        with pytest.raises(ValueError, match="read_only_folders"):
            parse_read_only_folders(bad)


class TestMounts:
    def test_each_folder_read_only_under_its_own_name(self, places):
        home, workspace, docs, other_docs = places
        found = read_only_mounts([str(docs), str(other_docs)], workspace, home, home / ".cactus")
        assert found == [(docs, f"{READ_ONLY_ROOT}/docs"), (other_docs, f"{READ_ONLY_ROOT}/docs-2")]
        config = generate_devcontainer_json(workspace, "h", "cactus-0123456789abcdef", read_only=found,
                                            cactus_home=home / ".cactus")
        assert f"source={docs.as_posix()},target={READ_ONLY_ROOT}/docs,type=bind,readonly" in config["mounts"]
        assert sum(m.startswith(f"source={other_docs.as_posix()},") and m.endswith(",readonly")
                   for m in config["mounts"]) == 1

    def test_where_a_workspace_may_not_be(self, places, tmp_path):
        home, workspace, docs, _other = places
        refused = [home, home / ".aws", home.parent, workspace, workspace.parent, home / ".cactus"]
        for folder in refused:
            with pytest.raises(WorkspaceSafetyError, match="read_only_folders"):
                read_only_mounts([str(folder)], workspace, home, home / ".cactus")
        with pytest.raises(WorkspaceSafetyError, match="does not exist"):
            read_only_mounts([str(home / "nope")], workspace, home, home / ".cactus")
        (home / "file").write_text("x")
        with pytest.raises(WorkspaceSafetyError, match="not a directory"):
            read_only_mounts([str(home / "file")], workspace, home, home / ".cactus")

    def test_a_symlink_is_judged_where_it_leads(self, places):
        home, workspace, docs, _other = places
        (home / "work" / "innocent").symlink_to(home / ".aws")
        with pytest.raises(WorkspaceSafetyError):
            read_only_mounts([str(home / "work" / "innocent")], workspace, home, home / ".cactus")
        (home / "work" / "docs-link").symlink_to(docs)
        assert read_only_mounts([str(home / "work" / "docs-link")], workspace, home, home / ".cactus")[0][0] == docs


class TestRemote:
    """A remote session gets a copy of each, as the workspace goes, mounted read-only and never brought back."""

    def test_the_plan_says_what_goes(self, layout, workspace, tmp_path):
        from cactus.remote import read_only_plan
        from cactus.shadow import ShadowRepo

        docs = tmp_path / "docs"
        (docs / "node_modules" / "x").mkdir(parents=True)
        (docs / "guide.md").write_text("how")
        (docs / ".env").write_text("TOKEN=1")
        (docs / "node_modules" / "x" / "i.js").write_text("")
        shadow = ShadowRepo(layout.shadow_repo("h"), workspace)
        shadow.ensure()
        found, lines = read_only_plan(Config(read_only_folders=[str(docs)]), layout, workspace, shadow)
        assert found == [(docs, "docs")]
        text = "\n".join(lines)
        assert f"at {READ_ONLY_ROOT}/docs" in text and "never brought back" in text and str(docs) in text
        assert "1 files" in text and "they look like secrets: .env" in text

    def test_refused_where_a_local_session_refuses_them(self, layout, workspace):
        from cactus.remote import RemoteError, read_only_plan
        from cactus.shadow import ShadowRepo

        shadow = ShadowRepo(layout.shadow_repo("h"), workspace)
        with pytest.raises(RemoteError, match="read_only_folders"):
            read_only_plan(Config(read_only_folders=[str(workspace)]), layout, workspace, shadow)

    def test_the_instance_s_config_names_the_copies_only(self, tmp_path):
        from cactus.remote import Bundle, remote_config

        config = Config(read_only_folders=[str(tmp_path / "docs")])
        bundle = Bundle(public=tmp_path / "p", secret=tmp_path / "s")
        sent = remote_config(config, ["dev"], bundle, "r1", read_only=["docs"])
        assert sent.read_only_folders == ["/home/admin/cactus-remote/r1/read-only/docs"]
        # A continued run of a session that sent none: none of this computer's paths go.
        assert remote_config(config, ["dev"], bundle, "r1").read_only_folders == []
        assert config.read_only_folders == [str(tmp_path / "docs")]

    def test_the_copies_pass_the_instance_s_own_checks(self, tmp_path):
        """On the instance a session checks them again: where the copies are must be a place it accepts."""
        home = tmp_path / "home" / "admin"
        root = home / "cactus-remote" / "r1"
        copy, work = root / "read-only" / "docs", root / "work" / "proj"
        for d in (copy, work, home / ".cactus"):
            d.mkdir(parents=True)
        assert read_only_mounts([str(copy)], work, home, home / ".cactus") == [(copy, f"{READ_ONLY_ROOT}/docs")]


def test_the_agent_is_told_where_they_are():
    text = "\n".join(read_only_lines([f"{READ_ONLY_ROOT}/docs"]))
    assert f"`{READ_ONLY_ROOT}/docs`" in text and "read-only" in text


def test_a_session_mounts_them_and_says_so(quiet_host, layout, workspace, tmp_path, capsys):
    from cactus.session import Session

    docs = tmp_path / "docs"
    docs.mkdir()
    session = Session(Config(profiles=[], read_only_folders=[str(docs)]), str(workspace), layout=layout,
                      launch_ide=False, assume_yes=True)
    session.start()
    try:
        devcontainer = json.loads(session._devcontainer_file().read_text())
        assert f"source={docs.as_posix()},target={READ_ONLY_ROOT}/docs,type=bind,readonly" in devcontainer["mounts"]
        assert f"Read-only: {docs}" in capsys.readouterr().out
        assert f"{READ_ONLY_ROOT}/docs" in (session.instructions_text or "")
    finally:
        session.stop()
