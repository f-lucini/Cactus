"""
Updates: telling the user that a release exists, and installing it only when they ask.

A release is a signed git tag `vX.Y.Z` of the GitHub repository, with a
GitHub release whose notes start with the release's highlights as bullets and
carry a `Security` heading when it fixes a vulnerability (docs/design/overview.md,
Updates). Two halves, kept apart on purpose:

- The check (`update_check`, on by default): at most once a day the Web UI's
  server, or `cactus start` in the background, asks GitHub's API for the
  latest releases. An anonymous GET with no version, id or session data in it;
  the answer is hostile input like anything from the network: every field is
  type-checked and clipped, the notes are reduced to plain-text highlights,
  and the links the UI shows are built here from the repository and the tag,
  never taken from the answer. The result is cached in ~/.cactus, so the CLI
  and the UI read it without a network call. A check never installs anything.
- The update (`./install.sh --update`, which runs `main` below), run by the
  user: in the git checkout Cactus runs from, with no session running and no local changes, it fetches the
  tags, verifies the newest release tag's SSH signature against the signers
  listed by the version *already installed* (`.github/release-signers`, read
  from HEAD, never from what was just fetched: whoever could change the
  repository could change that file too), shows what changes, asks, and only
  then fast-forwards and reinstalls. Then the version just installed, in a
  process of its own, says which templates the user may have deployed in AWS
  changed since the commit it replaced (`--deployed-since`): what to deploy
  again is that version's knowledge, not the one being replaced, which may
  predate the check or the template. Without a signers file, or with a
  signature that does not check out, it says so and stops (the first: unless
  the user says to go on).

The repository is the one the checkout was cloned from (its `origin`, when on
github.com), else RELEASES_REPOSITORY: a fork checks its own releases.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from . import __version__
from .config import Config, Layout
from .credentials import atomic_write

# owner/name on github.com, for an installation that is not a clone of it
# (or a clone without an origin there). Empty: no check is made.
RELEASES_REPOSITORY = "f-lucini/Cactus"
CHECKOUT = Path(__file__).resolve().parent.parent
SIGNERS_FILE = ".github/release-signers"
CACHE_FILE = "update-check.json"
CHECK_EVERY = timedelta(days=1)
TIMEOUT = 5
MAX_ANSWER = 1024 * 1024
MAX_RELEASES = 10
MAX_HIGHLIGHTS = 6
MAX_TEXT = 200

VERSION = re.compile(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,6})$")
REPOSITORY = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
GITHUB_REMOTE = re.compile(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                           r"([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")
BULLET = re.compile(r"^\s*[-*]\s+(.+)$")
LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
SECURITY_HEADING = re.compile(r"(?im)^#{1,6}\s*security\b")
COMMIT = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")

_lock = threading.Lock()

# The optional AWS side, deployed from these templates into the user's accounts:
# an update changes the file here, never the stack already deployed from it.
DEPLOYED_TEMPLATES = {
    "templates/cactus-athena-audit.yaml": "the Athena table (cactus-athena-audit): run cactus setup again, "
                                          "with the same file or -a",
    "templates/cactus-companion.yaml": "the sign-in companion's hosting (cactus-companion): "
                                       "run cactus setup channel companion",
    "templates/cactus-agent-role.yaml": "the cactus role (cactus-agent-role): deploy it again the way you did "
                                        "(docs: A cactus role)",
}


def parse_version(text: str) -> Optional[tuple[int, int, int]]:
    match = VERSION.match(text.strip()) if isinstance(text, str) else None
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def _git(*args: str, cwd: Path = CHECKOUT, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)


def is_checkout(root: Path = CHECKOUT) -> bool:
    return (root / ".git").exists() and (root / "pyproject.toml").is_file()


def repository(root: Path = CHECKOUT) -> str:
    """owner/name of the releases: the checkout's origin on github.com, else RELEASES_REPOSITORY ('' = none)."""
    if is_checkout(root):
        try:
            url = _git("remote", "get-url", "origin", cwd=root, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            url = ""
        match = GITHUB_REMOTE.match(url)
        if match:
            return match[1]
    return RELEASES_REPOSITORY if REPOSITORY.match(RELEASES_REPOSITORY) else ""


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch.isprintable()).strip()[:limit]


