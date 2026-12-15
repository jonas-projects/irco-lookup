"""The lookup log: one line for each thing looked up or done, in lookups.log in the data folder."""

from datetime import datetime, timezone

import settings


def log_lookup(what: str, outcome: str) -> None:
    """Add a line: the time, what it was about (an appointment number, "save:<id>", "broadcast:<id>" ...) and
    what came of it."""
    settings.LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with settings.LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(f"{stamp}\t{what}\t{outcome}\n")
