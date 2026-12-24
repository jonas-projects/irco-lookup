"""Booking checks shared by the New appointment form and the Day view.

Each rule comes from a problem the scheduling team reported in Teams (see docs/teams-scheduling-problems.md):
a 30-minute booking against the 1-hour minimum, 10:30 PM typed for 10:30 AM, a link left on an onsite
booking so the interpreter joined virtually, a virtual booking with no link until the morning of, a
telephonic booking that never said who calls whom. `check_booking` returns a list of issues, each
{"code", "level", "text"}; level is "warn" (almost always a slip) or "note" (worth a look).
"""

import re
from datetime import datetime, timedelta

from core import ids
from core.text import LINK_PART, LINK_PENDING, is_scheduling_call, is_sign_language  # noqa: F401  (also used through this module)
from core.timefmt import ISO_DURATION, clock

MIN_MINUTES = 60                 # IRCO's minimum booking
MCHD_MIN_MINUTES = 75            # Multnomah County Health Division books 1 hr 15 min minimum
LONG_MINUTES = 5 * 60            # longer than this is usually an AM/PM or end-time slip...
LONG_DAY_ACCOUNTS = ("relay resources", "propio")   # ...except on accounts that book whole days
EARLY_HOUR, LATE_HOUR = 7, 20    # a start before 7 AM or at/after 8 PM is usually AM/PM swapped
SIMULTANEOUS_SOLO_MINUTES = 90   # simultaneous over this takes two interpreters (two bookings)
MCHD_ACCOUNTS = ("multco health", "mchd")
MECP_ACCOUNTS = ("mecp", "multnomah early childhood")

ONSITE_TYPES = ids.ONSITE_TYPES   # Onsite Consecutive, Simultaneous, Whisper, Onsite
VIDEO_TYPES = ids.VIDEO_TYPES     # Boostlingo's own video room: no outside link needed
PHONE_TYPES = ids.PHONE_TYPES
THIRD_PARTY_TYPE = ids.THIRD_PARTY   # Zoom, Teams, Meet...: the requester's link goes in the description

URL = re.compile(r"https?://\S+|\b(?:zoom\.us|meet\.google\.com|teams\.microsoft\.com|teams\.live\.com|webex\.com)/\S*", re.I)
CLOCK = re.compile(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap])\.?m\b", re.I)
TWO_INTERPRETERS = re.compile(r"\b(?:2|two)\s*(?:x\s*)?interpreters?\b|\bx\s?2\b|\b2\s?x\b", re.I)


def mode_of(translation_type_id) -> str:
    """How the interpreter joins: onsite, video (Boostlingo's room), phone, third (outside link), or ""."""
    t = translation_type_id if isinstance(translation_type_id, int) else None
    if t in ONSITE_TYPES:
        return "onsite"
    if t in VIDEO_TYPES:
        return "video"
    if t in PHONE_TYPES:
        return "phone"
    if t == THIRD_PARTY_TYPE:
        return "third"
    return ""


def _clock(text: str) -> set[tuple[int, int]]:
    """Every clock time written in the text, as (hour, minute) in 24-hour form."""
    out = set()
    for h, m, ap in CLOCK.findall(text or ""):
        hour = int(h) % 12 + (12 if ap.lower() == "p" else 0)
        out.add((hour, int(m or 0)))
    return out


