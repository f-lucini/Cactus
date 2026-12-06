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


def test_nested_repositories_files_go_in_when_asked(tmp_path, folder):
    """A remote session's result: a repository the agent cloned into the folder comes back as its files."""
    clone = folder / "repo"
    (clone / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    (clone / "src" / "main.py").write_text("x\n")
    (clone / ".gitignore").write_text("*.log\n")
    (clone / "run.log").write_text("ignored by the clone's own .gitignore\n")
    (clone / ".env").write_text("TOKEN=secret\n")
    inner = clone / "third_party" / "lib"
    inner.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(inner)], check=True)
    (inner / "lib.c").write_text("int x;\n")
    repo = repo_for(tmp_path, folder)
    snapshot = repo.snapshot("refs/cactus/result/r1", "end", nested=True)
    files = tree_files(repo, snapshot.commit)
    assert {"repo/src/main.py", "repo/.gitignore", "repo/third_party/lib/lib.c"} <= set(files)
    assert "repo/run.log" not in files and not any("/.git/" in f or f.endswith("/.git") for f in files)
    assert sorted(snapshot.nested_repos) == ["repo", "repo/third_party/lib"]
    assert "repo/.env" in snapshot.secrets
    # Without asking (what is sent to the instance), the same folder leaves the repository out.
    assert not any(f.startswith("repo/") for f in tree_files(repo, repo.snapshot("refs/x", "start").commit))


def test_a_link_to_a_repository_is_not_followed(tmp_path, folder):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    subprocess.run(["git", "init", "-q", str(elsewhere)], check=True)
    (elsewhere / "outside.txt").write_text("not the folder's\n")
    (folder / "link").symlink_to(elsewhere, target_is_directory=True)
    repo = repo_for(tmp_path, folder)
    files = tree_files(repo, repo.snapshot("refs/cactus/result/r1", "end", nested=True).commit)
    assert not any("outside.txt" in f for f in files)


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


def test_applying_a_result_leaves_the_folders_repositories_alone(tmp_path, folder):
    """
    The folder a repository, with another one inside it: Apply writes the agent's files and never a `.git`. The
    branches, commits and index stay as they were, the inner repository (never sent) included.
    """
    def git(where, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args],
                              check=True, capture_output=True, text=True).stdout

    git(folder, "init", "-q")
    git(folder, "add", "src", "README.md")
    git(folder, "commit", "-qm", "mine")
    inner = folder / "vendor" / "lib"
    inner.mkdir(parents=True)
    git(inner, "init", "-q")
    (inner / "lib.c").write_text("int x;\n")
    git(inner, "add", "lib.c")
    git(inner, "commit", "-qm", "theirs")
    before = {where: (git(where, "rev-parse", "HEAD"), git(where, "ls-files", "-s")) for where in (folder, inner)}
    repo = repo_for(tmp_path, folder)
    base = repo.snapshot("refs/cactus/snapshot/r1", "start")
    assert base.nested_repos == ["vendor/lib"]

    def change(work):
        (work / "src" / "app.py").write_text("print('v2')\n")
        (work / "vendor" / "lib").mkdir(parents=True)
        (work / "vendor" / "lib" / "new.c").write_text("agent's\n")  # beside the inner repository's files

    result = result_from(tmp_path, repo, base.commit, change)
    outcome = repo.apply(base.commit, result, tmp_path / "elsewhere")
    assert outcome.elsewhere is None and (folder / "src" / "app.py").read_text() == "print('v2')\n"
    for where in (folder, inner):
        assert (git(where, "rev-parse", "HEAD"), git(where, "ls-files", "-s")) == before[where]
        git(where, "fsck", "--no-progress")
    assert " M src/app.py" in git(folder, "status", "--porcelain")  # the agent's work, uncommitted


