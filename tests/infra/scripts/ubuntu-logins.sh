#!/usr/bin/env bash
# A linux-job.sh job (WANT_LOGINS=1: $LOGINS_URL), after ubuntu-setup.sh: the logins logins.sh
# packed, into `ubuntu`'s home where cactus looks for them (login.py), readable by `ubuntu` only.
set -e
curl -fsSL "$LOGINS_URL" | sudo -u ubuntu -H bash -c 'umask 077; tar -xz --no-same-owner -C ~ && find ~/.claude ~/.codex ~/.aws ~/.config/cursor -maxdepth 4 -type f 2>/dev/null | sed "s|^$HOME/|installed ~/|"'
