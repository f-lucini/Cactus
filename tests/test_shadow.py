"""The shadow repository (shadow.py): real git, in a temporary folder."""

import subprocess

import pytest

from cactus.shadow import MAX_FILE_BYTES, ShadowRepo, is_git_repository, looks_secret


@pytest.fixture
def folder(tmp_path):
    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)
    (work / "src" / "app.py").write_text("print('v1')\n")
    (work / "README.md").write_text("readme\n")
    (work / ".env").write_text("TOKEN=secret\n")
    (work / "deploy").mkdir()
    (work / "deploy" / "terraform.tfstate").write_text("{}")
    (work / "node_modules" / "x").mkdir(parents=True)
    (work / "node_modules" / "x" / "index.js").write_text("x")
    return work


def repo_for(tmp_path, folder):
    return ShadowRepo(tmp_path / "shadow" / "ws.git", folder)


def tree_files(repo, commit):
    out = repo.git("ls-tree", "-r", "--name-only", commit).decode()
    return sorted(out.split())


def test_looks_secret():
    for path in (".env", "a/.env.production", "id_rsa", "keys/id_ed25519.key", "x.pem", "infra/terraform.tfstate",
                 "prod.tfvars", "home/.aws/credentials", ".npmrc", "secrets.yaml"):
        assert looks_secret(path), path
    for path in (".env.example", "credentials.py", "secrets.py", "id_rsa.pub", "src/app.py", "docs/keys.md"):
        assert not looks_secret(path), path


def test_snapshot_leaves_secrets_and_caches_out(tmp_path, folder):
    repo = repo_for(tmp_path, folder)
    snapshot = repo.snapshot("refs/cactus/snapshot/r1", "start")
    assert tree_files(repo, snapshot.commit) == ["README.md", "src/app.py"]
    assert sorted(snapshot.secrets) == [".env", "deploy/terraform.tfstate"]
    assert snapshot.files == 2
    assert not (folder / ".git").exists()  # the folder gets no repository


def test_snapshot_honours_gitignore_and_leaves_the_users_repository_alone(tmp_path, folder):
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    (folder / ".gitignore").write_text("build/\n")
    (folder / "build").mkdir()
    (folder / "build" / "out.bin").write_text("x")
    repo = repo_for(tmp_path, folder)
    assert is_git_repository(folder / "src")
    snapshot = repo.snapshot("refs/cactus/snapshot/r1", "start")
    assert "build/out.bin" not in tree_files(repo, snapshot.commit)
    status = subprocess.run(["git", "-C", str(folder), "status", "--porcelain"], capture_output=True, text=True)
    assert "README.md" in status.stdout  # still untracked in the user's own repository: nothing was added there


def test_large_files_and_nested_repositories_are_left_out(tmp_path, folder):
    with open(folder / "big.bin", "wb") as f:
        f.truncate(MAX_FILE_BYTES + 1)
    nested = folder / "vendor" / "lib"
    nested.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(nested)], check=True)
    (nested / "f").write_text("x")
    snapshot = repo_for(tmp_path, folder).snapshot("refs/cactus/snapshot/r1", "start")
    assert snapshot.too_large == ["big.bin"]
    assert snapshot.nested_repos == ["vendor/lib"]


def result_from(tmp_path, repo, base, change):
    """What the instance does: the folder changed elsewhere, committed on top of the snapshot."""
    other = tmp_path / "instance"
    repo.materialize(base, other)
    change(other)
    instance = ShadowRepo(repo.git_dir, other)
    return instance.snapshot("refs/cactus/result/r1", "end", parent=base).commit


def test_result_applied_where_the_user_changed_nothing(tmp_path, folder):
    repo = repo_for(tmp_path, folder)
    base = repo.snapshot("refs/cactus/snapshot/r1", "start").commit

    def change(work):
        (work / "src" / "app.py").write_text("print('v2')\n")
        (work / "src" / "new.py").write_text("new\n")
        (work / "README.md").unlink()

    result = result_from(tmp_path, repo, base, change)
    assert sorted(repo.changes(base, result)) == [("A", "src/new.py"), ("D", "README.md"), ("M", "src/app.py")]
    (folder / "notes.txt").write_text("mine, written meanwhile\n")  # not in the result: no conflict
    outcome = repo.apply(base, result, tmp_path / "elsewhere")
    assert outcome.elsewhere is None and not outcome.conflicts
    assert (folder / "src" / "app.py").read_text() == "print('v2')\n"
    assert (folder / "src" / "new.py").exists() and not (folder / "README.md").exists()
    assert (folder / ".env").read_text() == "TOKEN=secret\n" and (folder / "notes.txt").exists()