def highlights(notes: str) -> list[str]:
    """The notes' first bullets as plain text: the release's main changes, by convention."""
    items = []
    for line in notes.splitlines():
        match = BULLET.match(line)
        if match:
            item = _text(LINK.sub(r"\1", match[1]).replace("**", "").replace("__", ""))
            if item:
                items.append(item)
        if len(items) >= MAX_HIGHLIGHTS:
            break
    return items


def parse_releases(answer: Any, repo: str) -> list[dict[str, Any]]:
    """GitHub's list of releases -> the published, final ones, newest first, every field checked."""
    releases = []
    for item in answer if isinstance(answer, list) else []:
        if not isinstance(item, dict) or item.get("draft") is not False or item.get("prerelease") is not False:
            continue
        tag = item.get("tag_name")
        version = parse_version(tag) if isinstance(tag, str) else None
        if version is None:
            continue
        notes = item.get("body") if isinstance(item.get("body"), str) else ""
        releases.append({
            "version": ".".join(map(str, version)),
            "tag": tag,
            "name": _text(item.get("name")) or tag,
            "date": _text(item.get("published_at"), 32),
            "highlights": highlights(notes[:MAX_ANSWER]),
            "security": bool(SECURITY_HEADING.search(notes)),
            # Built here: a link in the answer could point anywhere.
            "url": f"https://github.com/{repo}/releases/tag/{tag}",
        })
    releases.sort(key=lambda r: parse_version(r["version"]), reverse=True)
    return releases[:MAX_RELEASES]


