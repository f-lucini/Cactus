#!/usr/bin/env bash
# macOS test machine, run as root through run.sh: a random password for ec2-user (generated and kept
# on the instance only, in a root-only file), autologin into the desktop (the GUI checks need a
# session), no sleep; then a reboot. `sysadminctl -autologin` writes no /etc/kcpassword on macOS 26,
# so the file is written here (the password XORed with the fixed key loginwindow uses).
set -e
PWF=/var/root/.ec2-user-pw
[ -s $PWF ] || (umask 077; openssl rand -base64 30 | tr -d '/+=\n' | head -c 20 > $PWF)
dscl . -passwd /Users/ec2-user "$(cat $PWF)"
/usr/bin/python3 - <<'PY'
import os
key = [125, 137, 82, 35, 210, 188, 221, 234, 163, 185, 31]
pw = list(open('/var/root/.ec2-user-pw', 'rb').read())
pw += [0] * (12 - len(pw) % 12)
fd = os.open('/etc/kcpassword', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, bytes(b ^ key[i % len(key)] for i, b in enumerate(pw)))
os.close(fd)
PY
chown root:wheel /etc/kcpassword
defaults write /Library/Preferences/com.apple.loginwindow autoLoginUser ec2-user
pmset -a sleep 0 displaysleep 0 disksleep 0
sudo -u ec2-user defaults -currentHost write com.apple.screensaver idleTime 0
# An account's SSM Quick Setup may update the agent as soon as the instance registers: a reboot in
# the middle leaves the Mac with no agent, so unreachable (there is no SSH). Let it finish first.
for i in $(seq 1 60); do pgrep -f '[s]sm.*updater|[u]pdater.*ssm' >/dev/null || break; sleep 10; done
(sleep 5; shutdown -r now) >/dev/null 2>&1 &
echo "rebooting; after it, 'stat -f %Su /dev/console' must print ec2-user"
