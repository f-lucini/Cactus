#!/usr/bin/env bash
# Install Cactus and what it needs, on WSL, Linux and macOS.
#
#   ./install.sh                 # VS Code, asking before each install
#   ./install.sh --ide kiro      # Cursor or Kiro instead (cursor, kiro)
#   ./install.sh --attach dev-container   # VS Code's or Cursor's Dev Containers
#                                # extension instead of SSH (it forwards your SSH
#                                # agent and credentials into the container)
#   ./install.sh --check         # only say what is missing
#   ./install.sh --yes           # install without asking
#   ./install.sh --ui            # the Web UI too (cactus-ui: a local page, and the
#                                # server the VS Code extension uses); without it the
#                                # script asks at the end, --no-ui (or --yes) skips it
#   ./install.sh --update        # the newest signed release, once you have seen
#                                # what changes (--check: only say if one exists;
#                                # -y: do not ask; -c PATH: configuration file)
#
# Each prerequisite is checked first and installed only when missing: the
# system's packages (apt on Debian and Ubuntu, Homebrew on macOS; not
# tested: dnf or yum on Fedora and RHEL, pacman on Arch, zypper on openSUSE,
# which print the commands for Docker and the editor instead), the AWS CLI's
# official installer on Linux, winget for an editor on Windows (WSL). A step
# that needs a permission the script does not have (no sudo) is skipped and
# its command printed at the end, to run yourself. Cactus itself goes into a
# virtual environment in this directory, its commands linked into
# ~/.local/bin.

set -u

# `sh install.sh` (dash, zsh) would stop below on bash's syntax with an error that says nothing useful.
if [ -z "${BASH_VERSION:-}" ]; then
  echo "install.sh needs bash: run it as ./install.sh (or bash install.sh)" >&2; exit 1
fi
# Unset in some containers and minimal shells; the docker group steps name it.
USER="${USER:-$(id -un)}"

IDE=vscode
ATTACH=ssh
ASSUME_YES=0
CHECK_ONLY=0
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
MANUAL=()   # commands the user has to run
MISSING=()  # what --check found missing

UI=ask     # the Web UI: yes (--ui), no (--no-ui), or ask at the end

usage() {
  sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'
}

# --update: the release check and install are Cactus's own (src/updates.py), run
# from the venv. exec: bash must read no more of this file, which the update rewrites.
for arg in "$@"; do
  if [ "$arg" = --update ]; then
    if [ ! -x "$REPO/venv/bin/python" ]; then
      echo "Cactus is not installed in $REPO/venv yet: run ./install.sh first" >&2; exit 1
    fi
    rest=()
    for other in "$@"; do [ "$other" = --update ] || rest+=("$other"); done
    exec "$REPO/venv/bin/python" -m cactus.updates ${rest[@]+"${rest[@]}"}
  fi
done

while [ $# -gt 0 ]; do
  case "$1" in
    --ide) IDE="${2:-}"; shift 2 ;;
    --ide=*) IDE="${1#--ide=}"; shift ;;
    --attach) ATTACH="${2:-}"; shift 2 ;;
    --attach=*) ATTACH="${1#--attach=}"; shift ;;
    -y|--yes) ASSUME_YES=1; shift ;;
    --check) CHECK_ONLY=1; shift ;;
    --ui) UI=yes; shift ;;
    --no-ui) UI=no; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

EDITOR_EXT_MIN=""
case "$ATTACH" in
  ssh|dev-container) ;;
  *) echo "--attach must be ssh or dev-container" >&2; exit 2 ;;
esac
case "$IDE" in
  vscode) EDITOR_CMD=code;   EDITOR_NAME="VS Code"; EDITOR_EXT=ms-vscode-remote.remote-ssh
          DEV_CONTAINERS_EXT=ms-vscode-remote.remote-containers
          WINGET_ID=Microsoft.VisualStudioCode; BREW_CASK=visual-studio-code ;;
  cursor) EDITOR_CMD=cursor; EDITOR_NAME=Cursor;    EDITOR_EXT=anysphere.remote-ssh
          DEV_CONTAINERS_EXT=anysphere.remote-containers
          WINGET_ID=Anysphere.Cursor;            BREW_CASK=cursor ;;
  # Open Remote - SSH 0.4.0 or later: earlier releases lack a security fix.
  kiro)   EDITOR_CMD=kiro;   EDITOR_NAME=Kiro;      EDITOR_EXT=jeanp413.open-remote-ssh; EDITOR_EXT_MIN=0.4.0
          DEV_CONTAINERS_EXT=""
          WINGET_ID=Amazon.Kiro;                 BREW_CASK=kiro ;;
  *) echo "--ide must be vscode, cursor or kiro" >&2; exit 2 ;;
