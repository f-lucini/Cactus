#!/usr/bin/env bash
# Install Cactus and what it needs, on WSL, Linux (Debian, Ubuntu) and macOS.
#
#   ./install.sh                 # VS Code, asking before each install
#   ./install.sh --ide kiro      # Cursor or Kiro instead (cursor, kiro)
#   ./install.sh --attach dev-container   # VS Code's or Cursor's Dev Containers
#                                # extension instead of SSH (it forwards your SSH
#                                # agent and credentials into the container)
#   ./install.sh --check         # only say what is missing
#   ./install.sh --yes           # install without asking
#
# Each prerequisite is checked first and installed only when missing: the
# system's packages (apt, Homebrew on macOS), the AWS CLI's official
# installer on Linux, winget for an editor on Windows (WSL). A step that
# needs a permission the script does not have (no sudo) is skipped and its
# command printed at the end, to run yourself. Cactus itself goes into a
# virtual environment in this directory, its commands linked into
# ~/.local/bin.

set -u

IDE=vscode
ATTACH=ssh
ASSUME_YES=0
CHECK_ONLY=0
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
MANUAL=()   # commands the user has to run
MISSING=()  # what --check found missing

usage() {
  sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --ide) IDE="${2:-}"; shift 2 ;;
    --ide=*) IDE="${1#--ide=}"; shift ;;
    --attach) ATTACH="${2:-}"; shift 2 ;;
    --attach=*) ATTACH="${1#--attach=}"; shift ;;
    -y|--yes) ASSUME_YES=1; shift ;;
    --check) CHECK_ONLY=1; shift ;;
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

if [ "$PLATFORM" != macos ] && ! have apt-get; then
  echo "This script installs packages with apt (Debian, Ubuntu). On another distribution, install the" >&2
  echo "prerequisites in docs/getting-started.md yourself, then run it again to check them." >&2
  CHECK_ONLY=1
fi

# --- helpers --------------------------------------------------------------

confirm() {  # confirm "question": yes with --yes, no with --check
  [ "$CHECK_ONLY" = 1 ] && return 1
  [ "$ASSUME_YES" = 1 ] && return 0
  local answer
  read -r -p "    $1 [Y/n] " answer </dev/tty || return 1
  case "$answer" in ""|y|Y|yes|YES) return 0 ;; *) return 1 ;; esac
}

as_root() {  # run a command as root, or keep it for the user when that is not possible
  if [ "$(id -u)" = 0 ]; then
    "$@"
  elif have sudo && { sudo -n true 2>/dev/null || [ -t 0 ]; }; then
    sudo "$@"
  else
    warn "needs root: $*"
    MANUAL+=("sudo $*")
    return 1
  fi
}

