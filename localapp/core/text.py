"""Text: turning Boostlingo's values into something to show, and comparing names and addresses."""

import re
import unicodedata

# Street words Boostlingo and requesters write both ways, as one token each when addresses are compared.
ABBREVIATIONS = {
    "street": "st", "avenue": "ave", "av": "ave", "boulevard": "blvd", "road": "rd", "drive": "dr",
    "lane": "ln", "court": "ct", "place": "pl", "parkway": "pkwy", "highway": "hwy", "terrace": "ter",
    "circle": "cir", "square": "sq", "way": "way", "suite": "ste", "apartment": "apt", "building": "bldg",
    "northeast": "ne", "northwest": "nw", "southeast": "se", "southwest": "sw",
    "north": "n", "south": "s", "east": "e", "west": "w", "oregon": "or", "washington": "wa",
}


def text(value) -> str:
    """A value from Boostlingo as text to show: "" for nothing, Yes/No for a flag, a list joined with commas,
    and the name of a {id, name} record."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple)):
        return ", ".join(t for t in (text(v) for v in value) if t)
    if isinstance(value, dict):
        return text(value.get("displayName") or value.get("name") or value.get("value") or "")
    return str(value).strip()


def plural(count, word: str, many: str | None = None) -> str:
    """"1 booking", "2 bookings", "0 bookings"; `many` is the plural when adding an s doesn't make it."""
    try:
        n = int(count)
    except (TypeError, ValueError):
        n = 0
    return f"{n} {word if n == 1 else (many or word + 's')}"


def name_tokens(name) -> list[str]:
    """Lower-case, accent-free words of a name, for matching "Jose" to "José Pérez"."""
    plain = unicodedata.normalize("NFKD", text(name)).encode("ascii", "ignore").decode()
    return [t for t in re.split(r"[^a-z0-9]+", plain.lower()) if t]


def first_name_fit(a, b) -> int:
    """How well two first names fit one person. 2: the same letters, however they are spaced, capitalized or
    accented ("Ana Maria", "ANAMARIA"). 1: the same first word, with what follows left out on one side or only an
    initial there ("Ana Maria", "ANA M", "Ana"). 0: anything else. A single letter's difference is another name:
    siblings born on one day are often named a letter apart."""
    x, y = name_tokens(a), name_tokens(b)
    if not x or not y:
        return 0
    if "".join(x) == "".join(y):
        return 2

    def fits(s: str, t: str) -> bool:
        return s == t or (len(s) == 1 and t.startswith(s)) or (len(t) == 1 and s.startswith(t))
    return 1 if x[0] == y[0] and all(fits(s, t) for s, t in zip(x[1:], y[1:])) else 0


def address_tokens(value: str) -> list[str]:
    """The words of an address for comparing two of them: lower case, "Street" and "St" alike, no "USA"."""
    tokens = re.split(r"[\s,.#/()-]+", (value or "").lower())
    return [ABBREVIATIONS.get(t, t) for t in tokens if t and t not in ("usa", "us", "united", "states")]


def is_sign_language(name) -> bool:
    """Whether a language name is ASL or CDI, which have their own staffing and cancellation rules."""
    n = (name or "").lower()
    return "(asl)" in n or "(cdi)" in n or n.strip() in ("asl", "cdi")


# --- the unit inside an address ---------------------------------------------------------------------
# An address is matched to a place on the map, and the place has no apartment: whatever follows the street is lost
# unless it is taken out first and kept in the address's second line. A unit here is a word for one and its number
# ("Apt 12", "Unit 2B", "Ste 210", "Bldg C", "Space 14", "Floor 3", "3rd Floor") or a bare "#12". The id has a digit or
# is a single letter, so "Unit Rd" and "Room Salem" are not units.
_UNIT_ID = r"(?:\w{0,3}\d[\w-]{0,5}|[A-Za-z])"
_ADDRESS_UNIT = re.compile(
    r"(?:(?<=\s)|(?<=,))("
    r"(?:apt|apartment|unit|suite|ste|bldg|building|room|rm|space|spc|trailer|trlr|lot|floor)\b\.?\s*#?\s*" + _UNIT_ID + r"\b"
    r"|\d{1,3}(?:st|nd|rd|th)\s+floor\b"
    r"|#\s?" + _UNIT_ID + r"\b)", re.I)