esac
if [ "$ATTACH" = dev-container ]; then
  if [ -z "$DEV_CONTAINERS_EXT" ]; then
    echo "Kiro attaches over SSH only: leave out --attach" >&2; exit 2
  fi
  EDITOR_EXT=$DEV_CONTAINERS_EXT
fi

say()  { printf '\033[1m==> %s\033[0m\n' "$*"; }
ok()   { printf '    ok: %s\n' "$*"; }
warn() { printf '    \033[33m%s\033[0m\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

host_editor() {  # the host's editor command; a shell in an editor's remote window has the server's remote-cli first
  local dirs dir
  IFS=: read -r -a dirs <<< "$PATH"
  for dir in "${dirs[@]}"; do
    case "$dir" in *remote-cli*) continue ;; esac
    [ -x "$dir/$1" ] && { echo "$dir/$1"; return 0; }
  done
  return 1
}

# --- platform -------------------------------------------------------------

case "$(uname -s)" in
  Darwin) PLATFORM=macos ;;
  Linux)
    # Not the kernel's name: a container on a WSL machine runs that kernel too.
    if [ -n "${WSL_DISTRO_NAME:-}" ] || [ -e /run/WSL ] || [ -e /proc/sys/fs/binfmt_misc/WSLInterop ]; then
      PLATFORM=wsl
    else
      PLATFORM=linux
    fi ;;
  *)
    echo "Cactus runs on Linux, macOS and, on Windows, inside WSL 2: open a WSL terminal" >&2
    echo "(wsl --install from an elevated PowerShell, then restart) and run this script there." >&2
    exit 1 ;;
esac
say "Platform: $PLATFORM, editor: $EDITOR_NAME, attached with: $ATTACH"

os_release() {  # os_release KEY: that field of /etc/os-release, without its quotes
  sed -n "s/^$1=[\"']\{0,1\}\([^\"']*\)[\"']\{0,1\}\$/\1/p" /etc/os-release 2>/dev/null | head -n1
}

# The package manager. apt and Homebrew are tested; dnf, yum, pacman and
# zypper install the same low-risk tools under their own names and only print
# the commands for Docker and the editor. The distribution's family
# (os-release) picks one, not the command alone: another family's manager
# (Mageia's dnf, say) names its packages differently.
OS_ID="$(os_release ID)"
OS_FAMILY=" $OS_ID $(os_release ID_LIKE) "
PKG=""
if [ "$PLATFORM" = macos ]; then PKG=brew
elif have apt-get; then PKG=apt
else
  case "$OS_FAMILY" in
    *" fedora "*|*" rhel "*|*" centos "*) if have dnf; then PKG=dnf; elif have yum; then PKG=yum; fi ;;
    *" arch "*) have pacman && PKG=pacman ;;
    *" suse "*|*" opensuse "*) have zypper && PKG=zypper ;;
  esac
fi
if [ -z "$PKG" ]; then
  echo "This script installs packages with apt (Debian, Ubuntu), dnf or yum (Fedora, RHEL), pacman (Arch) or" >&2
  echo "zypper (openSUSE). On another distribution, install the prerequisites in docs/getting-started.md" >&2
  echo "yourself, then run it again to check them." >&2
  CHECK_ONLY=1
elif [ "$PKG" != apt ] && [ "$PKG" != brew ]; then
  say "Packages: $PKG ($OS_ID; not tested: Docker and the editor are printed for you to install)"
fi

# --- helpers --------------------------------------------------------------

confirm() {  # confirm "question": yes with --yes, no with --check
  [ "$CHECK_ONLY" = 1 ] && return 1
  [ "$ASSUME_YES" = 1 ] && return 0
  local answer
  read -r -p "    $1 [Y/n] " answer </dev/tty || return 1
  case "$answer" in ""|y|Y|yes|YES) return 0 ;; *) return 1 ;; esac
}

can_root() {  # root, or sudo without a password or with a terminal to ask for one
  [ "$(id -u)" = 0 ] || { have sudo && { sudo -n true 2>/dev/null || [ -t 0 ]; }; }
}

as_root() {  # run a command as root, or keep it for the user when that is not possible
  if ! can_root; then
    warn "needs root: $*"
    MANUAL+=("sudo $*")
    return 1
  elif [ "$(id -u)" = 0 ]; then
    "$@"
  else
    sudo "$@"
  fi
}

