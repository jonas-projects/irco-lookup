"""Walk-in forms: the sheet a clinic sends for a visit an interpreter worked without a booking, turned into the
appointment Boostlingo should have had.

The patient is one of the county clinics', so most of a booking is the MCHD batch's (mchd.py): the clinic table,
coverage, the two accounts' own questions. What differs is here:

- the visit has happened. It starts when the sheet says the interpreter arrived (no 15 minutes early) and is booked
  for 75 minutes, or to the sheet's own end when the visit ran longer; nothing is broadcast, and Boostlingo files the
  appointment as Archived until the interpreter is put on it and it is marked Completed;
- HealthTrio is asked about the day of the visit: an active plan books it on CareOregon Networks, none on Multco
  Health Division;
- CareOregon Networks is never CareOregon Priority. Multco Health Division is Multco Priority, with the interpreter
  priority Special and the scheduler's initials, unless the work was simultaneous or in a language that earns no
  priority bonus (no_bonus_language);
- wherever it is not a priority type, it is Medical for an interpreter Boostlingo lists under Medical, and Medical
  (non-certified) for anyone else. Who is listed is only known once the appointment exists, so a plan names the
  type to create it with and the one to change it to (service_plan);
- the description is one line, "Provider: <name>" as the sheet gives it, or "Provider: Not listed";
- the signed sheet is uploaded to the appointment as PREFIX_MM.DD.YYYY_HH.MM&NUMBER (form_file_name).

plan() turns one sheet's typed values into the New appointment form's query, as mchd.plan_booking does for a row of
the county's report. Nothing here reads or writes Boostlingo, and nothing is stored.
"""

import re
from datetime import date, datetime, timedelta
from pathlib import PurePath

from core.text import address_tokens, is_sign_language, name_tokens
from core.timefmt import DAY_TZ, clock, day_label, fmt_duration
import checks
import mchd

PREFIX = {"COA": "CON", "MCHD": "MCHD"}   # how the uploaded sheet's name starts, by account
SUBJECT_TAG = "Walk-in"                    # the subject is "<cost code> | <clinic> | Walk-in"
OLD_DAYS = 60                              # a visit further back than this is usually a slip in the year
OPENS, CLOSES = 7, 19                      # a clinic's day: how a time typed without AM or PM is read
BOOKED_MINUTES = 75                        # a visit this long or shorter is booked for this long from its start
NO_PROVIDER = "Not listed"                 # the description is "Provider: <name>", or this when the sheet names none

# Words of a clinic's name that many clinics share: on their own they don't say which clinic is meant
CLINIC_WORDS = {"medical", "dental", "health", "clinic", "center", "high", "school", "student", "county", "the"}
# Words of a street address that say nothing about which street: directions and kinds of street
STREET_WORDS = {"n", "s", "e", "w", "ne", "nw", "se", "sw", "st", "ave", "blvd", "rd", "dr", "jr"}
# Words a sheet uses to say which of two clinics at one address it was ("primary care" is read as medical too)
DENTAL_WORDS = {"dental", "dentist", "dentistry", "hygiene", "hygienist"}
MEDICAL_WORDS = {"medical", "medicine"}
FLOORS = ("first", "second", "third", "fourth", "fifth")

# Languages that earn no Multco Priority bonus, by a word of the language's name as IRCO or Boostlingo writes it
# ("Chin (Zo, Zomi) - Zo", "Hakha Chin", "Akateco - Akatek, Acateco", "Chuukese - Trukese") ...
NO_BONUS_WORDS = {"tigrinya", "chin", "chinn", "zomi", "akateco", "akateko", "akatek", "acateco", "chuukese", "trukese"}
# ... or by the name run together: Haitian Creole, which IRCO's own list calls French Creole
NO_BONUS_NAMES = ("haitiancreole", "frenchcreole")


# --- What the sheet says, as typed -------------------------------------------------------------------

