#!/usr/bin/env bash
# Install wa-mcp on macOS: venv, config, reminder job, Claude desktop entry.
# Safe to re-run: it keeps an existing config.
#   LINKS_ONLY=1     for a Mac nobody sits at: drafts come as links and nothing opens there
#   NO_TRANSCRIBE=1  skips speech to text and its model
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"  # where uv installs itself, which is not always on the PATH

REPO="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$REPO/.venv"
CFG_DIR="$HOME/.config/wa-mcp"
CFG="$CFG_DIR/config.yaml"
UPLOAD_DIR="$HOME/Documents/wa-out"
LABEL="com.wa-mcp.due"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/wa-mcp-due.log"
JOB="gui/$(id -u)/$LABEL"

say() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

[[ "$(uname)" == "Darwin" ]] || { echo "wa-mcp needs macOS and the WhatsApp Mac app."; exit 1; }
[[ -d /Applications/WhatsApp.app ]] || echo "Warning: /Applications/WhatsApp.app not found. Install it and link it to your phone."

if pgrep -xq Claude && [[ -t 0 ]]; then
  read -r -p "Claude desktop is open and could overwrite the change to its config. Quit it (Cmd-Q), then press Enter. " _
fi

SPEC="$REPO[transcribe]"
[[ "${NO_TRANSCRIBE:-0}" == "1" ]] && SPEC="$REPO"

say "Python"
if command -v uv >/dev/null 2>&1; then
  # Not the newest Python: speech to text needs onnxruntime, which has no build for it at first (3.15 as of 12/2026)
  # wa-mcp gets a Python of its own, because it needs Full Disk Access and uv's usual one is shared with other tools.
  export UV_PYTHON_INSTALL_DIR="$REPO/.python" UV_MANAGED_PYTHON=1
  uv venv --quiet --seed --allow-existing --python 3.13 "$VENV"
  uv pip install --quiet --python "$VENV/bin/python" -e "$SPEC"
else
  PY="$(command -v python3.13 || command -v python3.12 || command -v python3.11 || true)"
  [[ -n "$PY" ]] || { echo "Need Python 3.11+ (brew install python@3.13) or uv (brew install uv)."; exit 1; }
  "$PY" -m venv "$VENV"
  "$VENV/bin/pip" install --quiet --upgrade pip
  "$VENV/bin/pip" install --quiet -e "$SPEC"
fi
BIN="$VENV/bin/wa-mcp"
echo "Installed: $BIN"

say "Config"
mkdir -p "$CFG_DIR" "$UPLOAD_DIR"
chmod 700 "$CFG_DIR"
if [[ -f "$CFG" ]]; then
  echo "Keeping existing $CFG"
else
  if [[ "${LINKS_ONLY:-0}" == "1" ]]; then
    sed 's/open_on_this_mac: true/open_on_this_mac: false/' "$REPO/config.example.yaml" > "$CFG"
  else
    cp "$REPO/config.example.yaml" "$CFG"
  fi
  chmod 600 "$CFG"
  echo "Created $CFG (edit the acl section to hide chats or grant 'schedule')"
fi
"$BIN" check

say "Reminder job for scheduled drafts"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
"$VENV/bin/python" - "$PLIST" "$LABEL" "$BIN" "$LOG" <<'PY'
import plistlib, sys
path, label, binary, log = sys.argv[1:]
with open(path, "wb") as fh:
    plistlib.dump({"Label": label, "ProgramArguments": [binary, "due"], "StartInterval": 60, "RunAtLoad": True,
                   "StandardErrorPath": log, "ProcessType": "Interactive"}, fh)
PY
: > "$LOG"
launchctl bootout "$JOB" 2>/dev/null || true
# bootout returns before the old job is gone, and loading it again too early fails
for _ in $(seq 20); do launchctl print "$JOB" >/dev/null 2>&1 || break; sleep 0.5; done
for try in 1 2 3 4 5; do
  launchctl bootstrap "gui/$(id -u)" "$PLIST" && break
  [[ $try == 5 ]] && { echo "Could not load the reminder job. Scheduled drafts won't be offered until this works."; exit 1; }
  sleep 2
done
echo "Runs once a minute. It never sends; it asks before opening a draft."

say "Claude desktop"
"$VENV/bin/python" "$REPO/scripts/claude_config.py" add "$BIN"

if [[ "${NO_TRANSCRIBE:-0}" != "1" ]]; then
  say "Speech model for voice notes (a large download, once)"
  echo "This can take many minutes and shows no progress. Everything else is set up, so you can also stop it"
  echo "with Ctrl-C and run it later: $BIN model"
  "$BIN" model || echo "Skipped. Voice notes won't work until you run: $BIN model"
fi

say "Done"
cat <<MSG
1. To hide chats from Claude, edit the acl section in $CFG. Changes apply at once.
2. System Settings > Privacy & Security > Full Disk Access: press +, then Cmd-Shift-G, and add this program:
   $("$VENV/bin/python" -c 'import os, sys; print(os.path.realpath(sys.executable))')
   If macOS offers "Choose Folders", take it and choose only this folder:
   $HOME/Library/Group Containers/group.net.whatsapp.WhatsApp.shared
   Claude itself doesn't need to be on that list for wa-mcp.
3. Open Claude desktop and ask it to run wa_status.
Update later with: git -C "$REPO" pull && "$REPO/scripts/install.sh"
MSG