_STREET_NUMBER = re.compile(r"(?<![\w#])\d{1,6}[A-Za-z]?\s+\S")


def split_unit(address) -> tuple[str, str]:
    """("100 Example St, Portland, OR 97201", "Apt 12") from "100 Example St Apt 12, Portland, OR 97201": the address
    without its unit, and the unit as written ("" when there is none; several are joined with commas). Only what
    comes after the street number counts, so "Example Building 501 SE Main St" keeps its name."""
    full = " ".join(str(address or "").split())
    units, rest, at = [], "", 0
    for m in _ADDRESS_UNIT.finditer(full):
        if not _STREET_NUMBER.search(full[:m.start()]):
            continue
        units.append(" ".join(m.group(1).split()))
        rest += full[at:m.start()]
        at = m.end()
    if not units:
        return full, ""
    rest += full[at:]
    rest = re.sub(r"\s+,", ",", rest)
    rest = re.sub(r",(?:\s*,)+", ",", rest)
    rest = re.sub(r"\s{2,}", " ", rest).strip(" ,")
    return rest, ", ".join(units)


def unit_following(address, body) -> str:
    """The unit an email writes right after an address ("" when it writes none): "Apt 12" for the address
    "100 Example St, Portland" and the line "Location: 100 Example St Apt 12". For checking that a request read from
    an email kept the apartment. The street is found by its own words, whatever the spacing and commas."""
    street = next((p for p in split_unit(address)[0].split(",") if _STREET_NUMBER.match(p.strip())), "")
    words = re.findall(r"[\w#]+", street)
    if len(words) < 2 or not body:
        return ""
    found = re.search(r"[\s,.]+".join(re.escape(w) for w in words), str(body), re.I)
    if not found:
        return ""
    line = re.split(r"[\r\n]", str(body)[found.start():found.end() + 40])[0]
    street_end = found.end() - found.start()
    unit = _ADDRESS_UNIT.search(line, street_end)
    # the unit has to follow the street directly: nothing but a comma or a space between them
    if not unit or line[street_end:unit.start()].strip(" ,."):
        return ""
    return " ".join(unit.group(1).split())


# --- a phone number, and nothing else ------------------------------------------------------------------
_PHONE_ONE = re.compile(r"(\+?[\d\s().\-]+?)(?:\s*(?:x|ext\.?|extension)\s*\.?\s*\d{1,6})?", re.I)


def phone_key(value) -> str:
    """The digits of one phone number without a leading US 1 or an extension, for telling two spellings of the same
    number apart: "(503) 555-0100 x12" and "+1 503.555.0100" are both "5035550100"."""
    m = _PHONE_ONE.fullmatch(str(value or "").strip())
    digits = re.sub(r"\D", "", m.group(1) if m else str(value or ""))
    return digits[1:] if len(digits) == 11 and digits.startswith("1") else digits


def phones(value) -> list[str]:
    """The phone numbers in a text that holds phone numbers and nothing else, each as written; [] when it holds
    anything else. A number is ten digits with an area code, written any usual way ("503-555-0100",
    "(503) 555-0100", "+1 503 555 0100"), with an extension if there is one ("x12", "ext. 12"); a number from another
    country starts with + and its country code. Several may be given, separated by a comma, a semicolon, a slash or
    "or". Names, notes and email addresses are not phone numbers."""
    parts = [p.strip() for p in re.split(r"\s*(?:,|;|/|\bor\b)\s*", str(value or "").strip(), flags=re.I)]
    if not parts or not all(parts):
        return []
    for part in parts:
        m = _PHONE_ONE.fullmatch(part)
        if not m:
            return []
        digits = re.sub(r"\D", "", m.group(1))
        if m.group(1).lstrip().startswith("+") and not digits.startswith("1"):
            if not 8 <= len(digits) <= 15:
                return []
        elif not (len(digits) == 10 or (len(digits) == 11 and digits.startswith("1"))):
            return []
    return parts