def fetch(repo: str) -> Any:
    """GitHub's latest releases of `repo` (anonymous; the host's HTTPS_PROXY applies)."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases?per_page={MAX_RELEASES}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "cactus-update-check"})
    # nosemgrep: dynamic-urllib-use-detected (a fixed https URL)
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # a fixed https URL  # nosec B310
        return json.loads(response.read(MAX_ANSWER + 1)[:MAX_ANSWER])


def _cache_path(layout: Optional[Layout]) -> Path:
    return (layout or Layout()).base / CACHE_FILE


def _read_cache(layout: Optional[Layout]) -> dict[str, Any]:
    path = _cache_path(layout)
    try:
        if path.is_symlink():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def status(config: Optional[Config] = None, layout: Optional[Layout] = None) -> dict[str, Any]:
    """
    What the UI and the CLI show, from the cache only: the releases newer
    than the one running (newest first), whether one of them fixes a security
    issue, and whether the user dismissed the newest.
    """
    cache = _read_cache(layout)
    current = parse_version(__version__) or (0, 0, 0)
    repo = repository()
    releases = cache.get("releases") if cache.get("repository") == repo else []
    newer = [r for r in releases or [] if isinstance(r, dict) and (parse_version(str(r.get("version"))) or (0,)) > current]
    return {
        "enabled": config.update_check if config else True,
        "repository": repo,
        "current": __version__,
        "latest": newer[0]["version"] if newer else __version__,
        "newer": newer,
        "security": any(r.get("security") is True for r in newer),
        "checked": cache.get("checked") if isinstance(cache.get("checked"), str) else None,
        "error": cache.get("error") if isinstance(cache.get("error"), str) else None,
        "dismissed": bool(newer) and cache.get("dismissed") == newer[0]["version"],
        "checkout": is_checkout(),
    }


def due(layout: Optional[Layout] = None) -> bool:
    """Whether the last check is more than a day old (or there was none)."""
    try:
        checked = datetime.fromisoformat(str(_read_cache(layout).get("checked")))
    except ValueError:
        return True
    return datetime.now(timezone.utc) - checked > CHECK_EVERY


def check(config: Config, layout: Optional[Layout] = None, force: bool = False,
          get: Optional[Callable[[str], Any]] = None) -> dict[str, Any]:
    """
    Ask GitHub when the check is on and due (or `force`, a user's "check
    now"), save the answer, and return status(). A failure is recorded, never
    raised: the check is a convenience.
    """
    repo = repository()
    if not repo or not (force or (config.update_check and due(layout))):
        return status(config, layout)
    with _lock:
        cache = _read_cache(layout)
        cache.update(repository=repo, checked=datetime.now(timezone.utc).isoformat(timespec="seconds"), error=None)
        try:
            cache["releases"] = parse_releases((get or fetch)(repo), repo)
        except (OSError, ValueError, urllib.error.URLError) as e:
            cache["error"] = _text(f"cannot reach GitHub: {e}")
        path = _cache_path(layout)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(cache, indent=2), 0o600)
    return status(config, layout)


def check_in_background(config: Config, layout: Optional[Layout] = None) -> None:
    """check(), on a daemon thread when one is due: a start never waits for GitHub."""
    if config.update_check and repository() and due(layout):
        threading.Thread(target=check, args=(config, layout), daemon=True, name="cactus-update-check").start()


def dismiss(version: str, layout: Optional[Layout] = None) -> None:
    """No banner for `version` any more (a newer release brings it back)."""
    with _lock:
        cache = _read_cache(layout)
        cache["dismissed"] = ".".join(map(str, parse_version(version) or ())) or None
        path = _cache_path(layout)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(cache, indent=2), 0o600)


def notice(config: Config, layout: Optional[Layout] = None) -> Optional[str]:
    """One line for the terminal when a newer release is known (from the cache), else None."""
    info = status(config, layout)
    if not info["enabled"] or not info["newer"]:
        return None
    what = "fixes a security issue" if info["security"] else "is available"
    return (f"Cactus {info['latest']} {what} (you have {info['current']}): run {CHECKOUT / 'install.sh'} --update "
            f"to see what changes.")


# --- ./install.sh --update -------------------------------------------------


class UpdateError(Exception):
    """The update cannot go ahead; the message says why and what to do."""


def running_sessions(layout: Optional[Layout] = None) -> list[str]:
    """The ids of the sessions whose process is alive: the code must not change under them."""
    from .host import process_alive
    from .session import read_active

    found = []
    for active_file in sorted((layout or Layout()).workspaces.glob("*/active.json")):
        active = read_active(active_file)
        try:
            if active and process_alive(int(active["pid"])):
                found.append(str(active.get("session_id")))
        except (TypeError, ValueError, KeyError):
            continue
    return found


def release_tags(root: Path = CHECKOUT) -> list[str]:
    """The checkout's release tags, newest first."""
    tags = [t for t in _git("tag", "--list", "v*", cwd=root).stdout.split() if parse_version(t)]
    return sorted(tags, key=parse_version, reverse=True)


def verify(tag: str, root: Path = CHECKOUT) -> Optional[str]:
    """
    None when `tag` carries an SSH signature by a signer the installed version
    lists, else why not. The signers come from HEAD, before anything changes.
    """
    signers = _git("show", f"HEAD:{SIGNERS_FILE}", cwd=root)
    if signers.returncode != 0 or not signers.stdout.strip():
        return f"the installed version lists no release signers ({SIGNERS_FILE})"
    signed = _git("cat-file", "tag", tag, cwd=root).stdout
    if "-----BEGIN SSH SIGNATURE-----" not in signed:
        return f"{tag} is not a tag signed with SSH"
    # The signature covers the name the signer gave the tag, not the name it is fetched under: an older
    # release's genuine tag, pushed again as a newer one, would check out and pin the checkout to it.
    if f"tag {tag}" not in signed.split("\n\n", 1)[0].splitlines():
        return f"{tag} is another release's signed tag under this name"
    if not shutil.which("ssh-keygen"):
        # git checks SSH signatures with it: without it a genuine release would look forged.
        raise UpdateError("checking the release's signature needs ssh-keygen: install the OpenSSH client "
                          "(./install.sh does), then run the update again.")
    with tempfile.TemporaryDirectory(prefix="cactus-update-") as tmp:
        allowed = Path(tmp) / "allowed_signers"
        allowed.write_text(signers.stdout, encoding="utf-8")
        result = _git("-c", f"gpg.ssh.allowedSignersFile={allowed}", "verify-tag", tag, cwd=root)
    if result.returncode != 0:
        return f"the signature of {tag} does not check out: {(result.stderr or result.stdout).strip()[-300:]}"
    return None


def update(config: Config, assume_yes: bool = False, ask: Callable[[str], str] = input,
           out: Callable[[str], None] = print, layout: Optional[Layout] = None, root: Path = CHECKOUT,
           install: Optional[Callable[[Path], None]] = None,
           after: Optional[Callable[[str, Path], bool]] = None) -> bool:
    """
    Install the newest release, as described in the module's docstring.
    Returns True when one was installed, False when there was nothing to do
    or the user said no.

    Raises:
        UpdateError: not a git checkout, a session running, local changes, the
            fetch failed, the tag is not ahead of the checkout, or its
            signature does not check out.
    """
    if not is_checkout(root):
        raise UpdateError(f"{root} is not a git checkout: update Cactus the way you installed it.")
    sessions = running_sessions(layout)
    if sessions:
        raise UpdateError(f"stop the running sessions first ({', '.join(sessions)}): their code would change under them.")
    if _git("status", "--porcelain", "--untracked-files=no", cwd=root).stdout.strip():
        raise UpdateError(f"{root} has local changes: commit or stash them first (git status).")
    out("Fetching the releases...")
    # No --force: a release tag that moved is refused by git, and so is the update.
    fetched = _git("fetch", "--tags", "origin", cwd=root, timeout=300)
    if fetched.returncode != 0:
        raise UpdateError(f"git fetch failed: {(fetched.stderr or fetched.stdout).strip()[-400:]}")
    current = parse_version(__version__) or (0, 0, 0)
    tags = [t for t in release_tags(root) if parse_version(t) > current]
    if not tags:
        out(f"Cactus {__version__} is the latest release.")
        return False
    tag = tags[0]
    if _git("merge-base", "--is-ancestor", "HEAD", tag, cwd=root).returncode != 0:
        raise UpdateError(f"{tag} does not follow from the commit checked out (your own commits, or another branch): "
                          f"update by hand (docs: Updating).")

    info = next((r for r in status(config, layout)["newer"] if r.get("tag") == tag), None)
    out(f"\nCactus {tag.lstrip('v')} (you have {__version__}):")
    for line in (info or {}).get("highlights", []):
        out(f"  - {line}")
    if info and info.get("security"):
        out("  This release fixes a security issue.")
    count = _git("rev-list", "--count", f"HEAD..{tag}", cwd=root).stdout.strip() or "?"
    out(f"  {count} commits; release notes: {(info or {}).get('url') or 'on GitHub'}")

    problem = verify(tag, root)
    if problem and "lists no release signers" not in problem:
        raise UpdateError(f"not installed: {problem}. Report it (SECURITY.md) rather than installing by hand.")
    if problem and assume_yes:  # nobody is there to weigh the warning: a tag no key vouches for is not installed
        raise UpdateError(f"not installed: {problem}, so {tag} cannot be verified; run without -y to decide.")
    if problem:
        out(f"\nWarning: {problem}, so {tag} cannot be verified.")
    if not assume_yes and ask(f"\nInstall {tag}? [y/N] ").strip().lower() not in ("y", "yes"):
        out("Nothing changed.")
        return False

    before = _git("rev-parse", "HEAD", cwd=root).stdout.strip()
    branch = _git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=root).stdout.strip()
    moved = _git("merge", "--ff-only", tag, cwd=root) if branch else _git("checkout", "--detach", tag, cwd=root)
    if moved.returncode != 0:
        raise UpdateError(f"cannot move to {tag}: {(moved.stderr or moved.stdout).strip()[-400:]}")
    (install or reinstall)(root)
    out(f"\nCactus {tag.lstrip('v')} is installed. Restart the Web UI if it runs: cactus-ui --stop && cactus-ui. "
        "The VS Code extension, if you use it, is rebuilt by hand (docs: Updating). "
        "Images are rebuilt by the next session that needs them.")
    # The version just installed says what to deploy again; this one's list, if that one cannot run.
    if not (after or deployed_since_new_code)(before, root):
        deployed_notice(before, root, out)
    return True


