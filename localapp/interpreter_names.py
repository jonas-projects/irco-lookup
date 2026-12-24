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
WORKED_BONUS = 0.04  # among equally close names, someone who has worked for this requester before comes first
HISTORY_LEAD = 2     # ... and is picked when nobody else in the tier has, or they have at least this many times as many

# Boostlingo "interpreters" that stand for an arrangement with its own rules, not a person. A broadcast never goes to
# one unless the scheduler names it in Requested interpreter with every one of these words; a close spelling or part
# of the name never finds it. A Boostlingo name holding all the words of one is that placeholder (Boostlingo calls it
# "On-demand Interpreter Reservations"); PLACEHOLDER_IDS catch it should it be renamed.
PLACEHOLDERS = ("On-demand Reservations",)
PLACEHOLDER_IDS = frozenset({423445})


def _placeholder_words(name) -> set[str] | None:
    have = set(name_tokens(name))
    return next((set(name_tokens(p)) for p in PLACEHOLDERS if have and set(name_tokens(p)) <= have), None)


def is_placeholder(name, interpreter_id=None) -> bool:
    """Whether a Boostlingo interpreter is one of the PLACEHOLDERS: by id, or by every word of one in its name
    (case, hyphens and spacing aside)."""
    return interpreter_id in PLACEHOLDER_IDS or _placeholder_words(name) is not None


def asks_for(requested, name, interpreter_id=None) -> bool:
    """Whether a Requested interpreter entry asks for this placeholder: one of its names holds every word of the
    placeholder's ("On-demand Reservations", "On-Demand Interpreter Reservations")."""
    words = _placeholder_words(name) or (set(name_tokens(PLACEHOLDERS[0])) if interpreter_id in PLACEHOLDER_IDS else None)
    return bool(words) and any(words <= set(name_tokens(asked)) for asked in split_names(requested))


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


def match(requested, people: list[dict], speaks=frozenset(), worked=None) -> list[dict]:
    """For each name in `requested`: {"asked", "options": [{"id", "name", "score", "speaks", "worked", "last"}, ...],
    "picked": an id or None, "why": "name", "history" or "language"}. people: [{"id", "name"}]; speaks: the ids listed
    for the appointment's language; worked: {id: {"times", "last"}}, who has worked for the requester before
    (appointments.requesters.past_interpreters). A name is picked when its best fit is good and clearly ahead; among
    equally good fits ("Ana" fits every Ana), when only one has worked for this requester, or has at least HISTORY_LEAD
    times as many of their bookings as the next; else when only one speaks the language; otherwise the options are
    there to choose from. A placeholder (PLACEHOLDERS) is offered only to a name that asks for it."""
    worked = worked or {}
    unique = list({p["id"]: p for p in people if p.get("id") and p.get("name")}.values())
    out = []
    for asked in split_names(requested):
        fits = [p for p in unique if not is_placeholder(p["name"], p["id"]) or asks_for(asked, p["name"], p["id"])]
        scored = sorted(((score(asked, p["name"]), p) for p in fits),
                        key=lambda sp: -(sp[0] + (SPEAKS_BONUS if sp[1]["id"] in speaks else 0) + (WORKED_BONUS if sp[1]["id"] in worked else 0)
                                         + min(worked.get(sp[1]["id"], {}).get("times", 0), 99) / 10000))   # the most bookings first
        good = [(s, p) for s, p in scored if s >= SHOW_SCORE][:SHOWN]
        options = [{"id": p["id"], "name": p["name"], "score": round(s, 2), "speaks": p["id"] in speaks,
                    "worked": worked.get(p["id"], {}).get("times", 0), "last": worked.get(p["id"], {}).get("last", "")} for s, p in good]
        picked, why = None, ""
        if good and max(s for s, _ in good) >= PICK_SCORE:
            top = max(s for s, _ in good)
            tier = [p for s, p in good if s >= top - PICK_LEAD]
            speaking = [p for p in tier if p["id"] in speaks]
            times = sorted(((worked.get(p["id"], {}).get("times", 0), p["id"]) for p in tier), reverse=True)
            if len(tier) == 1:
                picked, why = tier[0]["id"], "name"
            elif times and times[0][0] and (len(times) == 1 or times[0][0] >= HISTORY_LEAD * max(times[1][0], 1) or not times[1][0]):
                picked, why = times[0][1], "history"
            elif speaks and len(speaking) == 1:
                picked, why = speaking[0]["id"], "language"
        out.append({"asked": asked, "options": options, "picked": picked, "why": why})
    return out


def ids_text(ids) -> str:
    """Picked interpreter ids as the form and the stored records keep them: "123,456"."""
    return ",".join(str(int(i)) for i in ids if str(i).strip().isdigit())


def ids_of(value) -> list[int]:
    """"123,456" (or a list) back to ids; anything else is dropped."""
    parts = value if isinstance(value, (list, tuple)) else re.split(r"[\s,]+", text(value))
    return list(dict.fromkeys(int(p) for p in (str(x).strip() for x in parts) if p.isdigit()))
