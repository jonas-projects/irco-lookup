"""Matching the interpreters a request names to Boostlingo's own: a name written with a slip ("Shaima", "Sofia
Exampel") still finds the interpreter, a first name alone finds everyone by that name, and one that could be several
people says so rather than guessing.

A name is compared word by word: each word written is matched to a different word of the interpreter's (the same
word, the start of one, or a near spelling), and the score is the average. Extra words on their side (a middle name)
cost nothing. Interpreters listed for the appointment's language rank first among equals, and settle a tie.
"""

import re
from difflib import SequenceMatcher

from core.text import name_tokens, text

PICK_SCORE = 0.75   # at least this good, and clearly ahead of the next: picked without asking
PICK_LEAD = 0.08    # "clearly ahead"
SHOW_SCORE = 0.6    # at least this good to be offered at all
SHOWN = 5           # offered per name
SPEAKS_BONUS = 0.03


def split_names(requested) -> list[str]:
    """The names in a "Requested interpreter" entry: "Shayma or Amira", "Maria Lopez, Jose Lopez"."""
    parts = re.split(r"\s*(?:,|;|/|\bor\b|\band\b|&)\s*", text(requested), flags=re.IGNORECASE)
    return [p.strip(" .") for p in parts if p.strip(" .")]


def _word(asked: str, theirs: str) -> float:
    if asked == theirs:
        return 1.0
    if theirs.startswith(asked) and (len(asked) >= 3 or len(asked) == 1):   # "Moha" for Mohammed, "J" for Jose
        return 0.9 if len(asked) >= 3 else 0.85
    return SequenceMatcher(None, asked, theirs).ratio()


def score(asked_name, their_name) -> float:
    """How well a name as written fits an interpreter's name, 0 to 1."""
    want, have = name_tokens(asked_name), name_tokens(their_name)
    if not want or not have:
        return 0.0
    # each word written goes to a different word of theirs, best pairs first ("Sam Sample" is not "Shayma Sample")
    pairs = sorted(((_word(w, h), i, j) for i, w in enumerate(want) for j, h in enumerate(have)), reverse=True)
    used_w, used_h, total = set(), set(), 0.0
    for value, i, j in pairs:
        if i not in used_w and j not in used_h:
            used_w.add(i)
            used_h.add(j)
            total += value
    return total / len(want)


def match(requested, people: list[dict], speaks=frozenset()) -> list[dict]:
    """For each name in `requested`: {"asked", "options": [{"id", "name", "score", "speaks"}, ...], "picked": an id
    or None}. people: [{"id", "name"}]; speaks: the ids listed for the appointment's language. A name is picked when
    its best fit is good and clearly ahead, or when only one of the equally good fits speaks the language; otherwise
    the options are there to choose from."""
    unique = list({p["id"]: p for p in people if p.get("id") and p.get("name")}.values())
    out = []
    for asked in split_names(requested):
        scored = sorted(((score(asked, p["name"]), p) for p in unique), key=lambda sp: -(sp[0] + (SPEAKS_BONUS if sp[1]["id"] in speaks else 0)))
        good = [(s, p) for s, p in scored if s >= SHOW_SCORE][:SHOWN]
        options = [{"id": p["id"], "name": p["name"], "score": round(s, 2), "speaks": p["id"] in speaks} for s, p in good]
        picked = None
        if good and max(s for s, _ in good) >= PICK_SCORE:
            top = max(s for s, _ in good)
            tier = [p for s, p in good if s >= top - PICK_LEAD]
            speaking = [p for p in tier if p["id"] in speaks]
            if len(tier) == 1:
                picked = tier[0]["id"]
            elif speaks and len(speaking) == 1:
                picked = speaking[0]["id"]
        out.append({"asked": asked, "options": options, "picked": picked})
    return out


def ids_text(ids) -> str:
    """Picked interpreter ids as the form and the stored records keep them: "123,456"."""
    return ",".join(str(int(i)) for i in ids if str(i).strip().isdigit())


def ids_of(value) -> list[int]:
    """"123,456" (or a list) back to ids; anything else is dropped."""
    parts = value if isinstance(value, (list, tuple)) else re.split(r"[\s,]+", text(value))
    return list(dict.fromkeys(int(p) for p in (str(x).strip() for x in parts) if p.isdigit()))
