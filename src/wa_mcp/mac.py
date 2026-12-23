"""The only things wa-mcp can do on the Mac: the hard floor under every tool.

Each method runs one fixed program with fixed scripts. User text is passed as
an argument or on stdin, never spliced into a script or a shell command.
There is no keystroke, click or UI scripting here, so nothing can press send:
the WhatsApp link only pre-fills the message box.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from urllib.parse import quote

WHATSAPP_BUNDLE = "net.whatsapp.WhatsApp"
MAX_TEXT = 4000  # keeps the link to a length macOS passes on reliably

ASK_SCRIPT = """on run argv
  beep
  try
    set r to display dialog (item 1 of argv) with title "WhatsApp draft is due" buttons {"Skip", "Snooze", "Open draft"} default button "Snooze" giving up after 600
    if gave up of r then return "Snooze"
    return button returned of r
  on error number -128
    return "Snooze"
  end try
end run"""

ADD_CONTACT_SCRIPT = """on run argv
  tell application "Contacts"
    set p to make new person with properties {first name:item 1 of argv, last name:item 2 of argv}
    make new phone at end of phones of p with properties {label:"mobile", value:item 3 of argv}
    save
  end tell
  return "ok"
end run"""


class MacError(Exception):
    pass


class Mac:
    def __init__(self, run=subprocess.run):
        self._run = run

    def _exec(self, args: list[str], *, stdin: str | None = None, timeout: int = 30) -> str:
        try:
            done = self._run(args, input=stdin, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
        except FileNotFoundError:
            raise MacError(f"{args[0]} not found: wa-mcp needs macOS") from None
        except subprocess.TimeoutExpired:
            raise MacError(f"{Path(args[0]).name} did not answer in {timeout} s") from None
        if done.returncode:
            raise MacError((done.stderr or "").strip() or f"{Path(args[0]).name} failed")
        return (done.stdout or "").strip()

    def prefill(self, phone: str, text: str) -> None:
        """Open the chat with `text` in the message box. Does not send."""
        if not re.fullmatch(r"\+\d{7,15}", phone):
            raise MacError(f"not a phone number: {phone}")
        if len(text) > MAX_TEXT:
            raise MacError(f"text is longer than {MAX_TEXT} characters")
        url = f"whatsapp://send?phone={phone[1:]}&text={quote(text, safe='')}"
        self._exec(["/usr/bin/open", "-b", WHATSAPP_BUNDLE, url])

    def open_whatsapp(self) -> None:
        self._exec(["/usr/bin/open", "-b", WHATSAPP_BUNDLE])

    def copy(self, text: str) -> None:
        self._exec(["/usr/bin/env", "LC_CTYPE=UTF-8", "/usr/bin/pbcopy"], stdin=text)

    def reveal(self, path: Path) -> None:
        self._exec(["/usr/bin/open", "-R", str(path)])

    def ask_due(self, message: str) -> str:
        """Dialog for a due draft: 'Open draft', 'Snooze' or 'Skip'. Enter and no answer both snooze."""
        return self._exec(["/usr/bin/osascript", "-e", ASK_SCRIPT, message], timeout=660)

    def add_contact(self, first: str, last: str, phone: str) -> None:
        try:
            self._exec(["/usr/bin/osascript", "-e", ADD_CONTACT_SCRIPT, first, last, phone], timeout=60)
        except MacError as exc:
            raise MacError(f"the contact was probably not added: {exc}. The first time, macOS asks on the screen of the Mac that runs "
                           "wa-mcp to allow control of Contacts, so someone has to approve it there.") from None