def is_phone(value) -> bool:
    """Whether the text is one phone number or several, and nothing else (see phones)."""
    return bool(phones(value))


# --- the requester's phone in a description -----------------------------------------------------------
# A description starts with who asked: "Requester: Name 503-555-0100" (or "Requester/Provider: ..."). The same number
# is the answer to the account's phone question, and each is kept in step with the other.
_PHONE_IN_TEXT = re.compile(r"(?<![\w/=.-])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?:\s*(?:x|ext\.?)\s*\d{1,6})?(?![\w/=-])", re.I)
_REQUESTER_LINE = re.compile(r"(?im)^[ \t]*requester(?:[ \t]*/[ \t]*provider)?[ \t]*:.*$")


def phones_in(value) -> list[str]:
    """The phone numbers written somewhere in a text, each as written. A number inside a link or a longer run of
    digits (a meeting id, say) is not one."""
    return [m.group(0).strip() for m in _PHONE_IN_TEXT.finditer(str(value or ""))]


def requester_phones(description) -> list[str]:
    """The phone numbers on a description's Requester line (or Requester/Provider line), as written; [] without one."""
    line = _REQUESTER_LINE.search(str(description or ""))
    return phones_in(line.group(0)) if line else []


def with_requester_phone(description, phone) -> str:
    """The description with the requester's phone in it. A number already anywhere in the description is left where
    it is. Otherwise it goes at the end of the Requester line ("Requester: Name" becomes "Requester: Name
    503-555-0100"; a line that has another number gets "or" and this one), and a description with no such line gets
    "Requester: 503-555-0100" as its first line. Text that is not a phone number changes nothing."""
    text_ = str(description or "")
    have = {phone_key(n) for n in phones_in(text_)}
    missing = [n for n in phones(phone) if phone_key(n) not in have]
    if not missing:
        return text_
    add = " or ".join(missing)
    line = _REQUESTER_LINE.search(text_)
    if not line:
        return f"Requester: {add}" + ("\n" + text_ if text_.strip() else "")
    old = line.group(0).rstrip()
    return text_[:line.start()] + old + (" or " if phones_in(old) else " ") + add + text_[line.end():]


# --- a requested interpreter in a subject ---------------------------------------------------------------
_REQUESTED_PART = re.compile(r"(?i)(\brequested\s*:\s*)([^|]*?)(?=\s*(?:\||$))")


def requested_first_names(subject) -> str:
    """The subject with only first names after "Requested:": "… | Requested: Sam Sample or Alex Example | …" becomes
    "… | Requested: Sam or Alex | …". A subject names the interpreter for the reader; who is invited is decided from
    the full name, kept elsewhere."""
    def first(match):
        names = re.split(r"(\s*(?:,|/|&|\bor\b|\band\b)\s*)", match.group(2).strip(), flags=re.I)
        return match.group(1) + "".join(part if i % 2 else (part.split() or [""])[0] for i, part in enumerate(names))
    return _REQUESTED_PART.sub(first, str(subject or ""))