APT_UPDATED=0
apt_install() {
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

need() {  # need "what": record it as missing; true when it may be installed now
  MISSING+=("$1")
  warn "missing: $1"
  confirm "Install $1?"
}

# --- prerequisites --------------------------------------------------------

say "Base tools"
# qrencode: the QR codes the authenticator app and the Telegram companion scan (Settings › Mobile).
for tool in git curl qrencode; do
  if have "$tool"; then ok "$tool"
  elif need "$tool"; then
    if [ "$PLATFORM" = macos ]; then brew_install "$tool"; else apt_install "$tool"; fi
  fi
done

say "Python 3.10 or later, with venv"
PYTHON=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
  if have "$candidate"; then
    if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null \
        && "$candidate" -m venv --help >/dev/null 2>&1 \
        && "$candidate" -c 'import ensurepip' >/dev/null 2>&1; then
      PYTHON="$candidate"; break
    fi
  fi
done
if [ -n "$PYTHON" ]; then ok "$PYTHON ($("$PYTHON" --version 2>&1))"
elif need "Python 3 with venv"; then
  if [ "$PLATFORM" = macos ]; then brew_install python@3.12 && PYTHON="$(brew --prefix)/bin/python3.12"
  else apt_install python3 python3-venv python3-pip && PYTHON=python3
  fi
fi

say "AWS CLI v2"
if have aws && aws --version 2>&1 | grep -q '^aws-cli/2'; then ok "$(aws --version 2>&1 | cut -d' ' -f1)"
elif need "AWS CLI v2"; then
  if [ "$PLATFORM" = macos ]; then
    brew_install awscli
  else
    # AWS's own installer, for this user: no root needed. https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html
    have unzip || apt_install unzip
    tmp="$(mktemp -d)"
    if curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-$(uname -m).zip" -o "$tmp/awscliv2.zip" \
        && unzip -q "$tmp/awscliv2.zip" -d "$tmp"; then
      mkdir -p "$BIN_DIR"
      "$tmp/aws/install" -i "$HOME/.local/aws-cli" -b "$BIN_DIR" --update
    else
      warn "could not download the AWS CLI installer"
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

if [ "$ATTACH" = ssh ]; then
  say "Node.js (the Dev Containers CLI, which starts the container for an editor attached over SSH)"
  if have npx; then ok "node $(node --version 2>/dev/null)"
  elif need "Node.js"; then
    if [ "$PLATFORM" = macos ]; then brew_install node; else apt_install nodejs npm; fi
  fi
  say "OpenSSH client (ssh-keygen: Cactus's own key for the session's SSH host)"
  if have ssh-keygen; then ok "ssh-keygen"
  elif need "the OpenSSH client"; then
    if [ "$PLATFORM" = macos ]; then brew_install openssh; else apt_install openssh-client; fi
  fi
fi

say "$EDITOR_NAME"
if host_editor "$EDITOR_CMD" >/dev/null; then ok "$(host_editor "$EDITOR_CMD")"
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
      if [ "$IDE" = vscode ]; then
        # Microsoft's repository, as https://code.visualstudio.com/docs/setup/linux describes.
        apt_install wget gpg apt-transport-https \
          && wget -qO- https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor > "$REPO/.microsoft.gpg" \
          && as_root install -D -o root -g root -m 644 "$REPO/.microsoft.gpg" /usr/share/keyrings/microsoft.gpg \
          && echo "deb [arch=amd64,arm64,armhf signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/code stable main" \
             | as_root tee /etc/apt/sources.list.d/vscode.list >/dev/null \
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

say "Cactus, in $REPO/venv"
if [ -x "$REPO/venv/bin/cactus" ]; then
  ok "installed (to update: git pull, then run this script again)"
  [ "$CHECK_ONLY" = 1 ] || "$REPO/venv/bin/pip" install -q -e "${REPO}[ui]"
elif [ -z "$PYTHON" ]; then
  warn "skipped: no Python"
elif need "Cactus"; then
  "$PYTHON" -m venv "$REPO/venv" && "$REPO/venv/bin/pip" install -q -e "${REPO}[ui]"
fi

say "cactus on the PATH"
if [ -x "$REPO/venv/bin/cactus" ] && [ "$CHECK_ONLY" = 0 ]; then
  if mkdir -p "$BIN_DIR" 2>/dev/null && ln -sf "$REPO/venv/bin/cactus" "$REPO/venv/bin/cactus-ui" "$BIN_DIR/" 2>/dev/null; then
    ok "linked into $BIN_DIR"
  else
    MANUAL+=("mkdir -p $BIN_DIR && ln -sf $REPO/venv/bin/cactus $REPO/venv/bin/cactus-ui $BIN_DIR/")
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
if [ "$PLATFORM" = wsl ] && [ "$ATTACH" = ssh ] && [ "$IDE" = vscode ]; then
  # Remote - SSH on Windows asks each new host's platform; one wildcard entry answers for every session.
  say "and \"remote.SSH.remotePlatform\": {\"cactus-*\": \"linux\"}, or VS Code asks once per workspace"
fi
say "and follow docs/getting-started.md from step 2: aws sso login, cactus setup, cactus start"
[ ${#MISSING[@]} -eq 0 ] || [ "$CHECK_ONLY" = 0 ]
