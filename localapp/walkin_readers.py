"""Ways to fill a walk-in sheet's boxes from its picture, other than typing them.

This copy has none unless a module adds one: a reader registers itself here when it is loaded (register), and the
Walk-in forms page offers a button for each one registered. A reader takes the sheet's file and answers with a value
for each box it could read, and whether it was sure:

    {"values": {"language": {"value": "Spanish", "unsure": False, "seen": "Spanish"}, ...}, "note": "..."}

Nothing a reader returns is written anywhere by itself: its values go into the page's boxes, to be checked against
the sheet and then created like typed ones. "signed" is never taken from a reader.
"""

READERS: dict[str, dict] = {}
NEVER = {"signed", "same_day", "coverage_override", "interpreter_id"}   # boxes only the scheduler sets


def register(name: str, label: str, endpoint: str, about: str = "") -> None:
    """name: a short key; label: the button's words; endpoint: the Flask endpoint that takes {"sheet": id} as a POST
    and answers as above; about: one sentence on where the sheet goes when it is read."""
    READERS[name] = {"name": name, "label": label, "endpoint": endpoint, "about": about}


def available() -> list[dict]:
    return list(READERS.values())


def clean(values) -> dict:
    """A reader's answer with only boxes a reader may fill, each as {"value", "unsure", "seen"}."""
    out = {}
    for box, got in (values or {}).items():
        if box in NEVER or not isinstance(got, dict) or got.get("value") in (None, ""):
            continue
        out[str(box)] = {"value": str(got["value"]), "unsure": bool(got.get("unsure")), "seen": str(got.get("seen") or "")}
    return out