def deployed_since_new_code(before: str, root: Path) -> bool:
    """
    Run the checkout's own (just installed) deployed_notice in a new process:
    this process still runs the replaced version's code. The code is the
    release just verified and installed; the old commit is passed as a
    validated hex id. False when it could not run.
    """
    if not COMMIT.match(before):
        return False
    try:
        return subprocess.run([sys.executable, "-m", "cactus.updates", "--deployed-since", before],
                              cwd=root, timeout=120).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def changed_templates(since: str, root: Path = CHECKOUT, until: str = "HEAD") -> list[str]:
    """What the user deployed from a template changed between two commits (DEPLOYED_TEMPLATES), and how to deploy it again."""
    diff = _git("diff", "--name-only", since, until, "--", *DEPLOYED_TEMPLATES, cwd=root)
    changed = set(diff.stdout.split()) if diff.returncode == 0 else set()
    return [what for path, what in DEPLOYED_TEMPLATES.items() if path in changed]


def deployed_notice(since: str, root: Path = CHECKOUT, out: Callable[[str], None] = print) -> None:
    """The warning for what changed in the deployed templates since `since` (the commit an update replaced)."""
    redeploy = changed_templates(since, root)
    if redeploy:
        out("\nWarning: this release changes what is deployed in AWS. Where you deployed it, it stays as it was "
            "until you deploy it again:")
        for what in redeploy:
            out(f"  - {what}")