def check_booking(*, start: datetime | None, end: datetime | None, translation_type_id, subject: str = "", description: str = "",
                  address: str = "", account: str = "", copies: int | None = 1, simultaneous: bool | None = None,
                  details_known: bool = True) -> list[dict]:
    """Issues with one booking. `start`/`end` are local times. `details_known` is False when only the appointment
    list's fields are at hand (no description), which skips the checks that need it. `copies` is None when unknown
    (the Day view), in which case the subject is read for "(2 interpreters)" instead. Only what interpreters read is
    checked, the subject and description: the PM notes are never shown to them, so a time or a link there misleads nobody."""
    issues: list[dict] = []
    mode = mode_of(translation_type_id)
    acct = (account or "").lower()
    subj = subject or ""
    text = " ".join(t for t in (subj, description) if t)
    minutes = int((end - start).total_seconds() // 60) if start and end and end > start else 0
    if simultaneous is None:
        simultaneous = translation_type_id == ids.ONSITE_SIMULTANEOUS or "simultaneous" in subj.lower()

    def add(code, level, text_):
        issues.append({"code": code, "level": level, "text": text_})

    # --- Time ---------------------------------------------------------------------------
    if start and end and minutes <= 0:
        add("ends_before_start", "warn", "The end time is not after the start time.")
    if 0 < minutes < MIN_MINUTES:
        scheduling_call = is_scheduling_call(subj) or (mode == "phone" and any(a in acct for a in MECP_ACCOUNTS) and "call" in subj.lower())
        if not scheduling_call:  # 15-minute scheduling calls are the one exception
            add("short", "warn", f"Under 1 hour ({minutes} min). IRCO's minimum is 1 hour from the start time.")
    elif MIN_MINUTES <= minutes < MCHD_MIN_MINUTES and any(a in acct for a in MCHD_ACCOUNTS):
        add("mchd_short", "note", f"{minutes} min on a Multco Health Division booking; their minimum is 1 hr 15 min.")
    if minutes > LONG_MINUTES and not any(a in acct for a in LONG_DAY_ACCOUNTS):
        hours = minutes / 60
        add("long", "warn", f"{hours:g} hours long. Check the end time and AM/PM unless this really is an all-day booking.")
    if start and (start.hour < EARLY_HOUR or start.hour >= LATE_HOUR):
        add("odd_hour", "warn", f"Starts at {clock(start)}. Check AM/PM.")
    if simultaneous and minutes > SIMULTANEOUS_SOLO_MINUTES:
        single = copies is not None and copies < 2 if copies is not None else not TWO_INTERPRETERS.search(subj)
        if single:
            add("simultaneous_solo", "note", f"Simultaneous for {minutes / 60:g} hours with one interpreter. Over 1.5 hours takes two "
                                             "(a second booking, and \"(2 interpreters)\" in the subject).")
    if start and end:
        mentioned = _clock(text)
        booked = {(start.hour, start.minute), (end.hour, end.minute)}
        if mentioned and not (mentioned & booked):
            shown = ", ".join(f"{h % 12 or 12}:{m:02d} {'PM' if h >= 12 else 'AM'}" for h, m in sorted(mentioned))
            add("time_mismatch", "note", f"The text mentions {shown}, but the booking is {clock(start)} – {clock(end)}. "
                                         "A cloned booking often keeps the old time in its subject or description.")

    # --- How the interpreter joins ------------------------------------------------------------
    has_url = bool(URL.search(text))
    if mode == "onsite":
        if has_url:
            add("onsite_link", "warn", "Onsite booking with a meeting link in it. Interpreters have joined virtually when they saw a link; "
                                       "take the link out or change the type.")
        if details_known and not (address or "").strip():
            add("onsite_no_address", "warn", "Onsite booking with no address.")
    elif mode == "third":
        if details_known and not has_url and not LINK_PENDING.search(text):
            add("no_link", "warn", "Third-party virtual booking with no meeting link. Put the requester's link in the description, "
                                   "or \"Meeting link to be provided\" while waiting for it.")
        if not re.search(r"\blink\s+(?:is\s+)?in\s+(?:the\s+)?description\b", subj, re.I) and not LINK_PENDING.search(subj):
            add("link_subject", "note", f"Subject doesn't say where the link is. IRCO writes \"{LINK_PART}\" right after the platform "
                                        "(\"Zoom: ...\") so interpreters use the requester's link, not Boostlingo's room.")
    elif mode == "phone":
        if not re.search(r"\bcall", text, re.I):
            add("call_direction", "note", "Telephonic booking that doesn't say who calls whom. Put it in the subject and the description "
                                          "(\"Interpreter please call requester at … upon start time\").")
    return issues


# --- Broadcast ---------------------------------------------------------------------------------
# "requesting Neifa Alvarez", "request Tommy Nguyen or Phuc Dam", "Requested: Ana Quevedo" in a subject; the word
# "requester" never matches (it needs whitespace right after "request", "requesting" or "requested")
REQUESTED = re.compile(r"\b(?i:request(?:ing|ed|s)?)(?::\s*|\s+)(?:(?i:interpreters?)\s*:?\s+)?"
                       r"((?:[A-Z][\w'\-]+)(?:\s+[A-Z][\w'\-]+){0,3}(?:\s*(?:\bor\b|\band\b|&|/)\s*(?:[A-Z][\w'\-]+)(?:\s+[A-Z][\w'\-]+){0,3})*)")
NAME_STOP = {"Call", "Reminder", "Needed", "If", "Please", "Only", "Interpreter", "Interpreters", "Female", "Male", "In", "Virtual",
             "Onsite", "Zoom", "Link", "No", "Not", "Travel", "Pay", "ASAP", "Asap"}
NEW_STATES = ids.NOT_BROADCAST   # Draft Approval, New: nobody has been invited yet
OPEN_STATES = ids.OPEN           # Broadcasted, Confirm Interpreters


def requested_names(subject: str) -> list[str]:
    """Interpreters the subject asks for by name."""
    names = []
    for m in REQUESTED.finditer(subject or ""):
        for part in re.split(r"\s*(?:\bor\b|\band\b|&|/)\s*", m.group(1)):
            words = part.split()
            while words and words[-1] in NAME_STOP:
                words.pop()
            if words and words[0] not in NAME_STOP:
                names.append(" ".join(words))
    return names


def parse_duration(value) -> timedelta | None:
    m = ISO_DURATION.fullmatch(str(value or ""))
    if not m or not any(m.groups()):
        return None
    d, h, mi = (int(x or 0) for x in m.groups())
    return timedelta(days=d, hours=h, minutes=mi)


def _ago(delta: timedelta) -> str:
    if delta >= timedelta(days=1):
        return f"{delta.days} day{'' if delta.days == 1 else 's'}"
    hours = int(delta.total_seconds() // 3600)
    if hours < 1:
        minutes = int(delta.total_seconds() // 60)
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    return f"{hours} hour{'' if hours == 1 else 's'}"


def check_broadcast(*, state, in_state, start: datetime | None, subject: str, assigned: list[str], now: datetime) -> list[dict]:
    """Issues with how a booking was (or wasn't) sent to interpreters. `in_state` is Boostlingo's ISO duration for
    how long the booking has been in its current state; for a New booking that is its age."""
    issues: list[dict] = []
    names = requested_names(subject)
    if state in NEW_STATES:
        age = parse_duration(in_state)
        until = (start - now) if start else None
        soon = until is not None and until < timedelta(days=3)
        old = age is not None and age > timedelta(days=2)
        if soon or old:
            bits = [f"created {_ago(age)} ago" if age else "", f"starts in {_ago(until)}" if until and until > timedelta(0) else ""]
            issues.append({"code": "not_broadcast", "level": "warn" if soon else "note",
                           "text": "Not broadcast yet · " + ", ".join(b for b in bits if b)})
    if names:
        def matches(who: str) -> bool:
            parts = who.lower().split()
            return any(n.split()[0].lower() in parts for n in names)
        if assigned and not any(matches(a) for a in assigned):
            issues.append({"code": "requested_mismatch", "level": "warn",
                           "text": f"Subject requests {' or '.join(names)}, but {', '.join(assigned)} is assigned."})
        elif not assigned and state in OPEN_STATES:
            issues.append({"code": "requested_open", "level": "note",
                           "text": f"Subject requests {' or '.join(names)}. Check the broadcast went to them first."})
    return issues


# --- Address and subject details --------------------------------------------------------------
UNIT = re.compile(r"\b(?:apt|apartment|unit|suite|ste|bldg|building|room|rm)\b\.?\s*#?\s*(\w{0,3}\d[\w-]{0,5})\b|(?<![\w$])#\s?(\w{0,3}\d\w{0,5})\b", re.I)
PHONE = re.compile(r"\(?\d{3}\)?[-. ]?\d{3}[-. ]?\d{4}")
SCHOOL = re.compile(r"school|\bsd\b|\bpps\b|district|head start", re.I)
VENDOR = re.compile(r"propio|singing", re.I)
PELD = re.compile(r"preschool\s*&\s*early|\bpeld\b", re.I)
GROUP_NAMES = re.compile(r"multiple|group|various|families|students|clients|patients|declined|unknown|n/?a\b|tbd|tba|^\s*cr\s*$", re.I)
ODDS_FORM = re.compile(r"\bODDS\b[^.\n]{0,40}\bform\b|\bform\b[^.\n]{0,20}\bODDS\b", re.I)   # "ODHS ODDS Form Required (ILB will email)"


def is_odds_account(account) -> bool:
    """An account of ODHS's Office of Developmental Disabilities Services (ODDS) or one of its units: the only part of
    ODHS whose bookings need the ODDS form, which ILB emails the interpreter. Other ODHS divisions (Child Welfare, Aging
    & People with Disabilities, the Home Care Commission...) and the counties' own developmental disability offices
    don't."""
    name = str(account or "").lower()
    return name.startswith("odhs") and ("odds" in name or "developmental disabilit" in name)


def _has_street_number(address: str) -> bool:
    return any(re.match(r"\s*\d{1,6}[A-Za-z]?\s+\S", part) for part in (address or "").split(","))


def check_details(*, subject: str = "", description: str = "", notes: str = "", address: str = "", suite: str | None = None,
                  account: str = "", consumer: str = "", mode: str = "", details_known: bool = True) -> list[dict]:
    """Address and subject slips. `suite` is the form's second address box; None when the address text is all there is
    (the Day view), in which case a unit already written into the address counts."""
    issues: list[dict] = []
    text = " ".join(t for t in (subject, description, notes) if t)
    acct = account or ""

    def add(code, level, text_):
        issues.append({"code": code, "level": level, "text": text_})

    if mode == "onsite" and address:
        if not _has_street_number(address):
            add("no_street_number", "warn", "The address has no street number; it may have been picked by place name. Check the pin is the building.")
        units = [a or b for a, b in UNIT.findall(text)]
        if units and not suite:
            in_address = suite is None and any(u.lower() in address.lower() for u in units)
            if not in_address:
                add("unit_missing", "warn", f"The request mentions unit/suite \"{units[0]}\" but the address's second line is empty. "
                                             "Interpreters have stood at the wrong door; put it in Apt/Suite/Room #.")
    if details_known and "conference" in subject.lower() and SCHOOL.search(acct) and "parking" not in text.lower():
        add("parking_note", "note", "School conference without a parking note. IRCO adds \"**Interpreter please arrive earlier to find "
                                    "parking and avoid being late**\" to the subject.")
    if subject.lower().count("bonus") >= 2:
        add("double_bonus", "warn", "\"Bonus\" appears twice in the subject. The automation adds the bonus text itself; keep it out of the subject.")
    letters = re.sub(r"[^A-Za-z]", "", consumer or "")
    if consumer and len(letters) < 3 and not GROUP_NAMES.search(consumer):
        add("consumer_short", "warn", f"Consumer name is just \"{consumer.strip()}\". Billing needs at least a first name.")
    if details_known and PELD.search(acct) and not re.search(r"\b\d{4,}\b", text):
        add("billing_code", "note", "Multco Preschool & Early Learning bookings need the billing code; none in the subject or description.")
    if details_known and acct.lower().startswith("irco") and not re.search(r"project|program", text, re.I):
        add("program_name", "note", "IRCO program booking with no project or program name; billing needs it.")
    if VENDOR.search(acct) and details_known and not PHONE.search(text):
        add("vendor_contact", "note", "Vendor request (Propio / Singing Resource): add the site name and an onsite contact number.")
    if acct.lower().startswith("odhs") and not is_odds_account(acct) and ODDS_FORM.search(text):
        add("odds_form_not_needed", "warn", f"{acct.strip()} isn't ODHS ODDS, and only ODDS bookings need the ODDS form. Take the ODDS form "
                                            "note out; the requester will otherwise wait for a form nobody sends.")
    return issues


# --- Cancellations -------------------------------------------------------------------------------
CANCEL_HOURS = 24          # a requester's cancellation inside this is billable and the interpreter is paid...
CANCEL_HOURS_SIGN = 48     # ...48 hours for ASL and CDI
CANCELED_STATE = ids.CANCELED


def check_cancel(*, state, state_updated: datetime | None, start: datetime | None, language: str, assigned: list[str]) -> list[dict]:
    """A canceled booking that was canceled inside the policy window: it has to be closed with fees (and the interpreter
    paid and emailed), not just canceled. `state_updated` is when Boostlingo last changed the state, i.e. the cancel time."""
    if state != CANCELED_STATE or not state_updated or not start:
        return []
    window = CANCEL_HOURS_SIGN if is_sign_language(language) else CANCEL_HOURS
    before = start - state_updated
    hours = before.total_seconds() / 3600
    if hours >= window:
        return []
    who = f"{', '.join(assigned)} was assigned: " if assigned else ""
    if hours < 0:
        return [{"code": "late_cancel", "level": "warn",
                 "text": f"Canceled {_ago(-before)} after the start time. {who}close it out with payment and charges, not as canceled."}]
    return [{"code": "late_cancel", "level": "note",
             "text": f"Canceled {_ago(before)} before the start, inside the {window}-hour policy. {who}check it was closed with fees "
                     "and the cancel-with-pay email went out."}]