APT_UPDATED=0
apt_install() {
  if ! can_root; then
    # The install itself kept for the user, not only the update before it: run alone, that leaves the package missing.
    warn "needs root: apt-get install $*"
    if [ "$APT_UPDATED" = 0 ]; then MANUAL+=("sudo apt-get update && sudo apt-get install -y $*"); APT_UPDATED=1
    else MANUAL+=("sudo apt-get install -y $*")
    fi
    return 1
  fi
  if [ "$APT_UPDATED" = 0 ]; then
    as_root apt-get update -qq || return 1
    APT_UPDATED=1
  fi
  as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"
}

brew_install() {  # brew_install [--cask] NAME
  if ! have brew; then
    warn "Homebrew is missing: install it from https://brew.sh, then run this script again"
    MANUAL+=("/bin/bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\"")
    return 1
  fi
  brew install "$@"
}

PACMAN_HINT=0
pkg_install() {  # pkg_install NAME...: with the system's package manager
  case "$PKG" in
    apt) apt_install "$@" ;;
    brew) brew_install "$@" ;;
    dnf|yum) as_root "$PKG" install -y -q "$@" ;;
    zypper) as_root zypper --non-interactive install "$@" ;;
    pacman)
      # -S alone: Arch does not support upgrading a few packages (-Sy), only
      # the whole system (-Syu), which is the user's call.
      as_root pacman -S --needed --noconfirm "$@" && return 0
      if [ "$PACMAN_HINT" = 0 ]; then
        PACMAN_HINT=1
        MANUAL+=("sudo pacman -Syu   # if pacman found no package or could not download it, then run this script again")
      fi
      return 1 ;;
    *) return 1 ;;
  esac
}

need() {  # need "what": record it as missing; true when it may be installed now
  MISSING+=("$1")
  warn "missing: $1"
  confirm "Install $1?"
}

manual() {  # manual "what" COMMAND...: missing, and left to the user, whose commands are printed at the end
  MISSING+=("$1")
  warn "missing: $1 (its commands are printed at the end)"
  shift
  MANUAL+=("$@")
}

find_python() {  # PYTHON: the first Python 3.10 or later with venv and ensurepip
  local candidate
  PYTHON=""
  for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
    if have "$candidate"; then
      if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null \
          && "$candidate" -m venv --help >/dev/null 2>&1 \
          && "$candidate" -c 'import ensurepip' >/dev/null 2>&1; then
        PYTHON="$candidate"; return 0
      fi
    fi
  done
  return 1
}

# --- prerequisites --------------------------------------------------------

say "Base tools"
# qrencode: the QR codes the authenticator app and the Telegram companion scan (Settings › Mobile).
for tool in git curl qrencode; do
  if have "$tool"; then ok "$tool"
  elif need "$tool"; then
    pkg_install "$tool"
    if ! have "$tool"; then
      # Said, not left for --check to find: the package manager's error is above, easy to miss in its output.
      warn "$tool is still missing: the reason is in the messages above"
      if [ "$tool" = qrencode ] && [ "$OS_ID" != fedora ] && [ "$OS_ID" != amzn ] \
          && { [ "$PKG" = dnf ] || [ "$PKG" = yum ]; }; then
        MANUAL+=("# qrencode on RHEL and its rebuilds comes from EPEL: https://docs.fedoraproject.org/en-US/epel/")
      fi
    fi
  fi
done

say "Python 3.10 or later, with venv"
find_python
if [ -n "$PYTHON" ]; then ok "$PYTHON ($("$PYTHON" --version 2>&1))"
elif need "Python 3 with venv"; then
  case "$PKG" in
    brew) brew_install python@3.12 && PYTHON="$(brew --prefix)/bin/python3.12" ;;
    apt)
      # Checked again: an older release's python3 is older than 3.10 (Debian 11: 3.9, Ubuntu 20.04: 3.8).
      apt_install python3 python3-venv python3-pip
      if find_python; then ok "$PYTHON ($("$PYTHON" --version 2>&1))"
      else warn "still no Python 3.10 or later with venv: install one yourself, then run this script again"
      fi ;;
    *)
      # Some distributions' python3 is older than 3.10 (RHEL 9 and Amazon
      # Linux 2023: 3.9; RHEL 8 and openSUSE Leap 15: 3.6): then 3.11 beside it.
      case "$PKG" in
        pacman) pkg_install python python-pip ;;
        zypper) pkg_install python3 python3-pip; find_python || pkg_install python311 python311-pip ;;
        *) pkg_install python3 python3-pip; find_python || pkg_install python3.11 python3.11-pip ;;
      esac
      if find_python; then ok "$PYTHON ($("$PYTHON" --version 2>&1))"
      else warn "still no Python 3.10 or later with venv: install one yourself, then run this script again"
      fi ;;
  esac