# --- the team's wording for the reminder tag and a virtual appointment's link ------------------------------------
# Agreed with the scheduling team: the reminder tag says when the call is made, and a virtual appointment's subject
# says, right after the platform, that the link to use is the one in the description (not Boostlingo's own join
# button), so an interpreter who joins the wrong room cannot say the subject didn't tell them.
REMINDER_TAG = "Reminder Call Needed 1 day before meeting"
NO_REMINDER_TAG = "No Reminder Call Needed"
LINK_PART = "**LINK in description** (only use this link)"
LINK_PENDING = re.compile(r"link\s+(?:to\s+be|will\s+be|is\s+being|pending|tba|tbd)|(?:to\s+be|will\s+be)\s+provided|awaiting\s+(?:the\s+)?link"
                          r"|waiting\s+(?:on|for)\s+(?:the\s+)?link|no\s+link\s+yet", re.I)
_LINK_SAID = re.compile(r"\blink\s+(?:is\s+)?in\s+(?:the\s+)?description\b", re.I)
_BARE_REMINDER = re.compile(r"^reminder\s+call\s+needed$", re.I)
_PLATFORM_PART = re.compile(r"^(?:virtual\s+(?:via|on|using)\s+)?(google\s+meets?|microsoft\s+teams|teams|zoom|webex|virtual)\b(\s+simultaneous\b)?[\s:,-]*(?:for\s+)?(.*)$", re.I)


def _parts(subject) -> list[str]:
    return [p.strip() for p in str(subject or "").split("|") if p.strip()]


def with_reminder_tag(subject) -> str:
    """The subject with IRCO's reminder tag: a bare "Reminder Call Needed" part becomes "Reminder Call Needed 1 day
    before meeting". Any other wording ("No Reminder Call Needed", a tag that already says when) stands."""
    parts = _parts(subject)
    if not any(_BARE_REMINDER.match(p) for p in parts):
        return str(subject or "")
    return " | ".join(REMINDER_TAG if _BARE_REMINDER.match(p) else p for p in parts)


_REMINDER_NEEDED = re.compile(r"^reminder\s+call\s+needed\b", re.I)
_FAMILY_LINE = re.compile(r"(?im)^[ \t]*family[ \t]+contact[ \t]*:.*$")


def without_reminder_tag(subject) -> str:
    """The subject without its "Reminder Call Needed ..." part. "No Reminder Call Needed" and the rest stand."""
    parts = _parts(subject)
    if not any(_REMINDER_NEEDED.match(p) for p in parts):
        return str(subject or "")
    return " | ".join(p for p in parts if not _REMINDER_NEEDED.match(p))


def family_phones(description) -> list[str]:
    """The phone numbers on a description's "Family Contact:" line, as written; [] without one."""
    line = _FAMILY_LINE.search(str(description or ""))
    return phones_in(line.group(0)) if line else []


def with_link_part(subject) -> str:
    """A virtual appointment's subject with "**LINK in description** (only use this link)" right after the platform:
    "Zoom for a parent meeting | ..." becomes "Zoom: **LINK in description** (only use this link) | a parent meeting | ...",
    and "Zoom Simultaneous for ..." keeps "Simultaneous" as a part of its own after the link. Unchanged when the
    subject already says the link is in the description, says the link is still to come, or names no platform."""
    subject = str(subject or "")
    if _LINK_SAID.search(subject) or LINK_PENDING.search(subject):
        return subject
    parts = _parts(subject)
    for i, part in enumerate(parts):
        m = _PLATFORM_PART.match(part)
        if m:
            platform = " ".join(m.group(1).split())
            rest = [p for p in ("Simultaneous" if m.group(2) else "", m.group(3).strip()) if p]
            return " | ".join(parts[:i] + [f"{platform}: {LINK_PART}"] + rest + parts[i + 1:])
    return subject


# --- who calls whom on a telephonic appointment ---------------------------------------------------------
# IRCO's line, in the subject and in the description alike, unless the requester asked for something else (they will
# call the interpreter, a dial-in or conference line, the interpreter calls the family): then theirs stands.
CALL_LINE = "Interpreter please call requester at {phone} upon start time"

