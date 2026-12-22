#!/usr/bin/env bash
# Install wa-mcp on macOS: venv, config, reminder job, Claude desktop entry.
# Safe to re-run: it keeps an existing config. NO_TRANSCRIBE=1 skips the speech-to-text package.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$REPO/.venv"
CFG_DIR="$HOME/.config/wa-mcp"
CFG="$CFG_DIR/config.yaml"
UPLOAD_DIR="$HOME/Documents/wa-out"
LABEL="com.wa-mcp.due"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

say() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

[[ "$(uname)" == "Darwin" ]] || { echo "wa-mcp needs macOS and the WhatsApp Mac app."; exit 1; }
[[ -d /Applications/WhatsApp.app ]] || echo "Warning: /Applications/WhatsApp.app not found. Install it and link it to your phone."

SPEC="$REPO[transcribe]"
[[ "${NO_TRANSCRIBE:-0}" == "1" ]] && SPEC="$REPO"

say "Python"
if command -v uv >/dev/null 2>&1; then
  uv venv --quiet --allow-existing --python ">=3.11" "$VENV"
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
  cp "$REPO/config.example.yaml" "$CFG"
  chmod 600 "$CFG"
  echo "Created $CFG (edit the acl section to hide chats or grant 'schedule')"
fi
"$BIN" check

say "Reminder job for scheduled drafts"
mkdir -p "$HOME/Library/LaunchAgents"
"$VENV/bin/python" - "$PLIST" "$LABEL" "$BIN" <<'PY'
import plistlib, sys
path, label, binary = sys.argv[1:]
with open(path, "wb") as fh:
    plistlib.dump({"Label": label, "ProgramArguments": [binary, "due"], "StartInterval": 60, "RunAtLoad": True}, fh)
PY
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Runs once a minute. It never sends; it asks before opening a draft."

say "Claude desktop"
"$VENV/bin/python" "$REPO/scripts/claude_config.py" add "$BIN"

say "Done"
cat <<MSG
1. System Settings > Privacy & Security > Full Disk Access: turn on Claude.
2. Quit and reopen Claude desktop.
3. Ask Claude to run wa_status. If access is still blocked, it names the program to add in step 1.
Update later with: git pull && $0
MSG