fi

say "AWS CLI v2"
if have aws && aws --version 2>&1 | grep -q '^aws-cli/2'; then ok "$(aws --version 2>&1 | cut -d' ' -f1)"
elif need "AWS CLI v2"; then
  if [ "$PLATFORM" = macos ]; then
    brew_install awscli
  else
    # AWS's own installer, for this user: no root needed. https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html
    have unzip || pkg_install unzip
    have gpg || pkg_install gnupg
    tmp="$(mktemp -d)"
    # Its signature checked against AWS's key, as the container image does (src/devcontainer-image/Dockerfile).
    awscli_signer="FB5DB77FD5C118B80511ADA8A6310ACC4672475C"  # the AWS CLI's public signing key fingerprint  # pragma: allowlist secret
    url="https://awscli.amazonaws.com/awscli-exe-linux-$(uname -m).zip"
    # The key fetched by curl, not gpg --recv-keys: that needs dirmngr, which minimal systems lack (openSUSE,
    # Amazon Linux 2023's gnupg2-minimal) and which ignores the proxy curl follows. Whatever the keyserver
    # returns, only a signature by that fingerprint is accepted (VALIDSIG names the primary key last); the
    # import's own status is not that check (gnupg2-minimal imports the key and still exits 2 on a warning).
    if curl -fsSL "$url" -o "$tmp/awscliv2.zip" && curl -fsSL "$url.sig" -o "$tmp/awscliv2.sig" \
        && mkdir -m 700 "$tmp/gnupg" \
        && { curl -fsSL "https://keyserver.ubuntu.com/pks/lookup?op=get&options=mr&search=0x$awscli_signer" -o "$tmp/awscli.asc" \
             || curl -fsSL "https://keys.openpgp.org/vks/v1/by-fingerprint/$awscli_signer" -o "$tmp/awscli.asc"; } \
        && { GNUPGHOME="$tmp/gnupg" gpg --batch -q --import "$tmp/awscli.asc" 2>/dev/null; true; } \
        && GNUPGHOME="$tmp/gnupg" gpg --batch --status-fd 1 --verify "$tmp/awscliv2.sig" "$tmp/awscliv2.zip" 2>/dev/null \
           | grep -q "^\[GNUPG:\] VALIDSIG .* $awscli_signer\$" \
        && unzip -q "$tmp/awscliv2.zip" -d "$tmp"; then
      mkdir -p "$BIN_DIR"
      "$tmp/aws/install" -i "$HOME/.local/aws-cli" -b "$BIN_DIR" --update
    else
      warn "could not download the AWS CLI installer, or its signature did not verify: nothing installed"
      MANUAL+=("# the AWS CLI v2: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html")
    fi
    rm -rf "$tmp"
  fi
fi

say "Container engine (the docker command)"
if have docker && docker version --format '{{.Server.Version}}' >/dev/null 2>&1; then
  ok "docker, server $(docker version --format '{{.Server.Version}}' 2>/dev/null)"
elif have docker; then
  warn "docker is installed but its engine does not answer"
  case "$PLATFORM" in
    macos) MANUAL+=("colima start --vm-type vz --mount-type virtiofs") ;;
    # `id -nG` is this shell's groups; `id -nG $USER` the user's: added to docker since this shell started?
    *) if id -nG | grep -qw docker; then MANUAL+=("sudo systemctl start docker   # or: sudo service docker start")
       elif id -nG "$USER" | grep -qw docker; then MANUAL+=("# open a new terminal: you are in the docker group, this shell is not yet (WSL: wsl --shutdown, from PowerShell)")
       else MANUAL+=("sudo usermod -aG docker $USER   # then open a new terminal (WSL: wsl --shutdown first)")
       fi ;;
  esac
  MISSING+=("a running container engine")
