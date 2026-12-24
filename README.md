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
| Read-only data | WhatsApp's databases are opened read-only, in a way that also stops SQLite from creating its helper files in WhatsApp's folder. |
| Mac actions | `mac.py` is the only file that starts programs, and it can only open a WhatsApp link, copy text, show a file in Finder, show the reminder dialog and add a contact. It has no keystroke or click scripting, so it can't press send. |
| Scheduling rules | At least 10 minutes and at most 30 days ahead, and nothing on Shabbat or Yom Tov. A reminder that comes due then (for example, if the Mac was asleep) waits until it is over. |
| Per-chat ACL | `read`, `draft` and `schedule` are set per chat. `schedule` can't go in the default rule. An empty permission list hides a chat, and that person's contact entry, completely. |
| Unknown numbers | WhatsApp sometimes identifies a person by a private id without a phone number. If a rule might be about such a person, their chat never gets more than that rule allows. So hiding one person can also hide others whose number is unknown. `wa-mcp doctor` lists them. |
| Strict config | Edits apply to Claude's next request, with no restart. If the file is missing, has a typo or repeats a section, every tool refuses until it is fixed, so a broken rule never exposes a chat. |
| Names | Chat and sender names are set by other people, so they are kept on one line and can't imitate messages. Someone who is not in your contacts is shown as `~Name`. |
| Files | Attachments can come only from `media.upload_dirs`. Media is read only from WhatsApp's own `Message` folder. |
| Audit | `audit.jsonl` records every tool call, including refused ones: tool, chat ids, time and outcome, never message text. |

What Claude reads is sent to Claude as part of your conversation. Hide chats that should stay private. Scheduled draft text is stored in `~/Library/Application Support/wa-mcp/scheduled.json` (mode 0600) until it is skipped or cancelled, or for 24 hours after it is opened.

Hiding a person hides your one-to-one chat with them. What they write in groups that Claude can read stays visible.

## Tools (12)

| Tool | Actions |
|---|---|
| `wa_status` | Checks access, how far back the history on this Mac goes, and setup problems |
| `wa_chats` | List and filter by query, kind, unread, archived, WhatsApp list or muted |
| `wa_lists` | Your WhatsApp lists and how many chats each has |
| `wa_unread` | Unread chats with counts and the last message |
| `wa_messages` | History with date range and paging, or the context around one message with that message in full |
| `wa_search` | Search one chat or all chats, by date and direction, showing the part that matches |
| `wa_chat_info` | Phone, group members and admins, your permissions |
| `wa_draft` | Put text in a chat's message box, and give a link that opens the same draft on your phone or another computer. For groups, copy the text for you to paste. |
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
1. It creates `.venv` with Python 3.13, using `uv` when it is installed. Without `uv` it uses the Python 3.11 to 3.13 it finds.
2. It copies `config.example.yaml` to `~/.config/wa-mcp/config.yaml`, unless that file already exists, and creates `~/Documents/wa-out` for attachments.
3. It adds a launchd job that checks once a minute for scheduled drafts. macOS may announce it as a new background item.
4. It adds the `wa-mcp` server to Claude desktop's config, keeping a timestamped backup and leaving your other servers alone.
5. It downloads the speech model for voice notes from Hugging Face. This is a large download. Set `NO_TRANSCRIBE=1` to leave out transcription.

Then:
1. Hide the chats that should stay private in `~/.config/wa-mcp/config.yaml`.
2. Open System Settings → Privacy & Security → Full Disk Access, press +, then Cmd-Shift-G, and add the Python program that the installer names. Claude desktop starts local servers with their own permissions, so turning on Claude itself doesn't help. If macOS offers **Choose Folders**, take it and choose only `~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared`; that is enough. Full access would cover all your files, so with `uv` the installer gives wa-mcp a Python that nothing else uses.
3. Open Claude desktop and ask it to run `wa_status`.

The first added contact makes macOS ask, on that Mac's screen, for permission to control Contacts. The contact reaches your phone only if both use the same contacts account, such as iCloud.

### On a Mac you don't sit at

wa-mcp has to run on a Mac that has the WhatsApp app and Claude desktop, for example a Mac mini that is always on. Install it there with:

```bash
LINKS_ONLY=1 ./scripts/install.sh
```

This sets `drafts.open_on_this_mac: false`, which changes three things:
- **Drafts come as links.** WhatsApp doesn't sync drafts between devices, so nothing opens on that Mac. Tap the link on your phone or another computer, and WhatsApp opens there with the text filled in. The link is WhatsApp's own `wa.me` format. If it opens in a browser first, the text passes through WhatsApp's website. Links work for people, with up to 1,000 characters. For groups, copy the text.
- **Scheduled drafts become calendar events.** `wa_scheduled` checks the chat and the time, and then asks Claude to add an event with the link to your calendar. That needs a calendar connected to Claude, and the message text is stored in the event.
- **You attach files yourself**, on the device you send from.

Keep WhatsApp and Claude desktop open on that Mac, and add both to its Login Items. If WhatsApp closes or gets unlinked, wa-mcp sees no new messages. `wa_status` warns after a day without any.

| Command | Does |
|---|---|
| `.venv/bin/wa-mcp check` | Validate the config and print permissions and scheduling rules |
| `.venv/bin/wa-mcp doctor` | The same, plus access to WhatsApp's data, rules that match no chat, and people with no known number. Your terminal needs Full Disk Access too. |
| `.venv/bin/wa-mcp model` | Download the speech model, for example after changing `media.whisper_model` |
| `./scripts/uninstall.sh` | Remove the Claude entry and the reminder job, then ask before deleting data and config |

## Tests

```bash
.venv/bin/pip install -e '.[dev]' && .venv/bin/pytest
```

The tests use a made-up database with the same layout and never open WhatsApp. On macOS they also compile the two AppleScripts. GitHub Actions runs them on macOS and Ubuntu, and runs the installer and uninstaller on macOS.

## Limits

- **WhatsApp's database layout is undocumented** and can change with any update. `wa_status` reports missing columns.
- **Only messages synced to this Mac are visible.** Older ones may exist only on your phone, and new ones arrive only while the WhatsApp app runs.
- **Many files are not on the Mac.** WhatsApp for Mac clears its media cache, so an older photo or voice note may have to be opened in WhatsApp once before Claude can view or transcribe it.
- **Opening a draft opens the chat**, which marks it as read, may show blue ticks, and may replace text you had already typed there. Reading with the other tools does not.
- **Chats locked in WhatsApp** are not treated specially. Hide them in the config.
- **Phone rules need the number as WhatsApp stores it.** A few countries, such as Mexico and Brazil, have two forms of the same number. Run `.venv/bin/wa-mcp doctor` after adding a rule to check that it matches a chat.
- **Files can't be attached to a draft automatically.** The file is shown in Finder for you to drag in.
- **Scheduled drafts don't send.** With reminders on the Mac, it must be awake and you must be there. Drafts due together are offered one at a time, a few minutes apart. For real scheduled sending, use WhatsApp's own scheduler on your phone.
- **You can draft only in chats that already exist** in WhatsApp on that Mac, not to a new contact.
- Marking as read, pinning, muting, changing WhatsApp lists, creating, managing or leaving groups, reactions, edits and poll results are not available.
