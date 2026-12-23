#!/usr/bin/env bash
# Remove wa-mcp: Claude desktop entry, reminder job, local data. Asks before deleting data.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
APP="$HOME/Library/Application Support/wa-mcp"
LABEL="com.wa-mcp.due"

ask() { read -r -p "$1 [y/N] " a; [[ "$a" =~ ^[Yy]$ ]]; }

python3 "$REPO/scripts/claude_config.py" remove || { echo "Could not change Claude's config, so nothing was removed. Fix that file and run this again."; exit 1; }
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist" "$HOME/Library/Logs/wa-mcp-due.log"

if ask "Delete local data ($APP: scheduled drafts, audit log)?"; then
  rm -rf "$APP"
fi
if ask "Delete config (~/.config/wa-mcp)?"; then
  rm -rf "$HOME/.config/wa-mcp"
fi
rm -rf "$REPO/.venv" "$REPO/.python"
echo "Left in place: the speech model in ~/.cache/huggingface/hub, ~/Documents/wa-out, and backups of Claude's config."
echo "Done. Quit and reopen Claude desktop, and remove the Full Disk Access you added for wa-mcp if nothing else needs it."
