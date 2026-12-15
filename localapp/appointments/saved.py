"""The appointments created in Boostlingo from this computer, kept in saved.jsonl in the data folder."""

import threading

from core.store import append_line, read_lines, update_lines
from settings import SAVED_FILE


def record_saved(entry: dict) -> None:
    """Remember an appointment created from here (time, Boostlingo id and number, account, start, subject)."""
    append_line(SAVED_FILE, entry)


_saved_lock = threading.Lock()


def update_saved(saved_id: int, **fields) -> bool:
    """Change the record of one appointment created from here (e.g. after it was broadcast from the Saved page)."""
    with _saved_lock:
        return update_lines(SAVED_FILE, lambda e: str(e.get("id")) == str(saved_id), fields)


def saved_entries() -> list[dict]:
    """Everything recorded by record_saved, newest first."""
    return read_lines(SAVED_FILE)[::-1]