elif [ "$PKG" = dnf ] || [ "$PKG" = yum ] || [ "$PKG" = pacman ] || [ "$PKG" = zypper ]; then
  # Printed, not installed: an engine is a repository, a service and a group
  # on these distributions, which this script does not test.
  case "$PKG:$OS_ID" in
    *:fedora) engine=("sudo dnf install moby-engine docker-buildx   # (not tested) or docker-ce: https://docs.docker.com/engine/install/fedora/") ;;
    *:amzn) engine=("sudo dnf install docker   # (not tested)") ;;
    dnf:*|yum:*)
      repo=centos; [ "$OS_ID" = rhel ] && repo=rhel
      if [ "$PKG" = dnf ]; then add_repo="sudo dnf install -y dnf-plugins-core && sudo dnf config-manager --add-repo"
      else add_repo="sudo yum install -y yum-utils && sudo yum-config-manager --add-repo"
      fi
      engine=("$add_repo https://download.docker.com/linux/$repo/docker-ce.repo   # (not tested) https://docs.docker.com/engine/install/$repo/"
              "sudo $PKG install docker-ce docker-ce-cli containerd.io docker-buildx-plugin   # (not tested)") ;;
    pacman:*) engine=("sudo pacman -S --needed docker docker-buildx   # (not tested)") ;;
    zypper:*) engine=("sudo zypper install docker docker-buildx   # (not tested)") ;;
  esac
  if [ "$PLATFORM" = wsl ] && ! grep -qs '^systemd=true' /etc/wsl.conf; then
    engine+=("printf '[boot]\\nsystemd=true\\n' | sudo tee -a /etc/wsl.conf   # WSL without systemd: then, in PowerShell, wsl --shutdown")
  fi
  manual "a container engine (Docker Engine)" "${engine[@]}" \
    "sudo systemctl enable --now docker && sudo usermod -aG docker $USER   # (not tested) then open a new terminal (WSL: wsl --shutdown first)"
elif need "a container engine (macOS: colima and the Docker CLI; Linux and WSL: Docker Engine)"; then
  if [ "$PLATFORM" = macos ]; then
    brew_install colima docker docker-buildx && colima start --vm-type vz --mount-type virtiofs
  else
    packages=(docker.io)
    apt-cache show docker-buildx >/dev/null 2>&1 && packages+=(docker-buildx)
    if apt_install "${packages[@]}"; then
      as_root usermod -aG docker "$USER"
      if [ "$PLATFORM" = wsl ] && ! grep -qs '^systemd=true' /etc/wsl.conf; then
        warn "WSL without systemd: Docker does not start on its own"
        MANUAL+=("printf '[boot]\\nsystemd=true\\n' | sudo tee -a /etc/wsl.conf   # then, in PowerShell: wsl --shutdown")
      fi
      as_root systemctl enable --now docker 2>/dev/null || as_root service docker start
      MANUAL+=("# open a new terminal, so your user is in the docker group (WSL: wsl --shutdown, from PowerShell)")
    fi
  fi
fi

node_runs_cli() {  # Node.js 18 or later: the Dev Containers CLI asks for 20, and runs on 18 (Ubuntu 24.04's, Debian 12's)
  local major
  major="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null)" || return 1
  [ -n "$major" ] && [ "$major" -ge 18 ] 2>/dev/null
}
NODE_TOO_OLD="# Node.js 22 from https://nodejs.org or NodeSource (the distribution's is too old for the Dev Containers CLI), then run this script again"

if [ "$ATTACH" = ssh ]; then
  say "Node.js (the Dev Containers CLI, which starts the container for an editor attached over SSH)"
  if have npx && node_runs_cli; then ok "node $(node --version 2>/dev/null)"
  elif have npx; then
    # Ubuntu 22.04's is 12: the CLI fails on it as the session starts. Not replaced here: newer ones are a third party's repository.
    manual "Node.js 18 or later (yours: $(node --version 2>/dev/null))" "$NODE_TOO_OLD"
  elif need "Node.js"; then
    # The Dev Containers CLI asks for Node.js 20 or later: Amazon Linux 2023's
    # default is 18, RHEL 8 and 9's 10 and 16, with 22 in a module stream.
    case "$PKG:$OS_ID" in
      brew:*) brew_install node ;;
      dnf:amzn) pkg_install nodejs22 nodejs22-npm ;;
      dnf:fedora) pkg_install nodejs npm ;;
      dnf:*)
        if dnf -q module list nodejs 2>/dev/null | grep -q '^nodejs  *22 '; then
          as_root dnf module enable -y -q nodejs:22
        fi
        pkg_install nodejs npm ;;
      *) pkg_install nodejs npm ;;
    esac
    if ! have npx; then warn "Node.js is still missing: the reason is in the messages above"
    elif ! node_runs_cli; then
      warn "the distribution's Node.js is $(node --version 2>/dev/null): the Dev Containers CLI needs 18 or later"
      MANUAL+=("$NODE_TOO_OLD")
    fi
  fi
fi

# Whatever the attach: ./install.sh --update checks each release's SSH signature with it.
say "OpenSSH client (ssh-keygen: the releases' signatures, and Cactus's own key for the session's SSH host)"
if have ssh-keygen; then ok "ssh-keygen"
elif need "the OpenSSH client"; then
  case "$PKG" in
    brew) brew_install openssh ;;
    apt) apt_install openssh-client ;;
    pacman) pkg_install openssh ;;
    *) pkg_install openssh-clients ;;
  esac
