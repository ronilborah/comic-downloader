#!/bin/zsh
# Always use this project's interpreter; activation is unnecessary.
set -u
if [[ ${COMIC_DOWNLOADER_APP:-} == 1 && -t 1 ]]; then
  # Clear the login banner and echoed command in the app's dedicated Terminal window.
  printf '\033[H\033[2J\033[3J'
  printf '\033]0;Comic Downloader\007'
fi
SOURCE_DIR="${0:A:h}"
RUNTIME_DIR="${COMIC_DOWNLOADER_RUNTIME:-$SOURCE_DIR}"
WORK_DIR="${COMIC_DOWNLOADER_WORKDIR:-$SOURCE_DIR}"
mkdir -p "$RUNTIME_DIR" "$WORK_DIR" || exit 1
cd "$RUNTIME_DIR" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
function launch_error() {
  print -r -- "$1"
  read -r '?Press Return to close…'
  exit 1
}
if [[ ! -x .venv/bin/python ]]; then
  PYTHON_BIN="$(command -v python3)"
  [[ -n "$PYTHON_BIN" ]] || launch_error 'Python 3 is required. Install it from python.org, then reopen this app.'
  "$PYTHON_BIN" -m venv .venv || launch_error 'Could not create the Python environment.'
fi
REQUIREMENTS_HASH="$(shasum -a 256 "$SOURCE_DIR/requirements.txt" | cut -d ' ' -f 1)"
INSTALLED_HASH="$(cat .venv/.launcher-requirements 2>/dev/null || true)"
if [[ "$REQUIREMENTS_HASH" != "$INSTALLED_HASH" ]]; then
  print 'Setting up Comic Downloader dependencies (first launch or after an update)…'
  if .venv/bin/python -m pip install --disable-pip-version-check -r "$SOURCE_DIR/requirements.txt"; then
    print -r -- "$REQUIREMENTS_HASH" > .venv/.launcher-requirements
  else
    print 'Dependency setup did not finish. Checking whether the main downloader can run…'
  fi
fi
.venv/bin/python -c 'import requests, bs4, PIL, rarfile, rich' || launch_error 'Dependencies are missing. Reconnect to the internet and reopen the app.'
PYTHON_RUNNER="$RUNTIME_DIR/.venv/bin/python"
cd "$WORK_DIR" || exit 1
"$PYTHON_RUNNER" "$SOURCE_DIR/cli.py" "$@"
EXIT_CODE=$?
if [[ "$EXIT_CODE" != 0 ]]; then
  print "Comic Downloader exited with code $EXIT_CODE. Any partial downloads have been retained."
  read -r '?Press Return to close…'
fi
exit "$EXIT_CODE"
