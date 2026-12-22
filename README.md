# wa-mcp

A local MCP server that lets Claude work with your WhatsApp on a Mac: read and search chats, view media, transcribe voice notes, and prepare drafts. It never sends anything. You press send.

It reads the data that the official WhatsApp Mac app already keeps on your Mac. It has no WhatsApp login, doesn't link a device, and never contacts WhatsApp's servers itself. It runs over stdio and opens no network port.

## Why not a linked-device library or the Cloud API

- **Linked-device libraries (whatsmeow, Baileys)** can send, mark as read and manage groups, but they are unofficial clients. WhatsApp says unofficial apps can get an account banned, and its terms forbid auto-messaging.
- **The official Cloud API** is for business numbers and can't read your personal chats.

## Safety model

| Layer | What it does |
|---|---|
| Tool surface | There is no send, forward, edit, delete, react, leave or block tool. |
| Read-only data | WhatsApp's databases are opened with `mode=ro` and `query_only`. |
| Mac actions | `mac.py` is the only file that starts programs, and it can only open a WhatsApp link, copy text, show a file in Finder, show the reminder dialog and add a contact. It has no keystroke or click scripting, so it can't press send. |
| Scheduling rules | At least 10 minutes and at most 30 days ahead, and nothing on Shabbat or Yom Tov. A reminder that comes due then (for example, if the Mac was asleep) waits until it is over. |
| Per-chat ACL | `read`, `draft` and `schedule` are set per chat. `schedule` can't go in the default rule. An empty permission list hides a chat completely. |
| Unknown numbers | WhatsApp sometimes identifies a person by a private id without a phone number. Such a chat never gets more than your phone rules allow, so hiding one number can also hide chats whose number is unknown. |
| Files | Attachments can come only from `media.upload_dirs`. Media is read only from WhatsApp's own `Message` folder. |
| Audit | `audit.jsonl` records the tool, chat id, time and outcome, never message text. |

What Claude reads is sent to Claude as part of your conversation. Hide chats that should stay private. Scheduled draft text is stored in `~/Library/Application Support/wa-mcp/scheduled.json` (mode 0600) until it is opened, skipped or cancelled.

## Tools (11)

| Tool | Actions |
|---|---|
| `wa_status` | Checks access and shows how far back the history on this Mac goes |
| `wa_chats` | List and filter by query, kind, unread or archived |
| `wa_unread` | Unread chats with counts and the last message |
| `wa_messages` | History with date range and paging |
| `wa_search` | Search one chat or all chats, by date and direction |
| `wa_chat_info` | Phone, group members and admins, your permissions |
| `wa_draft` | Put text in a chat's message box. For groups, copy the text for you to paste. |
| `wa_scheduled` | list / schedule / cancel a draft that is offered to you at a set time |
| `wa_media` | list / path / view (images come back downscaled to Claude) |
| `wa_transcribe` | Voice notes and videos to text, on your Mac |
| `wa_contacts` | search / add (to Mac Contacts) |

## Install (macOS)

You need the WhatsApp Mac app, linked to your phone.

```bash
git clone git@github.com:EliasiOfir/wa-mcp.git && cd wa-mcp
./scripts/install.sh
```

The installer is safe to run again, for example after `git pull`:
1. It creates `.venv` with Python 3.11 or later, using `uv` when it is installed.
2. It copies `config.example.yaml` to `~/.config/wa-mcp/config.yaml`, unless that file already exists, and creates `~/Documents/wa-out` for attachments.
3. It adds a launchd job that checks once a minute for scheduled drafts.
4. It adds the `whatsapp` server to Claude desktop's config, keeping a timestamped backup and leaving your other servers alone.

Then:
1. Open System Settings → Privacy & Security → Full Disk Access and turn on Claude. This gives Claude desktop, and the local servers it starts, access to all your files, not only WhatsApp's.
2. Quit and reopen Claude desktop.
3. Ask Claude to run `wa_status`. If access is still blocked, it names the program to add in step 1.

The first added contact makes macOS ask for permission to control Contacts. The first transcription downloads the speech model from Hugging Face.

| Command | Does |
|---|---|
| `.venv/bin/wa-mcp check` | Print permissions and scheduling rules |
| `.venv/bin/wa-mcp doctor` | Check access and WhatsApp's database layout. Your terminal needs Full Disk Access too. |
| `./scripts/uninstall.sh` | Remove the Claude entry and the reminder job, then ask before deleting data and config |

## Tests

```bash
.venv/bin/pip install -e '.[dev]' && .venv/bin/pytest
```

The tests use a made-up database with the same layout and never start a real program, except on macOS, where they also compile the two AppleScripts.

## Limits

- **WhatsApp's database layout is undocumented** and can change with any update. `wa_status` reports missing columns.
- **Only messages synced to this Mac are visible.** Older ones may exist only on your phone, and new ones arrive only while the WhatsApp app runs.
- **Opening a draft opens the chat**, which marks it as read and may show blue ticks. Reading with the other tools does not.
- **Files can't be attached to a draft automatically.** The file is shown in Finder for you to drag in.
- **Scheduled drafts don't send.** The Mac must be awake and you must be there. For real scheduled sending, use WhatsApp's own scheduler on your phone.
- Marking as read, WhatsApp lists, creating groups, reactions, edits and poll results are not available.