fi

# VS Code from the AUR on Arch: Arch's own code package is Code - OSS, whose
# extension gallery (Open VSX) has no Remote - SSH or Dev Containers.
AUR_CODE=("sudo pacman -S --needed base-devel git   # (not tested) VS Code from the AUR, not Arch's code package (Code - OSS, without Microsoft's extensions)"
          "git clone https://aur.archlinux.org/visual-studio-code-bin.git && cd visual-studio-code-bin && makepkg -si   # (not tested)")
say "$EDITOR_NAME"
if host_editor "$EDITOR_CMD" >/dev/null; then
  ok "$(host_editor "$EDITOR_CMD")"
  if [ "$PKG" = pacman ] && [ "$IDE" = vscode ] \
      && [ "$(pacman -Qqo "$(host_editor code)" 2>/dev/null)" = code ]; then
    warn "this is Code - OSS (Arch's code package): $EDITOR_EXT is not in its extension gallery"
    MANUAL+=("sudo pacman -R code   # (not tested) Code - OSS out, VS Code from the AUR in:" "${AUR_CODE[@]}")
  fi
elif [ "$PLATFORM" = linux ] && [ "$IDE" = vscode ] \
    && { [ "$PKG" = dnf ] || [ "$PKG" = yum ] || [ "$PKG" = pacman ] || [ "$PKG" = zypper ]; }; then
  # Microsoft's rpm repository, as https://code.visualstudio.com/docs/setup/linux describes, without its
  # `rpm --import URL` (it fails where rpm cannot write its download, as in CloudShell): the package manager
  # takes the key from the repository's gpgkey, after showing its fingerprint and asking.
  vscode_repo="printf '[code]\\nname=Visual Studio Code\\nbaseurl=https://packages.microsoft.com/yumrepos/vscode\\nenabled=1\\nautorefresh=1\\ntype=rpm-md\\ngpgcheck=1\\ngpgkey=https://packages.microsoft.com/keys/microsoft.asc\\n' | sudo tee"
  case "$PKG" in
    dnf|yum) manual "$EDITOR_NAME" \
      "$vscode_repo /etc/yum.repos.d/vscode.repo >/dev/null   # VS Code from Microsoft's repository" \
      "sudo $PKG install code   # accept Microsoft's key: BC52 8686 B50D 79E3 39D3 721C EB3E 94AD BE12 29CF" ;;
    zypper) manual "$EDITOR_NAME" \
      "$vscode_repo /etc/zypp/repos.d/vscode.repo >/dev/null   # (not tested) VS Code from Microsoft's repository" \
      "sudo zypper refresh && sudo zypper install code   # (not tested) trust Microsoft's key: BC52 8686 B50D 79E3 39D3 721C EB3E 94AD BE12 29CF" ;;
    pacman) manual "$EDITOR_NAME" "${AUR_CODE[@]}" ;;
  esac
