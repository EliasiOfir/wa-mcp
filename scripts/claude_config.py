"""Add or remove the wa-mcp entry in Claude desktop's config, keeping a backup.

usage: python scripts/claude_config.py add <path-to-wa-mcp-binary>
       python scripts/claude_config.py remove
"""

import json
import os
import shutil
import sys
import time
from pathlib import Path

CONFIG = Path("~/Library/Application Support/Claude/claude_desktop_config.json").expanduser()
NAME = "wa-mcp"


def updated(data: dict, action: str, binary: str = "") -> bool:
    """Change only our own entry. Return whether anything changed."""
    servers = data.setdefault("mcpServers", {})
    current = servers.get(NAME)
    if current is not None and Path(current.get("command", "")).name != "wa-mcp":
        raise SystemExit(f"'{NAME}' in {CONFIG} belongs to another server; not touching it.")
    if action == "remove":
        return servers.pop(NAME, None) is not None
    wanted = {**(current or {}), "command": binary, "args": ["serve"]}
    servers[NAME] = wanted
    return wanted != current


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action not in ("add", "remove") or (action == "add" and len(sys.argv) != 3):
        raise SystemExit(__doc__)
    text = CONFIG.read_text(encoding="utf-8") if CONFIG.exists() else ""
    data = json.loads(text) if text.strip() else {}
    if not updated(data, action, *sys.argv[2:]):
        print(f"No change needed in {CONFIG}")
        return
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    if text:
        backup = CONFIG.with_name(f"{CONFIG.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(CONFIG, backup)
        print(f"Backup: {backup}")
    tmp = CONFIG.with_name(CONFIG.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if text:
        shutil.copymode(CONFIG, tmp)
    os.replace(tmp, CONFIG)
    print(f"{'Added' if action == 'add' else 'Removed'} '{NAME}' in {CONFIG}")


if __name__ == "__main__":
    main()
