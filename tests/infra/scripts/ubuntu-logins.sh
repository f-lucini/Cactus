#!/usr/bin/env bash
# A linux-job.sh job (WANT_LOGINS=1: $LOGINS_URL), after ubuntu-setup.sh: the logins logins.sh
# packed, into `ubuntu`'s home where cactus looks for them (login.py), readable by `ubuntu` only.
set -e
curl -fsSL "$LOGINS_URL" | sudo -u ubuntu -H bash -c 'umask 077; tar -xz --no-same-owner -C ~ && find ~/.claude ~/.codex ~/.aws ~/.config/cursor -maxdepth 4 -type f 2>/dev/null | sed "s|^$HOME/|installed ~/|"'
# They are installed for the sessions to start with: auth.host_login is `separate` by default.
sudo -u ubuntu -H bash -c 'mkdir -p ~/.cactus; f=~/.cactus/cactus.yaml; grep -qs "^auth:" "$f" || printf "\nauth:\n  host_login: share\n" >> "$f"; echo "$f: auth.host_login: share"'