elif need "$EDITOR_NAME"; then
  case "$PLATFORM" in
    macos) brew_install --cask "$BREW_CASK" ;;
    wsl)
      # The editor runs on Windows; its command reaches WSL through interop.
      if have winget.exe; then
        winget.exe install --exact --id "$WINGET_ID" --accept-package-agreements --accept-source-agreements
        MANUAL+=("# open a new WSL terminal, so $EDITOR_CMD is on the PATH")
      else
        MANUAL+=("winget install --exact --id $WINGET_ID   # in PowerShell, on Windows")
      fi ;;
    linux)
      # Microsoft's repository, as https://code.visualstudio.com/docs/setup/linux describes.
      vscode_deb="deb [arch=amd64,arm64,armhf signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/code stable main"
      if [ "$IDE" = vscode ] && ! can_root; then
        # Every step printed: stopped at the tools for the first one, each run would print only those again.
        apt_install wget gpg apt-transport-https
        MANUAL+=("wget -qO- https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor > microsoft.gpg && sudo install -D -o root -g root -m 644 microsoft.gpg /usr/share/keyrings/microsoft.gpg && rm -f microsoft.gpg"
                 "echo '$vscode_deb' | sudo tee /etc/apt/sources.list.d/vscode.list >/dev/null"
                 "sudo apt-get update && sudo apt-get install -y code")
      elif [ "$IDE" = vscode ]; then
        apt_install wget gpg apt-transport-https \
          && wget -qO- https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor > "$REPO/.microsoft.gpg" \
          && as_root install -D -o root -g root -m 644 "$REPO/.microsoft.gpg" /usr/share/keyrings/microsoft.gpg \
          && echo "$vscode_deb" | as_root tee /etc/apt/sources.list.d/vscode.list >/dev/null \
          && APT_UPDATED=0 && apt_install code
        rm -f "$REPO/.microsoft.gpg"
      else
        site=$([ "$IDE" = cursor ] && echo https://cursor.com/downloads || echo https://kiro.dev/downloads)
        MANUAL+=("# install $EDITOR_NAME from $site, with its $EDITOR_CMD command on the PATH")
      fi ;;
  esac
fi

editor_cli() {  # the editor's CLI on the host's own extensions
  # On WSL the editor's `code` script hands its arguments to the editor's WSL
  # server when one is installed, whose extensions are not the ones that
  # attach: run the Windows executable's CLI as that script does without one.
  if [ "$PLATFORM" = wsl ]; then
    local root name folder cli
    name="$(sed -n 's/^NAME="\(.*\)"$/\1/p' "$EDITOR_PATH" | head -n1)"
    folder="$(sed -n 's/^VERSIONFOLDER="\(.*\)"$/\1/p' "$EDITOR_PATH" | head -n1)"
    root="$(dirname "$(realpath "$EDITOR_PATH")")"
    while [ "$root" != / ] && [ ! -f "$root/$name.exe" ]; do root="$(dirname "$root")"; done
    cli="$root/${folder:+$folder/}resources/app/out/cli.js"
    if [ -n "$name" ] && [ -f "$root/$name.exe" ] && [ -f "$cli" ]; then
      WSLENV="ELECTRON_RUN_AS_NODE/w:${WSLENV:-}" ELECTRON_RUN_AS_NODE=1 "$root/$name.exe" "$(wslpath -m "$cli")" "$@"
      return
    fi
  fi
  "$EDITOR_PATH" "$@"
}

say "$EDITOR_NAME's extension to attach to the container ($EDITOR_EXT)"
EDITOR_PATH="$(host_editor "$EDITOR_CMD")"
if [ -z "$EDITOR_PATH" ]; then
  warn "$EDITOR_CMD is not on the PATH yet: run this script again once it is"
elif installed="$(editor_cli --list-extensions --show-versions 2>/dev/null | tr -d '\r' \
                  | grep -i "^$EDITOR_EXT@" | head -n1)" \
    && [ -n "$installed" ] \
    && { [ -z "$EDITOR_EXT_MIN" ] \
         || [ "$(printf '%s\n%s\n' "$EDITOR_EXT_MIN" "${installed#*@}" | sort -t. -k1,1n -k2,2n -k3,3n | head -n1)" = "$EDITOR_EXT_MIN" ]; }; then
  ok "$installed"
elif need "$EDITOR_EXT${EDITOR_EXT_MIN:+ $EDITOR_EXT_MIN or later}"; then
  # --force: the CLI keeps an earlier release already installed instead of updating it.
  editor_cli --install-extension "$EDITOR_EXT" ${EDITOR_EXT_MIN:+--force}
fi

# --- Cactus ---------------------------------------------------------------

# A Web UI built before (its page in ui/web/dist) keeps its server's packages: nothing to ask.
[ "$UI" = ask ] && [ -d "$REPO/ui/web/dist" ] && UI=kept
EXTRAS=""
case "$UI" in yes|kept) EXTRAS="[ui]" ;; esac

say "Cactus, in $REPO/venv"
if [ -x "$REPO/venv/bin/cactus" ]; then
  ok "installed (to update: ./install.sh --update)"
  [ "$CHECK_ONLY" = 1 ] || "$REPO/venv/bin/pip" install -q -e "${REPO}${EXTRAS}"
elif [ -z "$PYTHON" ]; then
  warn "skipped: no Python"
elif need "Cactus"; then
  "$PYTHON" -m venv "$REPO/venv" && "$REPO/venv/bin/pip" install -q -e "${REPO}${EXTRAS}"
  [ -x "$REPO/venv/bin/cactus" ] || warn "Cactus is still missing: the reason is in the messages above (pip needs to reach PyPI)"
fi

say "cactus on the PATH"
if [ -x "$REPO/venv/bin/cactus" ] && [ "$CHECK_ONLY" = 0 ]; then
  if mkdir -p "$BIN_DIR" 2>/dev/null && ln -sf "$REPO/venv/bin/cactus" "$BIN_DIR/" 2>/dev/null; then
    ok "linked into $BIN_DIR"
  else
    MANUAL+=("mkdir -p $BIN_DIR && ln -sf $REPO/venv/bin/cactus $BIN_DIR/")
  fi
fi
case ":$PATH:" in
  *":$BIN_DIR:"*) ok "$BIN_DIR is on the PATH" ;;
  *)
    rc="$HOME/.bashrc"
    case "${SHELL:-}" in */zsh) rc="$HOME/.zshrc" ;; esac
    # shellcheck disable=SC2016  # written as is, for the shell to expand at login
    line='export PATH="$HOME/.local/bin:$PATH"'
    if [ "$CHECK_ONLY" = 1 ]; then
      MISSING+=("$BIN_DIR on the PATH")
    elif grep -qsF "$line" "$rc"; then
      ok "$rc adds it: open a new terminal"
    elif { [ -w "$rc" ] || { [ ! -e "$rc" ] && [ -w "$(dirname "$rc")" ]; }; } && printf '\n%s\n' "$line" >> "$rc"; then
      ok "added to $rc: open a new terminal"
    else
      MANUAL+=("echo '$line' >> $rc")
    fi ;;