def test_result_goes_elsewhere_when_both_changed_a_file(tmp_path, folder):
    repo = repo_for(tmp_path, folder)
    base = repo.snapshot("refs/cactus/snapshot/r1", "start").commit
    result = result_from(tmp_path, repo, base, lambda work: (work / "src" / "app.py").write_text("agent\n"))
    (folder / "src" / "app.py").write_text("user\n")
    outcome = repo.apply(base, result, tmp_path / "work.cactus-r1")
    assert outcome.conflicts == ["src/app.py"] and outcome.elsewhere == tmp_path / "work.cactus-r1"
    assert (folder / "src" / "app.py").read_text() == "user\n"
    assert (tmp_path / "work.cactus-r1" / "src" / "app.py").read_text() == "agent\n"


def test_symlinks_are_reported(tmp_path, folder):
    repo = repo_for(tmp_path, folder)
    base = repo.snapshot("refs/cactus/snapshot/r1", "start").commit
    result = result_from(tmp_path, repo, base, lambda work: (work / "link").symlink_to("/etc/passwd"))
    assert repo.symlinks(result, ["link", "src/app.py"]) == ["link"]


def test_the_folders_git_config_is_never_read(tmp_path, folder):
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    marker = tmp_path / "ran"
    subprocess.run(["git", "-C", str(folder), "config", "core.fsmonitor", f"touch {marker}"], check=True)
    repo_for(tmp_path, folder).snapshot("refs/cactus/snapshot/r1", "start")
    assert not marker.exists()


def test_a_file_never_sent_is_never_overwritten(tmp_path, folder):
    """The agent un-ignores and writes a file of the user's that stayed home: a conflict, not an overwrite."""
    (folder / ".gitignore").write_text("local.yaml\n")
    (folder / "local.yaml").write_text("mine\n")
    repo = repo_for(tmp_path, folder)
    base = repo.snapshot("refs/cactus/snapshot/r1", "start").commit

    def change(work):
        (work / ".gitignore").write_text("")
        (work / "local.yaml").write_text("the agent's\n")

    result = result_from(tmp_path, repo, base, change)
    outcome = repo.apply(base, result, tmp_path / "elsewhere")
    assert "local.yaml" in outcome.conflicts and outcome.elsewhere is not None
    assert (folder / "local.yaml").read_text() == "mine\n"


def test_a_file_never_sent_is_never_replaced_by_a_directory(tmp_path, folder):
    """The agent makes a directory where the folder has a file that stayed home: a conflict, nothing deleted."""
    (folder / ".gitignore").write_text("data.db\nlinked\n")
    (folder / "data.db").write_text("mine\n")
    (folder / "linked").symlink_to(folder / "src")
    repo = repo_for(tmp_path, folder)
    base = repo.snapshot("refs/cactus/snapshot/r1", "start").commit

    def change(work):
        (work / ".gitignore").write_text("")
        for name in (".env", "deploy/terraform.tfstate", "data.db", "linked"):
            (work / name).mkdir(parents=True)
            (work / name / "x").write_text("the agent's\n")

    result = result_from(tmp_path, repo, base, change)
    outcome = repo.apply(base, result, tmp_path / "elsewhere")
    assert {".env/x", "deploy/terraform.tfstate/x", "data.db/x", "linked/x"} <= set(outcome.conflicts)
    assert outcome.elsewhere is not None
    assert (folder / ".env").read_text() == "TOKEN=secret\n" and (folder / "data.db").read_text() == "mine\n"
    assert (folder / "deploy" / "terraform.tfstate").read_text() == "{}" and (folder / "linked").is_symlink()


def test_a_sent_file_the_result_turns_into_a_directory_is_applied(tmp_path, folder):
    repo = repo_for(tmp_path, folder)
    base = repo.snapshot("refs/cactus/snapshot/r1", "start").commit

    def change(work):
        (work / "README.md").unlink()
        (work / "README.md").mkdir()
        (work / "README.md" / "index.md").write_text("readme\n")

    result = result_from(tmp_path, repo, base, change)
    outcome = repo.apply(base, result, tmp_path / "elsewhere")
    assert not outcome.conflicts and (folder / "README.md" / "index.md").read_text() == "readme\n"