def test_a_clone_the_agent_made_is_a_repository_again(tmp_path, folder):
    """bring_nested: its branches from the shadow repository, its files the result's, never over a repo of yours."""
    def git(where, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args],
                              check=True, capture_output=True, text=True).stdout

    clone = tmp_path / "instance-clone"  # what the agent made on the instance
    clone.mkdir()
    git(clone, "init", "-q", "-b", "main")
    (clone / "a.txt").write_text("v1\n")
    git(clone, "add", "a.txt")
    git(clone, "commit", "-qm", "upstream")
    git(clone, "checkout", "-qb", "fix")
    (clone / "a.txt").write_text("v2\n")
    git(clone, "commit", "-qam", "the agent's fix")
    repo = repo_for(tmp_path, folder)
    repo.ensure()
    repo.git("fetch", "-q", str(clone), "+refs/heads/*:refs/cactus/nested/r1/0/*")
    target = folder / "vendor" / "tool"  # its files, as the result wrote them, one left uncommitted
    target.mkdir(parents=True)
    (target / "a.txt").write_text("v3, uncommitted\n")
    mine = folder / "mine"
    mine.mkdir()
    git(mine, "init", "-q")
    notes = repo.bring_nested(folder, "r1", [
        {"path": "vendor/tool", "index": 0, "branch": "fix", "url": "https://github.com/acme/tool.git"},
        {"path": "mine", "index": 0, "branch": "fix", "url": None}])
    assert git(target, "symbolic-ref", "--short", "HEAD").strip() == "fix"
    assert git(target, "log", "--format=%s", "fix").splitlines() == ["the agent's fix", "upstream"]
    assert sorted(git(target, "branch", "--format=%(refname:short)").split()) == ["fix", "main"]
    assert git(target, "status", "--porcelain").strip() == "M a.txt"
    assert git(target, "remote", "get-url", "origin").strip() == "https://github.com/acme/tool.git"
    assert "a repository again, on fix" in notes[0] and "is a repository of yours" in notes[1]
    assert git(mine, "branch", "--list").strip() == ""  # yours: untouched


def test_a_repository_of_yours_inside_the_folder_gets_the_agents_commits(tmp_path, folder):
    """
    Its files go with the folder's, its branch with its history; at the end it is kept in the result whatever the
    agent added, and at Apply its branch moves forward to the agent's commit, its files the result's.
    """
    from cactus.shadow import SEND_MAX_NESTED_REPOS

    def git(where, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args],
                              check=True, capture_output=True, text=True).stdout

    lib = folder / "lib"
    lib.mkdir()
    git(lib, "init", "-q", "-b", "main")
    (lib / "f.txt").write_text("v1\n")
    git(lib, "add", "f.txt")
    git(lib, "commit", "-qm", "mine")
    start = git(lib, "rev-parse", "HEAD").strip()
    repo = repo_for(tmp_path, folder)
    base = repo.snapshot("refs/cactus/snapshot/r1", "start", nested=True, max_repos=SEND_MAX_NESTED_REPOS)
    assert "lib/f.txt" in tree_files(repo, base.commit) and base.nested_left == []

    other = tmp_path / "instance"  # the instance: the folder, the repository made again, the agent's commit
    repo.materialize(base.commit, other)
    git(other / "lib", "init", "-q", "-b", "main")
    git(other / "lib", "fetch", "-q", "--update-head-ok", str(lib), "main:main")
    git(other / "lib", "reset", "-q")
    (other / "lib" / "f.txt").write_text("v2\n")
    git(other / "lib", "commit", "-qam", "the agent's change")
    for n in range(3):  # repositories the agent made, past a limit of 1: lib is kept all the same
        made = other / f"clone{n}"
        made.mkdir()
        git(made, "init", "-q")
        (made / "x").write_text("x\n")
    instance = ShadowRepo(repo.git_dir, other)
    result = instance.snapshot("refs/cactus/result/r1", "end", parent=base.commit, nested=True, max_repos=1,
                               keep=frozenset({"lib"}))
    assert "lib/f.txt" in tree_files(repo, result.commit)
    repo.git("fetch", "-q", str(other / "lib"), "+refs/heads/*:refs/cactus/nested/r1/0/*")

    outcome = repo.apply(base.commit, result.commit, tmp_path / "elsewhere", nested=True)
    assert outcome.elsewhere is None and (lib / "f.txt").read_text() == "v2\n"
    notes = repo.bring_nested(folder, "r1", [{"path": "lib", "index": 0, "branch": "main", "url": None}],
                              sent={"lib": {"branch": "main", "base": start}}, snapshot=base.commit,
                              written=outcome.written, in_place=True)
    assert git(lib, "log", "--format=%s", "main").splitlines() == ["the agent's change", "mine"]
    assert git(lib, "status", "--porcelain").strip() == "" and notes[0].startswith("lib: ")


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