esac

# --- the Web UI (optional) --------------------------------------------------
# Asked at the end, once the terminal is ready: only --ui installs it without asking.

node_builds_ui() {  # Vite 8 needs Node.js 20.19 or 22.12 and later
  local version major minor
  version="$(node -p 'process.versions.node' 2>/dev/null)" || return 1
  major="${version%%.*}"; minor="${version#*.}"; minor="${minor%%.*}"
  [ "$major" -ge 23 ] || { [ "$major" = 22 ] && [ "$minor" -ge 12 ]; } || { [ "$major" = 20 ] && [ "$minor" -ge 19 ]; }
}

if [ "$UI" = ask ]; then
  if [ "$CHECK_ONLY" = 1 ] || [ "$ASSUME_YES" = 1 ] || [ ! -r /dev/tty ]; then
    UI=no
  else
    echo
    read -r -p "Install the Web UI as well (cactus-ui: a page in your browser, and the server the VS Code extension uses)? [y/N] " answer </dev/tty || answer=""
    case "$answer" in y|Y|yes|YES) UI=yes ;; *) UI=no ;; esac
  fi
fi

say "The Web UI (cactus-ui)"
if [ "$UI" = no ]; then
  ok "not installed: ./install.sh --ui adds it later"
elif [ "$CHECK_ONLY" = 1 ]; then
  if [ -d "$REPO/ui/web/dist" ]; then ok "built"; else MISSING+=("the Web UI (./install.sh --ui)"); fi
elif [ ! -x "$REPO/venv/bin/cactus" ]; then
  warn "skipped: Cactus is not installed"
else
  "$REPO/venv/bin/pip" install -q -e "${REPO}[ui]"
  if [ "$UI" = kept ]; then
    ok "built (./install.sh --update rebuilds it with each release)"
  elif ! have npm; then
    manual "npm (the Web UI's build)" "# install Node.js 22, then: (cd $REPO/ui/web && npm ci && npm run build)"
  elif ! node_builds_ui; then
    # Ubuntu 24.04's Node.js is 18. Not fetched from npm here: the `node` package is a third party's.
    manual "Node.js 20.19 or 22.12 and later (yours: $(node --version 2>/dev/null)), for the Web UI's page" \
      "# Node.js 22 from https://nodejs.org or NodeSource, then: (cd $REPO/ui/web && npm ci --ignore-scripts && npm run build)"
  elif (cd "$REPO/ui/web" && npm ci --ignore-scripts --no-audit --no-fund && npm run build); then
    ok "built"
  else
    MANUAL+=("(cd $REPO/ui/web && npm ci --ignore-scripts && npm run build)")
  fi
  if mkdir -p "$BIN_DIR" 2>/dev/null && ln -sf "$REPO/venv/bin/cactus-ui" "$BIN_DIR/" 2>/dev/null; then
    ok "cactus-ui linked into $BIN_DIR (the VS Code extension, optional: docs/ui.md)"
  else
    MANUAL+=("ln -sf $REPO/venv/bin/cactus-ui $BIN_DIR/")
  fi
fi

# --- what is left ---------------------------------------------------------

echo
if [ "$CHECK_ONLY" = 1 ] && [ ${#MISSING[@]} -gt 0 ]; then
  say "Missing"
  printf '    %s\n' "${MISSING[@]}"
fi
if [ ${#MANUAL[@]} -gt 0 ]; then
  say "Run these yourself"
  printf '    %s\n' "${MANUAL[@]}"
fi
say "Then set \"window.restoreWindows\": \"none\" in $EDITOR_NAME's user settings (docs/platforms.md)"
say "and follow docs/getting-started.md from step 2: aws sso login, cactus setup, cactus start"
[ ${#MISSING[@]} -eq 0 ] || [ "$CHECK_ONLY" = 0 ]