def reinstall(root: Path) -> None:
    """The package's dependencies, and the Web UI's page when it was built, from the files just checked out."""
    web = root / "ui" / "web"
    # The Web UI's server packages only where it was installed (./install.sh --ui).
    target = f"{root}[ui]" if (web / "dist").is_dir() else str(root)
    print("Installing the Python package...")
    if subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-e", target]).returncode != 0:
        print(f"pip failed: run it again with {sys.executable} -m pip install -e '{target}'")
    if (web / "dist").is_dir():
        print("Building the Web UI (npm ci: the versions of the lock file, no install scripts)...")
        try:
            ok = node_builds_ui() and all(subprocess.run(command, cwd=web).returncode == 0 for command in (
                ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], ["npm", "run", "build"]))
        except OSError:
            ok = False
        if not ok:
            print(f"The Web UI was not rebuilt: with Node.js 20.19 or 22.12 and later (Vite's), run "
                  f"(cd {web} && npm ci --ignore-scripts && npm run build)")


def node_builds_ui() -> bool:
    """Whether the host's Node.js builds the Web UI (Vite 8: 20.19 or 22.12 and later)."""
    try:
        version = subprocess.run(["node", "-p", "process.versions.node"], capture_output=True, text=True,
                                 timeout=10).stdout.strip()
        major, minor = (int(part) for part in version.split(".")[:2])
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return major >= 23 or (major == 22 and minor >= 12) or (major == 20 and minor >= 19)


def main(argv: Optional[list[str]] = None) -> int:
    """
    `./install.sh --update [--check] [-y] [-c PATH]`: the script hands over
    to this (`python -m cactus.updates`, with exec, so bash reads no more of
    a script the update may rewrite). --check only says whether a newer
    release exists.
    """
    import argparse

    parser = argparse.ArgumentParser(prog="install.sh --update", allow_abbrev=False,
                                     description="Install the newest signed release, once you have seen what changes.")
    parser.add_argument("--check", action="store_true", help="only say whether a newer release exists")
    parser.add_argument("-y", "--yes", action="store_true", help="do not ask before installing")
    parser.add_argument("-c", "--config", type=Path, metavar="PATH",
                        help="configuration file (default ~/.cactus/cactus.yaml)")
    # Run by the update itself, with the new code, once the checkout has moved (deployed_since_new_code).
    parser.add_argument("--deployed-since", metavar="COMMIT", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.deployed_since is not None:
        if not COMMIT.match(args.deployed_since):
            print("Error: --deployed-since takes a full commit id", file=sys.stderr)
            return 2
        deployed_notice(args.deployed_since, CHECKOUT)
        return 0
    try:
        config = Config.load(config_path=args.config)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    if args.check:
        info = check(config, force=True)
        if not info["repository"]:
            print("No release channel: this installation is not a clone of a GitHub repository.")
            return 1
        if info["error"]:
            print(f"Error: {info['error']}", file=sys.stderr)
            return 1
        for release in info["newer"]:
            print(f"Cactus {release['version']}{' (security fix)' if release['security'] else ''}: {release['url']}")
            for line in release["highlights"]:
                print(f"  - {line}")
        print(f"You have {info['current']}: " + ("run ./install.sh --update to install the latest." if info["newer"]
                                                 else "the latest release."))
        return 0
    check(config, force=True)  # the highlights shown before the question
    try:
        update(config, assume_yes=args.yes)
    except UpdateError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
