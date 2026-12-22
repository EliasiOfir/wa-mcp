"""Add or remove the wa-mcp entry in Claude desktop's config, keeping a backup.

usage: python scripts/claude_config.py add <path-to-wa-mcp-binary>
       python scripts/claude_config.py remove
"""

import json
import shutil
import sys
import time
from pathlib import Path

CONFIG = Path("~/Library/Application Support/Claude/claude_desktop_config.json").expanduser()
NAME = "whatsapp"


def main() -> None:
    action = sys.argv[1]
    data = json.loads(CONFIG.read_text()) if CONFIG.exists() and CONFIG.read_text().strip() else {}
    if CONFIG.exists():
        backup = CONFIG.with_suffix(f".json.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(CONFIG, backup)
        print(f"Backup: {backup}")
    servers = data.setdefault("mcpServers", {})
    if action == "add":
        servers[NAME] = {"command": sys.argv[2], "args": ["serve"]}
        print(f"Added '{NAME}' to {CONFIG}")
    elif action == "remove":
        if servers.pop(NAME, None) is None:
            print("No wa-mcp entry found.")
            return
        print(f"Removed '{NAME}' from {CONFIG}")
    else:
        raise SystemExit("action must be add or remove")
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