# A scheduling call: the interpreter phones the family to have them pick a meeting time and reports back to IRCO.
# It is booked for 15 minutes (the one exception to the hour minimum), billed and paid for 15, and its subject is
# this fixed text; the subject is what marks it everywhere (no who-calls line, no under-an-hour warning).
SCHEDULING_CALL_TAG = "***REq. scheduling call 15 mins only***"
SCHEDULING_CALL_SUBJECT = (SCHEDULING_CALL_TAG + " | Interpreter please contact the family to have them select a date/time "
                           "(location sometimes asked) then call or email IRCO ILB with results (see description box for full message)")
SCHEDULING_CALL_MINUTES = 15
_SCHEDULING_CALL = re.compile(r"\breq\.?\s*scheduling\s+call\b", re.I)


def is_scheduling_call(subject) -> bool:
    """Whether an appointment's subject marks it as a scheduling call ("***REq. scheduling call 15 mins only*** | ...")."""
    return bool(_SCHEDULING_CALL.search(str(subject or "")))
_CALL_STANDARD = re.compile(r"\binterpreter\s+please\s+call\s+requester\s+at\b[^|\n]*", re.I)
_WHO_CALLS = re.compile(
    r"\binterpreter\s+(?:please\s+|will\s+|to\s+|should\s+|must\s+|needs?\s+to\s+)?calls?\b"      # "Interpreter please call ...", "interpreter calls the clinic"
    r"|\b(?:will\s+)?calls?\s+(?:the\s+)?interpreter\b"                                            # "... will call the interpreter"
    r"|\bdial[\s-]?in\b|\bconference\s+(?:line|call|number|bridge)\b|\b(?:3|three)[\s-]?way\b|\bcall[\s-]?in\s+(?:number|line)\b", re.I)
_SUBJECT_TAIL = re.compile(r"(?i)^\s*(?:requested\s*:|(?:no\s+)?reminder\s+call\s+needed\b)")


def says_who_calls(*texts) -> bool:
    """Whether any of the texts says who calls whom: IRCO's own line, or an arrangement in other words ("we will call
    the interpreter", "Dial-in: ..."). "Reminder Call Needed" and "a call to arrange a visit" say nothing of the kind."""
    return any(_WHO_CALLS.search(str(t or "")) for t in texts)


def call_line(phone) -> str:
    """IRCO's line for a telephonic appointment with this number ("" when it is not a phone number)."""
    numbers = phones(phone)
    return CALL_LINE.format(phone=" or ".join(numbers)) if numbers else ""


def with_call_line(subject, description, phone) -> tuple[str, str]:
    """(subject, description) of a telephonic appointment with IRCO's line in both. An arrangement the requester
    asked for, in either, stands and nothing is added. The line already in one of them is copied to the other as it
    is written there. In the subject it is a part of its own, before "Requested: ..." and the reminder tag; in the
    description a line of its own under the Requester line. Without a phone number and without the line anywhere,
    nothing changes."""
    subject, description = str(subject or ""), str(description or "")
    if is_scheduling_call(subject):   # the interpreter calls the family, as the subject says; never the requester
        return subject, description
    in_subject, in_description = _CALL_STANDARD.search(subject), _CALL_STANDARD.search(description)
    if (says_who_calls(subject) and not in_subject) or (says_who_calls(description) and not in_description):
        return subject, description
    line = (in_subject or in_description).group(0).strip() if (in_subject or in_description) else call_line(phone)
    if not line:
        return subject, description
    if not in_subject:
        parts = [p.strip() for p in subject.split("|") if p.strip()]
        at = next((i for i, p in enumerate(parts) if _SUBJECT_TAIL.match(p)), len(parts))
        subject = " | ".join(parts[:at] + [line] + parts[at:])
    if not in_description:
        who = _REQUESTER_LINE.search(description)
        if who:
            description = description[:who.end()] + "\n" + line + description[who.end():]
        else:
            description = line + ("\n" + description if description.strip() else "")
    return subject, description
