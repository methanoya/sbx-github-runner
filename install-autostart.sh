#!/usr/bin/env bash
# Adds (or refreshes) the autostart block for this runner folder in /etc/sandbox-persistent.sh,
# the file the sandbox sources in every shell. The folder's absolute path is filled in here,
# on the machine, so it never has to appear in the repo.
#   ./install-autostart.sh            install / update
#   ./install-autostart.sh --remove   take the block out again
set -euo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
TARGET=${SANDBOX_PERSISTENT_FILE:-/etc/sandbox-persistent.sh}
BEGIN="# >>> sbx-github-runner $DIR >>>"
END="# <<< sbx-github-runner $DIR <<<"

# Current content without this folder's block. The file is rewritten in place:
# /etc itself isn't writable, so tools like `sed -i` that need a temp file there fail.
current=$(awk -v b="$BEGIN" -v e="$END" '$0==b{skip=1} !skip{print} $0==e{skip=0}' "$TARGET")

if [ "${1:-}" = --remove ]; then
  printf '%s\n' "$current" >"$TARGET"
  echo "autostart removed for $DIR"; exit 0
fi

# The block runs before every shell command, so it is pure bash (no forks) when the runner is up.
# Bash-only syntax is fenced off, because login `sh` shells source the file too.
# runner-start.sh MUST get an empty BASH_ENV: it's a bash script, so it would source this file
# again, run this block again and call itself without end.
block=$(cat <<EOF
$BEGIN
if [ -n "\${BASH_VERSION:-}" ] && [ ! -e "$DIR/.autostart-disabled" ]; then
  _sgr_p=; unset _sgr_c
  [ -s "$DIR/.loop.pid" ] && read -r _sgr_p <"$DIR/.loop.pid" || true
  [ -n "\$_sgr_p" ] && [ -e "/proc/\$_sgr_p/cmdline" ] && mapfile -d '' _sgr_c 2>/dev/null <"/proc/\$_sgr_p/cmdline" || true
  [[ "\${_sgr_c[*]}" == *runner-loop.sh* ]] || BASH_ENV= "$DIR/runner-start.sh" >/dev/null 2>&1 || true
  unset _sgr_p _sgr_c
  # Runner console: in the terminal of \`sbx run\` (an interactive login shell), run runner-console.py
  # once, at the first prompt; Ctrl-C gives the shell. Hooked on the prompt, not run here, so Ctrl-C
  # can't cut the login scripts short. It sits in element 9 of the PROMPT_COMMAND array (bash 5.1+):
  # ~/.bashrc assigning PROMPT_COMMAND=... later only replaces element 0, so the hook survives.
  # Exported guard: once per terminal, and not in nested shells.
  if [[ \$- == *i* ]] && shopt -q login_shell && [ -z "\${SGR_CONSOLE_SHOWN:-}" ] && [ ! -e "$DIR/.console-quiet" ]; then
    export SGR_CONSOLE_SHOWN=1
    _sgr_console() {
      unset 'PROMPT_COMMAND[9]'; unset -f _sgr_console
      if command -v python3 >/dev/null; then python3 -I "$DIR/runner-console.py"
      else printf '\n== %s/runner.log (Ctrl-C for the shell) ==\n' "$DIR"; tail -n 20 -F "$DIR/runner.log"; fi
    }
    PROMPT_COMMAND[9]=_sgr_console
  fi
fi
$END
EOF
)
{ [ -n "$current" ] && printf '%s\n' "$current"; printf '%s\n' "$block"; } >"$TARGET"
echo "autostart installed in $TARGET for $DIR"
