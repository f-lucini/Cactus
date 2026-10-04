# Run in a session's container as vscode (sh -s <server dir>, e.g. .vscode-server), by the desktop
# checks with the logins installed: each agent, from its editor extension's own CLI, answers one
# tiny prompt on the login the session shared. Prints "<agent> answered: ..." or "<agent> failed: ...".
server=$1
cd /workspaces/* 2>/dev/null || cd || exit 1
ask() {  # ask <agent> <command...>
  name=$1; shift
  out=$(timeout 180 "$@" 2>&1 < /dev/null); rc=$?
  if [ $rc -eq 0 ] && printf '%s' "$out" | grep -qiw ok; then
    echo "$name answered: $(printf '%s' "$out" | tail -1 | cut -c1-80)"
  else
    echo "$name failed (exit $rc): $(printf '%s' "$out" | tail -5 | cut -c1-300)"
  fi
}
claude=$(find ~/$server/extensions -path '*native-binary/claude' -type f 2>/dev/null | head -1)
codex=$(find ~/$server/extensions -path '*/bin/*' -name codex -type f 2>/dev/null | head -1)
[ -n "$claude" ] && ask claude "$claude" -p 'Reply with the single word ok.' --model haiku || echo "claude failed: no CLI in the extension"
[ -n "$codex" ] && ask codex "$codex" exec --skip-git-repo-check -c model_reasoning_effort=low 'Reply with the single word ok.' \
  || echo "codex failed: no CLI in the extension"