def _typed_day(text) -> tuple[int | None, int, int] | None:
    """(year, month, day) of a date typed as 12/15/2026, 12/15/26, 12-15, 12.15.2026 or 2026-12-15. The year is None
    when none was typed, and as typed (26) when two digits were."""
    t = str(text or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if m:
        return int(m.group(1)), int(m.group(2)), int(m.group(3))
    m = re.fullmatch(r"(\d{1,2})\s*[/.\-]\s*(\d{1,2})(?:\s*[/.\-]\s*(\d{4}|\d{2}))?", t)
    if not m:
        return None
    return (int(m.group(3)) if m.group(3) else None), int(m.group(1)), int(m.group(2))


def _date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_day(text, today: date) -> date | None:
    """The day of the visit. Typed without a year it is the latest such day up to today: a visit is never ahead."""
    typed = _typed_day(text)
    if not typed:
        return None
    year, month, day = typed
    if year is None:
        this_year = _date(today.year, month, day)
        return this_year if this_year and this_year <= today else _date(today.year - 1, month, day)
    return _date(year + 2000 if year < 100 else year, month, day)


def parse_birth(text, today: date) -> date | None:
    """A birth date, which needs its year. Two digits are this century's unless that would be ahead of today."""
    typed = _typed_day(text)
    if not typed or typed[0] is None:
        return None
    year, month, day = typed
    if year < 100:
        year += 2000 if (_date(2000 + year, month, day) or date.max) <= today else 1900
    born = _date(year, month, day)
    return born if born and born <= today else None


def parse_clock(text, after: tuple[int, int] | None = None) -> tuple[tuple[int, int] | None, bool]:
    """((hour, minute) on the 24-hour clock, whether AM or PM had to be guessed) for a time typed as 4:30 PM, 430p,
    4p, 16:30, 1630 or 0930. Typed as 4:30 or 430, with nothing to say which half of the day, it is read as a
    clinic's day runs: 7 to 11 in the morning, 12 to 6 in the afternoon. `after` is the start, for an end time: an
    end read into the morning that is not after it is moved to the evening (6:30 PM to "7:45")."""
    t = re.sub(r"[\s.]", "", str(text or "")).lower()
    m = re.fullmatch(r"(\d{1,2})(?::?(\d{2}))?([ap])m?", t)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        if not 1 <= hour <= 12 or minute > 59:
            return None, False
        return (hour % 12 + (12 if m.group(3) == "p" else 0), minute), False
    m = re.fullmatch(r"(\d{1,2})(?::?(\d{2}))?", t)
    if not m:
        return None, False
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if hour > 23 or minute > 59:
        return None, False
    if hour == 0 or hour > 12 or (len(m.group(1)) == 2 and hour < 10):   # 0:15, 16:30, 0930: the 24-hour clock
        return (hour, minute), False
    if hour < OPENS:
        hour += 12
    elif hour < 12 and after and (hour, minute) <= after:
        hour += 12
    return (hour, minute), True


def _length(minutes: int) -> str:
    return fmt_duration(f"PT{minutes // 60}H{minutes % 60}M")


def _floor(text) -> str:
    """The floor a text names ("2nd Floor", "3rd fl.", "Floor 2", "second floor") as a number, "" when it names none."""
    t = str(text or "").lower()
    m = re.search(r"\b(\d{1,2})\s*(?:st|nd|rd|th)?\s*(?:floor|flr|fl)\b|\b(?:floor|flr)\.?\s*(\d{1,2})\b", t)
    if m:
        return m.group(1) or m.group(2)
    m = re.search(r"\b(first|second|third|fourth|fifth)\s+floor\b", t)
    return str(FLOORS.index(m.group(1)) + 1) if m else ""


def said_of_clinic(text) -> list[str]:
    """What a text says about the clinic beyond its name or address, as the words to say it with: "dental" or
    "medical" (never both), "floor 2"."""
    words = set(address_tokens(mchd.clean(text)))
    dental = bool(words & DENTAL_WORDS)
    medical = bool(words & MEDICAL_WORDS) or {"primary", "care"} <= words
    floor = _floor(text)
    return (["dental" if dental else "medical"] if dental != medical else []) + ([f"floor {floor}"] if floor else [])


def _told_apart(several: list[mchd.Clinic], typed: str) -> list[mchd.Clinic]:
    """Of clinics that fit alike, those the text itself points to: by the kind it names ("Dental", "Medical") or by
    its floor ("2nd Floor", which the clinic's department name gives). All of them when it says neither, when what
    it says fits none of them, or when the kind and the floor point to different ones."""
    said = said_of_clinic(typed) if len(several) > 1 else []
    kind = next((s for s in said if not s.startswith("floor")), "")
    floor = next((s for s in said if s.startswith("floor")), "")
    kinds = [c for c in several if c.dental == (kind == "dental")] if kind else []
    floors = [c for c in several if f"floor {_floor(c.department)}" == floor] if floor else []
    return [c for c in (kinds or several) if c in (floors or several)] or several


def clinic_candidates(text, tell_apart: bool = True) -> list[mchd.Clinic]:
    """The clinics a sheet may mean by what is written on it. Sheets name the clinic every which way, on the Location,
    Subject or Requester Name line: its department code ("ECCDN 2nd Floor Dental"), its cost code, its name or part
    of it ("East County Dental", "Rockwood"), or its street address ("600 NE 8th St, Gresham"), which a medical and
    a dental clinic can share. One clinic when that is clear; several, the likeliest first, when it is not. Where a
    medical and a dental clinic fit alike, "Dental", "Medical" or a floor written with it says which (_told_apart);
    `tell_apart=False` leaves that out, for saying what settled it."""
    typed = mchd.clean(text)
    found = _fitting(typed) if typed else []
    return _told_apart(found, typed) if tell_apart else found


def _fitting(typed: str) -> list[mchd.Clinic]:
    exact = mchd.clinic_for(typed)
    if exact:
        return [exact]
    spaced = f" {re.sub(r'[^A-Z0-9]+', ' ', typed.upper()).strip()} "
    coded = [c for code, c in mchd.CLINICS.items() if f" {code} " in spaced or f" {c.cost_code} " in spaced]
    coded += [mchd.CLINICS[code] for alias, code in mchd.CLINIC_ALIASES.items() if f" {alias} " in spaced and mchd.CLINICS[code] not in coded]
    if coded:
        return coded
    words = address_tokens(typed)
    streets = {c.code: address_tokens(c.address.split(",")[0]) for c in mchd.CLINICS.values()}
    # by address: the house number with the street's own words; failing that, the house number it starts with
    at = [c for c in mchd.CLINICS.values() if streets[c.code][0] in words and set(streets[c.code][1:]) - STREET_WORDS <= set(words)]
    at = at or [c for c in mchd.CLINICS.values() if words and streets[c.code][0] == words[0]]
    # by name: the clinics sharing the most words with it, at least one of them a word that tells clinics apart
    scores = {}
    for c in mchd.CLINICS.values():
        shared = set(words) & set(address_tokens(c.name))
        if shared - CLINIC_WORDS:
            scores[c.code] = 10 * len(shared - CLINIC_WORDS) + len(shared & CLINIC_WORDS)
    named = [c for c in mchd.CLINICS.values() if scores.get(c.code) == max(scores.values())] if scores else []
    if at:
        return [c for c in at if c in named] or at
    return named


# --- The rules -----------------------------------------------------------------------------------------

def no_bonus_language(*names) -> bool:
    """Whether a language earns no Multco Priority bonus, by any of the ways it is written (as typed, as IRCO names
    it, as Boostlingo lists it)."""
    for name in names:
        if set(name_tokens(name)) & NO_BONUS_WORDS or any(n in mchd.squash(name) for n in NO_BONUS_NAMES):
            return True
    return False


def service_plan(kind: str, simultaneous: bool, no_bonus: bool) -> dict:
    """The service type and interpreter priority for a walk-in on an account ("COA" or "MCHD"):
    {"service_type": the type to create it with, "fallback": the type to change it to when the interpreter is not
    listed under the first (None when there is none), "interpreter_priority", "special": whether the interpreter
    priority carries the scheduler's initials}."""
    if kind == "MCHD" and not simultaneous and not no_bonus:
        return {"service_type": mchd.SERVICE_MCHD, "fallback": None, "interpreter_priority": mchd.PRIORITY_SPECIAL, "special": True}
    return {"service_type": mchd.SERVICE_MEDICAL, "fallback": mchd.SERVICE_PLAIN, "interpreter_priority": mchd.PRIORITY_REGULAR,
            "special": False}


def form_file_name(kind: str, start: datetime, number, original: str = "") -> str:
    """The name the sheet is uploaded under: CON_12.15.2026_16.30&7900000000000.pdf. The prefix is the account's, the
    day and the 24-hour time are the start of the service in the appointment's own zone (`start` as the sheet says
    it, not UTC), the number is the appointment's, and the ending is the original file's."""
    number = str(number or "").strip()
    if kind not in PREFIX or not number.isdigit():
        raise ValueError("A sheet is named after its account and its appointment number; one of them is missing.")
    return f"{PREFIX[kind]}_{start:%m.%d.%Y}_{start:%H.%M}&{number}{PurePath(str(original or '')).suffix.lower()}"


# --- One sheet -------------------------------------------------------------------------------------------

def _name_key(first: str, last: str) -> list[str]:
    """A name's words, lower case and in order, so two spellings of one name can be told from two names."""
    return re.findall(r"[a-z]+", f"{first} {last}".lower())


def plan(form: dict, initials: str, now: datetime | None = None) -> dict:
    """What to book for one sheet: account, times, service type, the New appointment form's query, and what stands
    in the way. `form` holds the sheet as typed, by its own lines: clinic (however the sheet names it: see
    clinic_candidates), date and time (the "Date and Time" line), start ("Interpreter arrived at"), end
    ("Appointment ended at"), first, last, dob, medicaid, mrn, language, provider (when the sheet names one, on its
    sticker or by hand), interpreter (the name) and interpreter_id
    (the one picked from Boostlingo's list), simultaneous, signed; and coverage (HealthTrio's answer) or
    coverage_override, as a row of the MCHD batch carries them. The sheet's Duration and Total time Onsite lines are
    not asked for: the two clock times say how long the visit was.

    The visit runs from when the interpreter arrived (failing that, the time on the Date and Time line) to when it
    ended. It is booked from that start for BOOKED_MINUTES, or to the visit's own end when it ran longer: `end` and
    `minutes` are what is booked, `visit_end` and `visit_minutes` what the sheet says. `problems` keep it from being created; `notes` are only worth a look. Boostlingo ids that need a lookup (language, place, option ids) are filled in by mchd.resolve_ids,
    as for the batch."""
    now = (now.astimezone(DAY_TZ) if now and now.tzinfo else now or datetime.now(DAY_TZ)).replace(tzinfo=None)
    today = now.date()
    typed_clinic = mchd.clean(form.get("clinic"))
    choices = clinic_candidates(typed_clinic)
    clinic = choices[0] if len(choices) == 1 else None
    first, last = mchd.clean(form.get("first")), mchd.clean(form.get("last"))
    day = parse_day(form.get("date"), today)
    arrived_hm, arrived_guessed = parse_clock(form.get("start"))
    listed_hm, listed_guessed = parse_clock(form.get("time"))
    start_hm, start_guessed = (arrived_hm, arrived_guessed) if arrived_hm else (listed_hm, listed_guessed)
    end_hm, end_guessed = parse_clock(form.get("end"), after=start_hm)
    dob = parse_birth(form.get("dob"), today)
    medicaid = re.sub(r"\s", "", str(form.get("medicaid") or "")).upper()
    mrn = re.sub(r"\D", "", str(form.get("mrn") or ""))
    typed_language = mchd.clean(form.get("language"))
    language = mchd.language_name(typed_language)
    provider = mchd.provider_name(form.get("provider"))
    interpreter = mchd.clean(form.get("interpreter"))
    interpreter_id = int(form["interpreter_id"]) if str(form.get("interpreter_id") or "").strip().isdigit() else None
    sign = is_sign_language(typed_language) or language == "American Sign Language"
    simultaneous = bool(form.get("simultaneous")) or sign
    signed = bool(form.get("signed"))
    kind = mchd.coverage_kind(form, clinic)
    given = last if form.get("swap") else first       # the first name HealthTrio was asked about ("names swapped")
    cov = mchd.usable_coverage(form, given)             # nothing is taken from an answer that may be about someone else
    service = service_plan(kind, simultaneous, no_bonus_language(typed_language, language)) if kind else None

    problems: list[str] = []
    notes: list[str] = []
    if len(choices) > 1:
        problems.append(f"{typed_clinic} could be {' or '.join(c.name for c in choices[:4])}{' or others' if len(choices) > 4 else ''}: pick one")
    elif not clinic:
        problems.append(f"Unknown clinic {typed_clinic or '(blank)'}")
    else:
        alike = clinic_candidates(typed_clinic, tell_apart=False)
        if len(alike) > 1:      # two fitted and the sheet's own words settled it: said, so that it can be checked
            notes.append(f"{' and '.join(c.name for c in alike[:4])} both fit: taken as {clinic.name}, because the Location box says "
                         f"{' and '.join(said_of_clinic(typed_clinic))}")
    if not day:
        problems.append("No date")
    elif day > today:
        problems.append("The date is ahead of today: a walk-in sheet is for a visit that has happened")
    elif (today - day).days > OLD_DAYS:
        notes.append(f"{day_label(day, today)} is {(today - day).days} days ago: check the year")
    if not start_hm:
        problems.append("No start time")
    if not end_hm:
        problems.append("No end time")
    start = end = minutes = visit_end = visit_minutes = None
    if day and start_hm and end_hm:
        start = datetime(day.year, day.month, day.day, *start_hm)
        visit_end = datetime(day.year, day.month, day.day, *end_hm)
        if visit_end <= start:
            problems.append("The end time is not after the start time")
            start = visit_end = None
        else:
            visit_minutes = int((visit_end - start).total_seconds() // 60)
            end = max(visit_end, start + timedelta(minutes=BOOKED_MINUTES))
            minutes = int((end - start).total_seconds() // 60)
            if end.date() != start.date():
                problems.append(f"Booked for {_length(minutes)} from {clock(start)} it runs past midnight: enter this one in Boostlingo by hand")
            elif day <= today and visit_end > now:
                problems.append(f"The visit is not over yet: it ends at {clock(visit_end)}")
            elif day <= today and end > now:   # Boostlingo files it as Archived only once the booked time has passed
                problems.append(f"It is booked until {clock(end)} ({_length(minutes)} from its start): enter it after that")
            if not arrived_hm:
                notes.append(f"No arrival time on the sheet: the start is the {clock(start)} of its Date and Time line")
            elif listed_hm and listed_hm != arrived_hm:
                notes.append(f"The Date and Time line says {clock(start.replace(hour=listed_hm[0], minute=listed_hm[1]))}, "
                             f"but the interpreter arrived at {clock(start)}: it starts at {clock(start)}")
            for which, at, guessed in (("start", start, start_guessed), ("end", visit_end, end_guessed)):
                if guessed:
                    notes.append(f"Read the {which} as {clock(at)}: no AM or PM was typed")
            if visit_minutes > checks.LONG_MINUTES:
                notes.append(f"{_length(visit_minutes)} is long for one visit: check AM and PM")
    if not first or not last:
        problems.append("No patient name (first and last)")
    if not dob:
        problems.append("No birth date")
    if not re.fullmatch(r"\d{7}", mrn):
        problems.append("MRN isn't 7 digits")
    if medicaid and medicaid != "NONE" and not mchd.MEDICAID.match(medicaid):
        problems.append(f"Medicaid ID {medicaid} doesn't look like one (2 letters, 3 digits, letter, digit, letter)")
    if not language:
        problems.append("No language")
    if not interpreter:
        problems.append("No interpreter")
    elif not interpreter_id:
        problems.append(f"Pick {interpreter} from Boostlingo's interpreters: the name alone isn't enough to put them on it")
    if not kind:
        problems.append("Coverage not checked in HealthTrio yet")
    problems += mchd.coverage_problems(kind, form.get("coverage") or {}, clinic, dob, given,
                                       chosen=form.get("coverage_override") in ("COA", "MCHD"))
    if not signed:
        problems.append("Not signed by the requester: it is not created until it is (a signature beside the clinic's stamp counts)")

    subject = f"{clinic.cost_code} | {clinic.name} | {SUBJECT_TAG}" if clinic else ""
    description = f"Provider: {provider or NO_PROVIDER}"      # as the MCHD batch writes it; it names nobody else
    name_first, name_last = mchd.consumer_names(kind, cov, first, last)
    if first and last and _name_key(name_first, name_last) != _name_key(first, last):
        notes.append(f"HealthTrio has the name as {name_first} {name_last}; the sheet says {first} {last}: "
                     "it is booked under HealthTrio's spelling")
    if cov.get("others"):       # siblings born the same day: said, so that the one taken can be checked
        notes.append(f"HealthTrio has more than one person with that last name and birth date: {cov.get('first', '')} {cov.get('last', '')} "
                     f"was taken by the first name, not {' or '.join(mchd.clean(o.get('first', '') + ' ' + o.get('last', '')) for o in cov['others'])}")
    query: dict[str, object] = {}
    if clinic and start and end and kind:
        query = {
            "account": mchd.COA_ACCOUNT if kind == "COA" else mchd.MCHD_ACCOUNT,
            "comm": "onsite", "onsite_type": mchd.ONSITE_SIMULTANEOUS if simultaneous else mchd.ONSITE_CONSECUTIVE,
            "language": language,      # turned into lang_to by mchd.resolve_ids
            "gender": mchd.GENDER[""],
            "service_type": service["service_type"],
            "priority": mchd.PRIORITY_REGULAR,
            "interpreter_priority": service["interpreter_priority"],
            "interpreter_special": initials if service["special"] else "",
            "subject": subject, "description": description,
            "dates": day.isoformat(), "start": f"{start:%H:%M}", "end": f"{end:%H:%M}", "time_mode": "end",
            "address": clinic.address,     # turned into place by mchd.resolve_ids
            "consumer_type": mchd.PERSON, "c_first": name_first, "c_last": name_last,
            "c_dob": dob.isoformat() if dob else "", "c_mrn": mrn,
            # Nobody is invited: "0" says so (an empty value is dropped on the way to the form, which would then
            # broadcast), and Boostlingo's own auto-broadcast is switched off for this appointment.
            "broadcast": "0", "auto_broadcast": "off",
        }
        for_account, more = mchd.account_query(kind, clinic, cov, name_first, name_last, dob, medicaid, mrn)
        query.update(for_account)
        problems += more

    return {
        "clinic": clinic.code if clinic else "", "clinic_name": clinic.name if clinic else "",
        "clinic_choices": [{"code": c.code, "name": c.name, "address": c.address} for c in choices] if len(choices) > 1 else [],
        "dental": bool(clinic and clinic.dental), "address": clinic.address if clinic else "",
        "date": f"{day:%m/%d/%Y}" if day else mchd.clean(form.get("date")), "weekday": f"{day:%a}" if day else "",
        "start": clock(start) if start else "", "end": clock(end) if end else "", "minutes": minutes,
        "visit_end": clock(visit_end) if visit_end else "", "visit_minutes": visit_minutes,
        "start_at": start.isoformat() if start else "",
        "first": first, "last": last, "dob": f"{dob:%m/%d/%Y}" if dob else "", "mrn": mrn, "medicaid": medicaid,
        "language": language, "simultaneous": simultaneous, "sign": sign,
        "interpreter": interpreter, "interpreter_id": interpreter_id,
        "kind": kind, "prefix": PREFIX.get(kind, ""),
        "coverage_doubt": mchd.doubt_said(form.get("coverage") or {}, given),     # HealthTrio may have found someone else
        "service_type": service["service_type"] if service else None, "service_fallback": service["fallback"] if service else None,
        "priority_bonus": bool(service and service["special"]),
        "signed": signed, "tag": signed,
        "subject": subject, "provider": provider, "description": description,
        "problems": problems, "notes": notes, "query": query,
    }