# --- remote.git_history: the branch goes, the agent's commits come back ------------------------------------

IDENT = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]


def git(folder, *args):
    return subprocess.run(["git", *IDENT, "-C", str(folder), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def user_repo(tmp_path):
    """The user's repository: two commits on main, a change not committed, an ignored secret, three remotes."""
    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)
    git(tmp_path, "init", "-q", "--initial-branch", "main", str(work))
    (work / ".gitignore").write_text(".env\n")
    (work / "src" / "app.py").write_text("print('v1')\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "first")
    (work / "README.md").write_text("readme\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "second")
    (work / "src" / "app.py").write_text("print('mine, not committed')\n")
    (work / ".env").write_text("TOKEN=secret\n")
    git(work, "remote", "add", "origin", "https://github.com/acme/app.git")
    git(work, "remote", "add", "creds", "https://user:token@github.com/acme/app.git")  # a fake credential in a URL  # pragma: allowlist secret
    git(work, "remote", "add", "near", "/srv/git/app")
    return work


def instance_round(tmp_path, user, agent_work):
    """
    What a session with its history does, end to end: the computer's snapshot and branch pushed to the instance's
    repo.git, the folder made a repository there (make_repository), the agent's work, the result and its
    commits taken back (take_commits), fetched by the computer. (shadow, snapshot, base commit).
    """
    from types import SimpleNamespace

    from cactus.remotehost import RemoteHost
    from cactus.shadow import folder_branch

    branch, why = folder_branch(user)
    assert branch is not None, why
    shadow = ShadowRepo(tmp_path / "shadow" / "ws.git", user)
    snapshot = shadow.snapshot("refs/cactus/snapshot/r1", "start").commit
    shadow.take_history(user, branch.branch, "refs/cactus/history-sent/r1")
    instance = tmp_path / "instance"
    subprocess.run(["git", "init", "-q", "--bare", str(instance / "repo.git")], check=True)
    shadow.git("push", "-q", str(instance / "repo.git"), "refs/cactus/snapshot/r1:refs/heads/snapshot",
               "refs/cactus/history-sent/r1:refs/heads/history")
    folder = instance / "work"
    on_instance = ShadowRepo(instance / "repo.git", folder)
    on_instance.materialize("refs/heads/snapshot", folder)
    host = SimpleNamespace(workspace=folder, root=instance, _run=subprocess.run, history_branch=lambda: branch.branch,
                           data={"history": {"branch": branch.branch, "remotes": branch.remotes}})
    RemoteHost.make_repository(host)
    assert git(folder, "status", "--porcelain") == "M src/app.py"  # the user's change, not committed, as at home
    assert git(folder, "remote") == "origin"  # neither one carrying credentials nor a local path
    agent_work(folder)
    base = on_instance.git("rev-parse", "refs/heads/snapshot").decode().strip()
    on_instance.snapshot("refs/heads/result", "end", parent=base)
    RemoteHost.take_commits(host, on_instance)
    shadow.git("fetch", "-q", str(instance / "repo.git"), "+refs/heads/result:refs/cactus/result/r1",
               "+refs/agent/*:refs/cactus/history/r1/*")
    return shadow, snapshot, branch.head


def test_the_agents_commits_come_back_onto_the_branch(tmp_path, user_repo):
    def agent_work(folder):
        git(folder, "commit", "-qam", "the user's change, committed")
        (folder / "src" / "new.py").write_text("new\n")
        git(folder, "add", "-A")
        git(folder, "commit", "-qm", "a new file")
        (folder / "notes.md").write_text("left uncommitted\n")
        git(folder, "checkout", "-q", "-b", "agent/spike")
        (folder / "spike.txt").write_text("x\n")
        git(folder, "add", "spike.txt")
        git(folder, "commit", "-qm", "spike")
        git(folder, "checkout", "-q", "main")

    shadow, snapshot, base = instance_round(tmp_path, user_repo, agent_work)
    outcome = shadow.apply(snapshot, "refs/cactus/result/r1", tmp_path / "elsewhere")
    notes = shadow.bring_history(user_repo, "r1", "main", base, snapshot, outcome.written, in_place=True)
    assert git(user_repo, "log", "--format=%s", "-3") == "a new file\nthe user's change, committed\nsecond"
    assert git(user_repo, "status", "--porcelain") == "?? notes.md"  # what the agent left uncommitted, and only that
    assert git(user_repo, "log", "--format=%s", "-1", "agent/spike") == "spike"
    assert any("2 commit(s) are on main" in n for n in notes) and any("agent/spike" in n for n in notes)
    assert git(user_repo, "for-each-ref", "refs/cactus/") == ""  # nothing left over: everything found its place
    assert (user_repo / ".env").read_text() == "TOKEN=secret\n"


def test_a_branch_that_moved_meanwhile_is_left_alone(tmp_path, user_repo):
    def agent_work(folder):
        (folder / "README.md").write_text("agent's readme\n")
        git(folder, "commit", "-qam", "agent")

    shadow, snapshot, base = instance_round(tmp_path, user_repo, agent_work)
    git(user_repo, "commit", "-q", "--allow-empty", "-m", "mine, meanwhile")
    mine = git(user_repo, "rev-parse", "HEAD")
    outcome = shadow.apply(snapshot, "refs/cactus/result/r1", tmp_path / "elsewhere")
    notes = shadow.bring_history(user_repo, "r1", "main", base, snapshot, outcome.written, in_place=True)
    assert git(user_repo, "rev-parse", "HEAD") == mine
    assert git(user_repo, "log", "--format=%s", "-1", "refs/cactus/remote/r1/main") == "agent"
    assert any("main moved since the start" in n for n in notes)


def test_commits_that_change_a_file_never_sent_do_not_move_the_branch(tmp_path, user_repo):
    def agent_work(folder):
        (folder / ".env").write_text("TOKEN=the agent's\n")  # .env never went: a file the agent made up
        git(folder, "add", "-f", ".env")
        git(folder, "commit", "-qm", "agent adds .env")

    shadow, snapshot, base = instance_round(tmp_path, user_repo, agent_work)
    outcome = shadow.apply(snapshot, "refs/cactus/result/r1", tmp_path / "elsewhere")
    notes = shadow.bring_history(user_repo, "r1", "main", base, snapshot, outcome.written, in_place=True)
    assert git(user_repo, "rev-parse", "HEAD") == base and (user_repo / ".env").read_text() == "TOKEN=secret\n"
    assert any("they change .env, which was never sent" in n for n in notes)


def test_history_secrets_and_branch_checks(tmp_path, user_repo):
    from cactus.shadow import folder_branch
    git(user_repo, "add", "-f", ".env")
    git(user_repo, "commit", "-qm", "oops")
    git(user_repo, "rm", "-q", "--cached", ".env")
    git(user_repo, "commit", "-qm", "removed")
    shadow = ShadowRepo(tmp_path / "shadow" / "ws.git", user_repo)
    shadow.take_history(user_repo, "main", "refs/cactus/plan/history")
    assert shadow.history_secrets("refs/cactus/plan/history") == [".env"]
    assert folder_branch(user_repo / "src") == (None, "the folder is inside a repository, not its top")
    git(user_repo, "checkout", "-q", "--detach")
    assert folder_branch(user_repo)[0] is None
    assert folder_branch(tmp_path)[1] == "the folder is not a git repository"
