"""New appointment (mirror of Boostlingo's "New Appointment" form).

Builds the same AppointmentSaveModel that Boostlingo's form saves with
POST /api/web/appointment/appointment-edit, from the same lookups the real form
reads (account settings, the account's form definition, list policies,
requesters, consumers, saved locations, dictionaries), and shows it as a
preview. Nothing is sent to Boostlingo: this module only reads.

The structure follows the real form, section by section:
Account · Communication Type · Invite List (scheduled calls) · Language ·
Client & Account · Consumer · Date & Time · Location · Rates · Options & Notes ·
Preview. What Boostlingo shows or hides depending on other answers is
expressed as named *rules* (see `RULES` below); the template hides elements
with data-show="<rule>" and the page script toggles them from the same rules.

"More bookings": extra rows (b_dates, b_start, b_end, b_duration, b_lang_to)
make further appointments that share everything else with the first one; a
blank cell inherits the first booking's value. The payload becomes a list.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from itertools import zip_longest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import checks
import interpreter_names
import settings
from boostlingo import Boostlingo, BoostlingoError
from core.ids import GENDER_ONLY, GENDER_PREFERRED
from core.text import CALL_LINE, is_phone, is_scheduling_call, says_who_calls, split_unit, with_call_line, with_requester_phone
from core.timefmt import zone
from places import Places, PlacesError

# Boostlingo's "Communication Type" buttons, in its order, and the translation types each stands for.
COMM_GROUPS = [
    ("onsite", "Onsite", (1, 4, 5, 8)),
    ("opi", "Scheduled Telephonic", (3,)),
    ("vri", "Scheduled Video Interpreting", (2,)),
    ("third", "Third Party Platform", (9,)),
    ("ai", "On-Demand AI Interpreter", (10,)),
]
ONSITE_TYPES = (1, 4, 5)  # "Onsite type": Consecutive, Simultaneous, Whisper
SCHEDULED_CALLS = ("opi", "vri")  # phone/video calls Boostlingo hosts: invite list and per-call payment options
ROLE_FLAG = {"onsite": "roleAccessToOSI", "opi": "roleAccessToScheduledOPI", "vri": "roleAccessToScheduledVRI",
             "third": "roleAccessToThirdPartyPlatform"}
# translationType.communicationType -> which of the model's three flags is set
COMMUNICATION = {1: "opi", 2: "vri", 4: "onsite", 8: "onsite"}
HIDDEN_APPOINTMENT_TYPES = {3}  # "Training" isn't offered by Boostlingo's form for IRCO's accounts
ONE_TIME, DAILY, WEEKLY, MONTHLY = 5, 1, 2, 3  # recurrences dictionary ids
RECURRENCE_KIND = {DAILY: "daily", WEEKLY: "weekly", MONTHLY: "monthly"}
WEEKDAYS = [(1, "Sunday"), (2, "Monday"), (4, "Tuesday"), (8, "Wednesday"), (16, "Thursday"), (32, "Friday"), (64, "Saturday")]
WEEKDAYS_MON_FRI = 62
WEEKS_OF_MONTH = [(1, "First"), (2, "Second"), (3, "Third"), (4, "Fourth"), (5, "Last")]  # weekOfMonth; "Last" assumed 5
RATE_MODES = [("standard", "standard hr/min rate"), ("daily", "daily rate"), ("override", "Override pay for this appointment...")]
RATE_TYPE_ID = {"standard": 1, "daily": 2, "override": 3}   # clientRateInvoiceTypeId; 1 confirmed, 2 and 3 inferred
RATE_UNITS = [(1, "min"), (2, "hr"), (3, "Fixed")]
RATE_ROUNDING = [(1, "Pro-rata"), (2, "1 min"), (3, "5 min"), (4, "15 min"), (5, "30 min"), (6, "1 hr")]
RATE_DIRECTIONS = [(1, "Up"), (2, "Down"), (3, "Up/Down")]
PAY_OPTIONS = [(1, "Scheduled duration"), (2, "Actual duration"), (3, "Actual with minimum scheduled duration")]
INVITE_ROWS = 3
SCHEDULER_INITIALS = settings.SCHEDULER_INITIALS  # prefills "Scheduler's Initial"
DEFAULT_CONSUMER_TYPE = "Person"  # the consumer type selected until another is chosen
# Fields the scheduler always fills in: shown with a colour cue that changes once they're filled
ATTENTION_FIELDS = ("requester tel", "description")
PHONE_EXAMPLE = "503-555-0123"


def is_phone_question(label) -> bool:
    """Whether one of an account's own questions asks for the requester's phone number ("Requester Tel #",
    "Requestor Phone"). Boostlingo takes any text there; this app takes a phone number only."""
    key = _str(label).lower()
    return ("requester" in key or "requestor" in key) and ("tel" in key or "phone" in key)


REQUESTED_MODES = ("first", "only")


def requested_mode_for(language) -> str:
    """How a broadcast treats a requested interpreter for an appointment in this language: "first" (they are invited
    first, and everyone else eligible requested_first_hours later) unless the language is on the only-list
    (settings.REQUESTED_ONLY_LANGUAGES), where the requested interpreter alone is invited. language is the name
    Boostlingo lists ("Spanish - Español"); the list may carry the whole name or the part before " - "."""
    name = _str(language).lower()
    return "only" if {name, name.split(" - ")[0].strip()} & set(settings.REQUESTED_ONLY_LANGUAGES) else "first"


def hours_text(hours: float) -> str:
    """"2 hours", "1 hour", "1.5 hours", "30 minutes"."""
    if hours < 1:
        return f"{round(hours * 60)} minutes"
    return f"{hours:g} hour" + ("" if hours == 1 else "s")


def requested_first_hours(start, at=None, tz_name="") -> float:
    """How long a requested interpreter has an appointment to themselves before everyone else eligible is invited:
    by how many calendar days ahead it starts, counted in its own zone from `at` (when the requested interpreter is
    invited; now when not given), along settings.REQUESTED_FIRST_STEPS. No start known: the shortest wait."""
    steps = settings.REQUESTED_FIRST_STEPS
    if not start:
        return steps[0][1]
    tz = zone(tz_name)
    days = (start.astimezone(tz).date() - (at or datetime.now(timezone.utc)).astimezone(tz).date()).days
    return next((hours for after, hours in reversed(steps) if days >= after), steps[0][1])


MORNING_MARGIN = timedelta(hours=2)   # a follow-up held to the morning must still go out this long before the start


def rest_due(start, at=None, tz_name="") -> dict:
    """When everyone else eligible is invited after a requested interpreter was invited at `at` (now when not given):
    requested_first_hours later, except that a time falling at night (after_hours, Pacific) waits for BROADCAST_HOUR
    the next morning, as long as that is still MORNING_MARGIN before the start; otherwise the night time stands.
    Returns {"due": UTC datetime, "hours": the wait, "morning": True when held to the morning}."""
    at = at or datetime.now(timezone.utc)
    hours = requested_first_hours(start, at, tz_name)
    due = at + timedelta(hours=hours)
    local = due.astimezone(ZoneInfo(DEFAULT_TZ))
    if after_hours(local):
        morning = local.replace(hour=BROADCAST_HOUR, minute=0, second=0, microsecond=0)
        if morning < local:
            morning += timedelta(days=1)
        morning = morning.astimezone(timezone.utc)
        if not start or morning <= start - MORNING_MARGIN:
            return {"due": morning, "hours": hours, "morning": True}
    return {"due": due, "hours": hours, "morning": False}


def hours_span(hours: list[float]) -> str:
    """"3 hours" for one wait, "3 to 24 hours" for several bookings that wait differently."""
    low, high = min(hours), max(hours)
    return hours_text(low) if low == high else f"{hours_text(low).split()[0] if low >= 1 else hours_text(low)} to {hours_text(high)}"


def requested_first_rule() -> str:
    """The waits in a line, for a hint: "1 hour the same day, 3 hours the next day, 6 hours 2-3 days ahead, ..."."""
    steps = settings.REQUESTED_FIRST_STEPS
    parts = []
    for n, (days, hours) in enumerate(steps):
        until = steps[n + 1][0] - 1 if n + 1 < len(steps) else None
        when = ("the same day" if days == until == 0 else "the next day" if days == until == 1 else
                f"{days} or more days ahead" if until is None else f"{days} days ahead" if days == until else f"{days}–{until} days ahead")
        parts.append(f"{hours_text(hours)} {when}")
    return ", ".join(parts)


TIME_STEP_MINUTES = 5  # the time dropdowns (Boostlingo's own "Select time" steps by 15; IRCO books on 5-minute marks)
OTHER_TIME = "other"    # the dropdown entry that reveals a free time box
MAX_BOOKINGS = 40      # bookings in one go (the first plus extra rows)
US_COUNTRY_ID = 185
DEFAULT_TZ = "America/Los_Angeles"
COMMON_TIMEZONES = ["America/Los_Angeles", "America/Denver", "America/Phoenix", "America/Chicago",
                    "America/New_York", "America/Anchorage", "Pacific/Honolulu"]
AUTOMATION = [("", "Use System Settings"), ("off", "Off"), ("on", "On")]
CUSTOM_FORMAT = 3     # fieldFormatTypeId of an account's own questions (saved as fieldData)
TEXTAREA_TYPE = 2     # fieldTypeId
DROPDOWN_TYPE = 5     # fieldTypeId of a one-answer list: Boostlingo keeps its answer as one option id, and a list
                      # sent for it is dropped without an error (the question then shows as unanswered)
# Built-in form fields that are shown inside "Options & Notes", in the account form's order
OPTIONS_SECTION = {"description", "notes for pm", "number of interpreters"}
# Consumer detail inputs (form name -> ConsumerModel key), as Boostlingo's consumer block lists them
NAME_MAX = 45  # Boostlingo's consumer firstName/lastName columns; longer values make it answer HTTP 500
MIN_MINUTES = 60  # IRCO's minimum booking; shorter ones get a warning on the page
BROADCAST_HOUR = settings.BROADCAST_HOUR  # "later" broadcasts default to this hour next morning
SIMULTANEOUS_SOLO_MINUTES = 90  # longer simultaneous work takes two interpreters, as two appointments
CONSUMER_INPUTS = [("c_first", "firstName"), ("c_last", "lastName"), ("c_email", "email"), ("c_phone", "phone"),
                   ("c_dob", "birthDate"), ("c_mobile", "mobilePhone"), ("c_mrn", "mrn"), ("c_pmi", "pmi"),
                   ("c_employer", "employer"), ("c_incident", "incidentDate")]
# Which named rules each conditional part of the form depends on (documentation; the template uses the names)
RULES = ("onsite", "scheduled_call", "place_picked", "start_other", "end_other", "recurring", "rec_daily", "rec_weekly", "rec_monthly", "rec_count", "rec_until",
         "rec_month_day", "rec_month_the", "rec_daily_every", "priority_special", "interpreter_special",
         "consumer_chosen", "acct_override", "int_override", "has_sub_types")


def _int(value, default=None):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _float(value):
    try:
        return float(str(value).strip().replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return None


def _ints(values) -> list[int]:
    return [i for i in (_int(v) for v in values) if i is not None]


def _str(value) -> str:
    return (value or "").strip()


def _label(item: dict) -> str:
    return _str(item.get("displayName") or item.get("name") or item.get("englishName") or item.get("code"))


# The names other modules use for three of the helpers above: a number from form text (or the default), text
# trimmed, and what a Boostlingo list item is called.
to_int, to_str, label_of = _int, _str, _label


def _by_id(dicts: dict, key: str) -> dict:
    return {i.get("id"): i for i in dicts.get(key) or [] if isinstance(i, dict) and i.get("id") is not None}


def _options(items, enabled_only=True) -> list[tuple[int, str]]:
    rows = [(i["id"], _label(i)) for i in items if isinstance(i, dict) and i.get("id") is not None
            and (not enabled_only or i.get("enabled", True))]
    return sorted(rows, key=lambda r: r[1].lower())


def _zone(name: str):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return None


def _hhmm(value: str) -> timedelta | None:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", _str(value))
    if not m:
        return None
    return timedelta(hours=int(m.group(1)), minutes=int(m.group(2)))


def _date(value: str) -> date | None:
    try:
        return datetime.strptime(_str(value), "%Y-%m-%d").date() if _str(value) else None
    except ValueError:
        return None


def _iso_duration(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if not minutes:
        return "PT0S"
    h, m = divmod(minutes, 60)
    return "PT" + (f"{h}H" if h else "") + (f"{m}M" if m else "")


def _local_dt(text: str, tz_name: str):
    """A datetime-local value ("2026-11-17T08:00") in the named zone, or None."""
    try:
        naive = datetime.strptime((text or "").strip()[:16], "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    try:
        return naive.replace(tzinfo=ZoneInfo(tz_name or DEFAULT_TZ))
    except (ZoneInfoNotFoundError, ValueError):
        return naive.replace(tzinfo=ZoneInfo(DEFAULT_TZ))


local_datetime = _local_dt   # the name other modules use


def after_hours(now: datetime | None = None) -> bool:
    """Whether it is evening or night by IRCO's clock (Pacific): from settings.BROADCAST_EVENING_HOUR (6 PM) until
    BROADCAST_HOUR (8 AM). A broadcast then starts out set for later, the next morning, rather than right away."""
    hour = (now or datetime.now(ZoneInfo(DEFAULT_TZ))).hour
    return hour >= settings.BROADCAST_EVENING_HOUR or hour < BROADCAST_HOUR


def next_morning(tz_name: str, hour: int | None = None) -> str:
    """The next BROADCAST_HOUR o'clock in the zone (today if still ahead, else tomorrow), as a datetime-local value."""
    hour = BROADCAST_HOUR if hour is None else hour
    try:
        tz = ZoneInfo(tz_name or DEFAULT_TZ)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo(DEFAULT_TZ)
    now = datetime.now(tz)
    at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if at <= now + timedelta(minutes=1):
        at += timedelta(days=1)
    return at.strftime("%Y-%m-%dT%H:%M")


def fit_names(first: str, last: str) -> tuple[str, str, str]:
    """(first, last, note) within Boostlingo's 45-character limit for each. A combined name like
    "Maria Lopez and Jose Lopez" that's too long for First name alone moves its tail into Last name at
    a word break when Last name is empty, so it still reads as one name; what can't fit is reported."""
    first, last = first.strip(), last.strip()
    note = ""
    if len(first) > NAME_MAX and not last:
        cut = -1
        for sep in (" and ", " & ", ", ", "; "):  # between two people first, keeping the joiner with the head
            at = first.rfind(sep, 1, NAME_MAX + 1 - len(sep.rstrip()))
            if at > 0 and len(first[at + len(sep):]) <= NAME_MAX:
                cut = at + len(sep) - 1
                break
        if cut < 0:
            cut = first.rfind(" ", 1, NAME_MAX + 1)
        if cut > 0:
            first, last = first[:cut].rstrip(" ,;"), first[cut + 1:].strip()
            note = f"The consumer name is over {NAME_MAX} characters (Boostlingo's limit for First name), so its tail went into Last name."
    if len(first) > NAME_MAX or len(last) > NAME_MAX:
        note = f"Consumer names must be {NAME_MAX} characters or fewer each (Boostlingo's limit); shorten them, e.g. first names only."
    return first, last, note


def _human_duration(delta: timedelta) -> str:
    h, m = divmod(int(delta.total_seconds() // 60), 60)
    return " ".join(p for p in [f"{h} h" if h else "", f"{m} min" if m else ""] if p) or "0 min"


def _person(c: dict) -> str:
    return " ".join(p for p in [_str(c.get("firstName")), _str(c.get("lastName"))] if p) or _str(c.get("name"))


def _dates(*texts) -> list[date]:
    """Dates from comma, space or semicolon separated YYYY-MM-DD text, unique and in order."""
    out: list[date] = []
    for text in texts:
        for part in re.split(r"[,;\s]+", _str(text)):
            d = _date(part)
            if d and d not in out:
                out.append(d)
    return sorted(out)


def _dates_text(days: list[date]) -> str:
    return ",".join(d.isoformat() for d in days)


def _time_options() -> list[tuple[str, str]]:
    """Every TIME_STEP_MINUTES of the day as ("HH:MM", "9:05 PM")."""
    out = []
    for minutes in range(0, 24 * 60, TIME_STEP_MINUTES):
        h, m = divmod(minutes, 60)
        label = f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"
        out.append((f"{h:02d}:{m:02d}", label))
    return out


TIME_OPTIONS = _time_options()
TIME_VALUES = {t for t, _ in TIME_OPTIONS}


def _time_field(v, name: str) -> tuple[str, str, str]:
    """A time from its dropdown (HH:MM or "other") and free box: (HH:MM used, dropdown value, free box value)."""
    picked, custom = _str(v.get(name)), _str(v.get(f"{name}_custom"))
    if picked == OTHER_TIME:
        return custom, OTHER_TIME, custom
    if picked in TIME_VALUES:
        return picked, picked, ""
    if _hhmm(picked) is not None:  # a time from an older link or the no-script page
        return (picked, picked, "") if picked in TIME_VALUES else (picked, OTHER_TIME, picked)
    return "", "", ""


TRAVEL_NEGATIVE = re.compile(r"\b(no|not|never|don't|dont|doesn't|doesnt|does not|do not|without|waived|n/a)\b[^.;\n]*\btravel|\btravel[^.;\n]*(\b(not|no|none|n/a|waived)\b|\$0\b|\b0\.00\b)", re.IGNORECASE)


def travel_policy(notes: str) -> dict:
    """Whether an account bills travel, read from its notes. IRCO's rule: travel is checked and billed only
    when the account's notes mention travel in a way that doesn't say no. Returns {"status": "allowed" |
    "not allowed" | "not mentioned", "evidence": the note line}."""
    lines = [l.strip(" -*\t") for l in re.split(r"[\n;]+|(?<=[.!?])\s+", notes or "") if "travel" in l.lower()]
    if not lines:
        return {"status": "not mentioned", "evidence": ""}
    positive = [l for l in lines if not TRAVEL_NEGATIVE.search(l)]
    if positive:
        return {"status": "allowed", "evidence": positive[0]}
    return {"status": "not allowed", "evidence": lines[0]}


def _phone(value) -> tuple[str | None, bool]:
    """Boostlingo stores phone numbers as +1 and ten digits. ("503-555-0199" -> "+15035550199", True);
    (None, True) for nothing; (the text as typed, False) when it can't be made into one."""
    raw = _str(value)
    digits = re.sub("[^0-9]", "", raw)
    if not digits:
        return None, True
    if len(digits) == 10:
        return "+1" + digits, True
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits, True
    if raw.startswith("+") and 8 <= len(digits) <= 15:  # another country, already with its code
        return "+" + digits, True
    return raw, False


FIXED_TARGETS = {
    "communication type": "input[name=comm]",
    "language pair": "[data-attn=lang_to]",
    "service delivery": "#service_type",
    "requestor": "#requester",
    "date and start time": "[data-attn=dates]",
    "location": "[data-attn=place]",
    "consumer first name": "#c_first",
    "number of appointments": "#rec_count",
    "recurrence end date": "#rec_until",
    "account rate": "#acct_rate",
    "interpreter rate": "#int_rate",
    "description": "#description",
    "notes for pm": "#notes",
    "number of interpreters": "#interpreters",
}


def missing_targets(missing: list[str], options_fields: list[dict]) -> dict[str, str]:
    """A CSS selector for each "still needed" item, so the page can jump to the field."""
    by_label = {f["label"].lower(): f for f in options_fields if f.get("label")}
    out: dict[str, str] = {}
    for item in missing:
        key = item.lower()
        head = key.split(":")[0].strip()
        target = FIXED_TARGETS.get(head) or FIXED_TARGETS.get(key)
        if not target and head.startswith("consumer primary"):
            target = "#c_phone"
        elif not target and head.startswith("consumer mobile"):
            target = "#c_mobile"
        elif not target and head.startswith("row "):
            n = re.search(r"row (\d+)", head)
            target = f"#booking_rows .booking-row:nth-child({int(n.group(1)) - 1})" if n else "#booking_rows"
        elif not target and head.startswith("invite list row"):
            n = re.search(r"row (\d+)", head)
            target = f"#invite_rows .invite-row:nth-child({int(n.group(1))}) [name=inv_phone]" if n else "#invite_rows"
        elif not target and head in by_label:
            f = by_label[head]
            target = f"[name={f['name']}]" if f.get("kind") != "builtin" else FIXED_TARGETS.get(f["name"], "#" + f["name"])
        out[item] = target or "#missing"
    return out


def _choice(value, allowed, default):
    value = _str(value)
    return value if value in allowed else default


def account_picker(client: Boostlingo, args) -> dict:
    """Step one: choose the account (the real form's "Select Account" box)."""
    term = _str(args.get("acct_q"))
    matches = client.find_client_companies(term, limit=20) if term else []
    return {"pick": True, "acct_q": term,
            "accounts": [{"id": a.get("id"), "name": _label(a), "disabled": bool(a.get("disabled")),
                          "timezone": a.get("timezone") or ""} for a in matches]}


def place_candidates(client: Boostlingo, places: Places, text: str, account_id: int, onsite: bool) -> list[dict]:
    """Suggestions for what was typed: the account's saved locations first (onsite only), then real places.
    Each is {key, label, detail}; the key is what the form keeps once one is picked."""
    out: list[dict] = []
    if onsite and text:
        saved = client.find_saved_locations(text, limit=12)
        saved.sort(key=lambda s: (s.get("companyAccountId") != account_id, _label(s).lower()))
        for s in saved:
            if not s.get("id"):
                continue
            loc = s.get("location") or {}
            detail = _str(loc.get("displayName") or loc.get("name"))
            if s.get("companyAccountId") != account_id:
                detail += f" ({_str(s.get('companyAccountName'))})"
            out.append({"key": f"saved:{s['id']}", "label": _label(s), "detail": detail, "saved": True})
    try:
        out += [dict(p, saved=False) for p in places.suggest(text)]
    except PlacesError as exc:
        out.append({"key": "", "label": "", "detail": str(exc), "saved": False, "error": True})
    return out


def build(client: Boostlingo, places: Places, args) -> dict:
    """Everything the template needs for the form, the preview and the payload, from the query string."""
    account_id = _int(args.get("account"))
    if account_id is None:
        return account_picker(client, args)
    _ = places  # used by the location step below

    # The same reads the real form does when an account is picked, in parallel.
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {
            "dicts": pool.submit(client.dictionaries),
            "defaults": pool.submit(client.new_appointment_defaults),
            "cc": pool.submit(client.client_company, account_id),
            "form": pool.submit(client.account_form, account_id),
            "requesters": pool.submit(client.requesters, account_id),
            "policy1": pool.submit(client.list_policy, 1),
            "policy2": pool.submit(client.list_policy, 2),
            "timezones": pool.submit(client.timezones),
            "notes": pool.submit(client.account_notes, account_id),
        }
        got = {k: f.result() for k, f in futures.items()}
    dicts, defaults, cc, form = got["dicts"], got["defaults"], got["cc"], got["form"]
    if not cc:
        raise BoostlingoError(f"Boostlingo has no client account with id {account_id}.")

    fields = [f for f in form.get("fields") or [] if isinstance(f, dict)]
    builtin = {_str(f.get("label")).lower(): f for f in fields if f.get("fieldFormatTypeId") != CUSTOM_FORMAT}

    def shown(label: str) -> bool:
        return label in builtin

    def required(label: str) -> bool:
        return bool((builtin.get(label) or {}).get("required"))

    v = args  # the form's current values
    missing: list[str] = []
    notes: list[str] = []
    rules: dict[str, bool] = {}

    # --- Communication type -------------------------------------------------------------
    translation_types = _by_id(dicts, "translationTypes")
    allowed_tt = got["policy2"].get(account_id)
    if allowed_tt is None:  # no list policy: everything the account's role access allows
        allowed_tt = []
        for key, _, ids in COMM_GROUPS:
            if cc.get(ROLE_FLAG.get(key, ""), True):
                allowed_tt += [i for i in ids if (translation_types.get(i) or {}).get("enabled", True)]
    allowed_tt = set(allowed_tt)
    comm_options = [(key, label) for key, label, ids in COMM_GROUPS if allowed_tt & set(ids)]
    comm = _choice(v.get("comm"), {k for k, _ in comm_options}, "")
    onsite_options = [(i, _label(translation_types[i])) for i in ONSITE_TYPES if i in allowed_tt and i in translation_types]
    onsite_type = _int(v.get("onsite_type"))
    if onsite_type not in {i for i, _ in onsite_options}:
        onsite_type = onsite_options[0][0] if onsite_options else 1
    translation_type_id = None
    if comm == "onsite":
        translation_type_id = onsite_type
    elif comm:
        ids = next(ids for key, _, ids in COMM_GROUPS if key == comm)
        translation_type_id = next((i for i in ids if i in allowed_tt), ids[0])
    if not comm:
        missing.append("Communication type")
    communication = COMMUNICATION.get((translation_types.get(translation_type_id) or {}).get("communicationType"), "onsite")
    rules["onsite"] = comm == "onsite"
    rules["scheduled_call"] = comm in SCHEDULED_CALLS

    # --- Invite list (scheduled calls only) ----------------------------------------------
    invitees = []
    names, emails, phones = v.getlist("inv_name"), v.getlist("inv_email"), v.getlist("inv_phone")
    for i in range(max(len(names), len(emails), len(phones), INVITE_ROWS)):
        row = {"name": _str(names[i] if i < len(names) else ""), "email": _str(emails[i] if i < len(emails) else ""),
               "phone": _str(phones[i] if i < len(phones) else "")}
        invitees.append(row)
    invite_payload = []
    if rules["scheduled_call"]:
        for i, r in enumerate(invitees, start=1):
            if not any(r.values()):
                continue
            phone, ok = _phone(r["phone"])
            if not ok:
                missing.append(f"Invite list row {i}: phone must be a 10-digit US number, e.g. 503-555-0199")
            invite_payload.append({"id": None, "name": r["name"] or None, "email": r["email"] or None, "phone": phone,
                                   "attended": False, "invitedDate": None})

    # --- Language -----------------------------------------------------------------------
    languages = _options(dicts.get("languages") or [])
    language_ids = {i for i, _ in languages}
    lang_from = _int(v.get("lang_from"), cc.get("nativeLanguageId") or 9)
    lang_to = _int(v.get("lang_to"))
    if lang_from not in language_ids:
        lang_from = None
    if lang_to not in language_ids:
        lang_to = None
    if not lang_from or not lang_to:
        missing.append("Language pair")
    genders = _options(dicts.get("genderPreferences") or [])
    gender = _int(v.get("gender"), 5)
    if gender not in {i for i, _ in genders}:
        gender = 5

    # --- Client & Account ---------------------------------------------------------------
    appointment_types = [(i, n) for i, n in _options(dicts.get("appointmentTypes") or []) if i not in HIDDEN_APPOINTMENT_TYPES]
    appointment_type = _int(v.get("appointment_type"), 1)
    if appointment_type not in {i for i, _ in appointment_types}:
        appointment_type = appointment_types[0][0] if appointment_types else 1
    requesters = sorted(({"id": r.get("id"), "name": _label(r) or _str(r.get("email")), "email": _str(r.get("email"))}
                         for r in got["requesters"] if r.get("id") and not r.get("disabled")),
                        key=lambda r: r["name"].lower())
    requester_id = _int(v.get("requester"))
    requester = next((r for r in requesters if r["id"] == requester_id), None)
    if not requester:
        requester_id = None  # not required (Boostlingo saves without one); the preview warns instead

    service_types_all = _by_id(dicts, "serviceTypes")
    allowed_st = got["policy1"].get(account_id)
    if allowed_st is None:
        allowed_st = [i for i, s in service_types_all.items() if s.get("enabled")]
    if cc.get("defaultServiceTypeId") and cc["defaultServiceTypeId"] not in allowed_st:
        allowed_st = list(allowed_st) + [cc["defaultServiceTypeId"]]
    service_types = sorted(((i, _label(service_types_all[i])) for i in allowed_st if i in service_types_all),
                           key=lambda r: r[1].lower())
    service_type = _int(v.get("service_type"), cc.get("defaultServiceTypeId"))
    if service_type not in {i for i, _ in service_types}:
        service_type = None
        missing.append("Service delivery")
    sub_types = _options([s for s in dicts.get("serviceSubTypes") or [] if s.get("serviceTypeId") == service_type])
    sub_type = _int(v.get("sub_type"))
    if sub_type not in {i for i, _ in sub_types}:
        sub_type = None
    rules["has_sub_types"] = bool(sub_types)

    priorities = _options(dicts.get("priorities") or [])
    priority_ids = {i for i, _ in priorities}
    priority = _int(v.get("priority"), 1)
    interpreter_priority = _int(v.get("interpreter_priority"), 1)
    priority = priority if priority in priority_ids else 1
    interpreter_priority = interpreter_priority if interpreter_priority in priority_ids else 1
    special_priority = _str(v.get("special_priority"))
    interpreter_special = _str(v.get("interpreter_special"))
    rules["priority_special"] = priority == 4
    rules["interpreter_special"] = interpreter_priority == 4
    subject = _str(v.get("subject"))
    record_id = _str(v.get("record_id"))

    # --- Consumer: pick a type first, then the details (search fills them) ------------------
    consumer_types = _options(dicts.get("consumerTypes") or [], enabled_only=False)
    person = next((i for i, n in consumer_types if n.lower() == DEFAULT_CONSUMER_TYPE.lower()), None)
    consumer_type = _int(v.get("consumer_type")) if "consumer_type" in v else person  # "Person" unless chosen otherwise
    if consumer_type not in {i for i, _ in consumer_types}:
        consumer_type = None
    rules["consumer_chosen"] = bool(consumer_type)
    consumer_q = _str(v.get("consumer_q"))
    consumer_id = _int(v.get("consumer"))
    consumer_matches: list[dict] = []
    consumer = None
    consumer_details = {name: _str(v.get(name)) for name, _ in CONSUMER_INPUTS}
    consumer_fill: dict[str, str] = {}
    consumer_payload = None
    if shown("consumer information") and consumer_type:
        if consumer_q:
            try:
                consumer_matches = client.find_consumers(account_id, consumer_q, limit=25)
            except BoostlingoError:
                notes.append("Boostlingo refused the consumer search; try a longer name.")
        if consumer_id:
            consumer = next((c for c in consumer_matches if c.get("id") == consumer_id), None) or client.consumer(consumer_id)
            if consumer and consumer.get("companyAccountId") not in (None, account_id):
                consumer = None
            if not consumer:
                consumer_id = None
        if consumer:  # what the page fills the detail boxes with when this consumer is chosen
            for name, key in CONSUMER_INPUTS:
                value = consumer.get(key)
                if key in ("birthDate", "incidentDate") and value:
                    value = str(value)[:10]
                consumer_fill[name] = _str(str(value)) if value not in (None, "") else ""
            if not any(consumer_details.values()):  # nothing typed yet: use the record's details
                consumer_details = {k: consumer_fill.get(k, "") for k, _ in CONSUMER_INPUTS}
        # "Can Contact?" is on unless the scheduler unticked it (the page script then sends "0"): interpreters
        # make the reminder call, and "do not contact" on the consumer confuses them. A chosen consumer's
        # record does not untick it; most records say no only because this box used to start unticked.
        can_contact = _str(v.get("c_can_contact")) != "0"
        phone, phone_ok = _phone(consumer_details["c_phone"])
        mobile, mobile_ok = _phone(consumer_details["c_mobile"])
        if not phone_ok:
            missing.append("Consumer primary number: use a 10-digit US number, e.g. 503-555-0199")
        if not mobile_ok:
            missing.append("Consumer mobile number: use a 10-digit US number, e.g. 503-555-0199")
        c_first, c_last, name_note = fit_names(consumer_details["c_first"], consumer_details["c_last"])
        if name_note and (len(c_first) > NAME_MAX or len(c_last) > NAME_MAX):
            missing.append(name_note)
        elif name_note:
            notes.append(name_note)
        if consumer_details["c_first"]:
            consumer_payload = {
                "id": consumer_id or 0, "companyAccountId": account_id, "consumerTypeId": consumer_type, "isPublic": False,
                "firstName": c_first, "lastName": c_last or None,
                "email": consumer_details["c_email"] or None, "phone": phone,
                "mobilePhone": mobile, "mrn": consumer_details["c_mrn"] or None,
                "pmi": consumer_details["c_pmi"] or None, "employer": consumer_details["c_employer"] or None,
                "birthDate": f"{consumer_details['c_dob']}T00:00:00Z" if _date(consumer_details["c_dob"]) else None,
                "incidentDate": f"{consumer_details['c_incident']}T00:00:00Z" if _date(consumer_details["c_incident"]) else None,
                "canContact": can_contact, "genderId": consumer.get("genderId") if consumer else None,
            }
        else:
            missing.append("Consumer first name")
    else:
        can_contact = False
    consumer_options = [(c["id"], _person(c) + (f" · MRN {c['mrn']}" if c.get("mrn") else ""))
                        for c in consumer_matches if c.get("id")]
    if consumer and consumer_id not in {i for i, _ in consumer_options}:
        consumer_options.insert(0, (consumer_id, _person(consumer)))

    # --- Date & time --------------------------------------------------------------------
    tz_name = _str(v.get("tz")) or cc.get("timezone") or DEFAULT_TZ
    tz = _zone(tz_name) or _zone(DEFAULT_TZ)
    tz_list = sorted({t.get("ianaTimezone") for t in got["timezones"] if t.get("ianaTimezone")})
    common = [z for z in COMMON_TIMEZONES if z in tz_list or _zone(z)]
    if tz_name not in common:
        common.insert(0, tz_name)
    def span(day, start_td, end_td, duration, prefer_end=True):
        """Start and end as aware datetimes from a day, start, optional end and duration. With prefer_end the
        end time wins and the duration follows; otherwise the duration wins and the end time follows."""
        if not day or start_td is None:
            return None, None, duration
        midnight = datetime(day.year, day.month, day.day, tzinfo=tz)
        start = midnight + start_td
        if prefer_end and end_td is not None and end_td > start_td:
            return start, midnight + end_td, midnight + end_td - start
        return start, start + duration, duration  # "Duration auto-fills the end time"

    def hhmm_text(delta):
        return f"{int(delta.total_seconds() // 3600):02d}:{int(delta.total_seconds() // 60) % 60:02d}"

    days = _dates(v.get("dates"), v.get("date"))  # one or more dates; "date" is the old single-date name
    day = days[0] if days else None
    start_text, start_sel, start_custom = _time_field(v, "start")
    end_text, end_sel, end_custom = _time_field(v, "end")
    duration_text = _str(v.get("duration")) or "02:00"
    duration = _hhmm(duration_text) or timedelta(hours=2)
    time_mode = _choice(v.get("time_mode"), {"end", "duration"}, "duration")  # which one was edited last
    start_td, end_td = _hhmm(start_text), _hhmm(end_text)
    if time_mode == "end" and (end_td is None or start_td is None or end_td <= start_td):
        time_mode = "duration"  # no usable end time: the duration decides
    start, end, duration = span(day, start_td, end_td, duration, prefer_end=(time_mode == "end"))
    if not start:
        missing.append("Date and start time")
    if end:  # keep the end dropdown and its free box in step with what was computed
        end_text = end.strftime("%H:%M")
        end_sel, end_custom = (end_text, "") if end_text in TIME_VALUES else (OTHER_TIME, end_text)
    duration_text = hhmm_text(duration)
    rules["start_other"] = start_sel == OTHER_TIME
    rules["end_other"] = end_sel == OTHER_TIME

    # Copies: identical appointments for each date of a block (e.g. one per interpreter for the same session)
    copies = max(1, min(_int(v.get("copies"), 1) or 1, MAX_BOOKINGS))

    # More bookings: rows that differ from the first only in dates, time or language (blank = same as the first).
    # Each row, like the first block, can carry several dates: one appointment per date.
    extra_rows = []
    raw = zip_longest(v.getlist("b_dates"), v.getlist("b_start"), v.getlist("b_end"), v.getlist("b_duration"),
                      v.getlist("b_lang_to"), v.getlist("b_copies"), fillvalue="")
    for r_dates, r_start, r_end, r_duration, r_lang, r_copies in list(raw)[:MAX_BOOKINGS - 1]:
        r_days = _dates(r_dates)
        r = {"dates": _dates_text(r_days), "start": _str(r_start), "end": _str(r_end), "duration": _str(r_duration),
             "lang_to": _int(r_lang) if _int(r_lang) in language_ids else None,
             "copies": max(1, min(_int(r_copies, 1) or 1, MAX_BOOKINGS))}
        if not any([r_days, r["start"], r["end"], r["duration"], r["lang_to"], _str(r_copies) not in ("", "1")]):
            continue
        r["days"] = r_days or days
        r_start_td = _hhmm(r["start"]) if r["start"] else start_td
        r_end_td = _hhmm(r["end"]) if r["end"] else None
        r_duration = _hhmm(r["duration"]) if r["duration"] else duration
        r["spans"] = [span(d, r_start_td, r_end_td, r_duration or duration) for d in r["days"]] or [span(None, None, None, duration)]
        r["lang_to_used"] = r["lang_to"] or lang_to
        extra_rows.append(r)
    for n, r in enumerate(extra_rows, start=2):
        if not r["days"] or r["spans"][0][0] is None:
            missing.append(f"Row {n}: dates and start time")
        if not r["lang_to_used"]:
            missing.append(f"Row {n}: language")

    # Recurrence: One Time, or Daily / Weekly / Monthly with Boostlingo's settings
    recurrences = _options(dicts.get("recurrences") or [])
    recurrence = _int(v.get("recurrence"), ONE_TIME)
    if recurrence not in {i for i, _ in recurrences}:
        recurrence = ONE_TIME
    kind = RECURRENCE_KIND.get(recurrence)
    rules["recurring"] = kind is not None
    for k in ("daily", "weekly", "monthly"):
        rules[f"rec_{k}"] = kind == k
    rec_restrict = _choice(v.get("rec_restrict"), {"count", "until"}, "count")
    rules["rec_count"] = rules["recurring"] and rec_restrict == "count"
    rules["rec_until"] = rules["recurring"] and rec_restrict == "until"
    rec_count = _int(v.get("rec_count"))
    rec_until = _date(v.get("rec_until"))
    rec_every = max(1, min(_int(v.get("rec_every"), 1) or 1, 99))
    start_day_flag = [1, 2, 4, 8, 16, 32, 64][(day.weekday() + 1) % 7] if day else 0  # Monday=0 -> Sunday-first flags
    rec_days = [d for d in _ints(v.getlist("rec_days")) if d in {f for f, _ in WEEKDAYS}] or ([start_day_flag] if start_day_flag else [])
    rec_month_mode = _choice(v.get("rec_month_mode"), {"day", "the"}, "day")
    rules["rec_month_day"] = rules["rec_monthly"] and rec_month_mode == "day"
    rules["rec_month_the"] = rules["rec_monthly"] and rec_month_mode == "the"
    rec_day_of_month = max(1, min(_int(v.get("rec_day_of_month"), day.day if day else 1) or 1, 31))
    rec_week_of_month = _int(v.get("rec_week_of_month"), 1)
    if rec_week_of_month not in {i for i, _ in WEEKS_OF_MONTH}:
        rec_week_of_month = 1
    rec_weekday = _int(v.get("rec_weekday"), start_day_flag or 1)
    if rec_weekday not in {f for f, _ in WEEKDAYS}:
        rec_weekday = start_day_flag or 1
    rec_daily_mode = _choice(v.get("rec_daily_mode"), {"every", "weekdays"}, "every")
    rules["rec_daily_every"] = rules["rec_daily"] and rec_daily_mode == "every"
    recurrence_settings = None
    recurrence_text = dict(recurrences).get(recurrence, "One Time")
    if kind:
        if rec_restrict == "count" and not rec_count:
            missing.append("Number of appointments")
        if rec_restrict == "until" and not rec_until:
            missing.append("Recurrence end date")
        days_of_week = 0
        if kind == "weekly":
            days_of_week = sum(rec_days)
            recurrence_text = f"Weekly, every {rec_every} week{'s' if rec_every != 1 else ''} on " + \
                ", ".join(n[:3] for f, n in WEEKDAYS if f in rec_days)
        elif kind == "daily":
            days_of_week = WEEKDAYS_MON_FRI if rec_daily_mode == "weekdays" else 0
            recurrence_text = "Every weekday (Mon–Fri)" if rec_daily_mode == "weekdays" else f"Every {rec_every} day{'s' if rec_every != 1 else ''}"
        else:
            if rec_month_mode == "the":
                days_of_week = rec_weekday
                recurrence_text = f"Monthly, the {dict(WEEKS_OF_MONTH)[rec_week_of_month].lower()} {dict(WEEKDAYS)[rec_weekday]}"
            else:
                recurrence_text = f"Monthly on day {rec_day_of_month}"
            if rec_every != 1:
                recurrence_text += f", every {rec_every} months"
        recurrence_text += f" · {rec_count} times" if rec_restrict == "count" and rec_count else (
            f" · until {rec_until:%b} {rec_until.day}, {rec_until.year}" if rec_restrict == "until" and rec_until else "")
        recurrence_settings = {
            "recurrenceId": recurrence,
            "recurrenceInterval": rec_every,
            "recurrenceUntil": f"{rec_until.isoformat()}T00:00:00Z" if rec_restrict == "until" and rec_until else None,
            "recurrenceAppointmentsNumber": rec_count if rec_restrict == "count" else None,
            "daysOfWeek": days_of_week,
            "dayOfMonth": rec_day_of_month if kind == "monthly" and rec_month_mode == "day" else None,
            "weekOfMonth": rec_week_of_month if kind == "monthly" and rec_month_mode == "the" else None,
        }

    # --- Location: type, then pick a saved location (onsite) or a real place; never free text -----
    place_q = _str(v.get("place_q"))                                   # what was typed
    place_key = next((k for k in reversed(v.getlist("place")) if _str(k)), "")  # the picked suggestion
    # The Suite/Room # box: the apartment, unit, suite, room or floor. It is saved as the address's second line
    # (addressLine2), which is where Boostlingo's own form puts it and the only place Boostlingo keeps it; the
    # location's "suite" property is never stored.
    suite = _str(v.get("suite"))
    save_location = bool(v.get("save_loc"))
    location = None
    where = ""
    candidates: list[dict] = []   # for the no-script page: suggestions to pick from
    if place_key.startswith("saved:") and rules["onsite"]:
        saved_id = _int(place_key[6:])
        s = client.saved_location(saved_id, [place_q, place_q.split(",")[0]]) if saved_id else None
        if s:
            loc = dict(s.get("location") or {})
            loc.update({"companyAccountLocationId": s.get("id"), "companyAccountLocationName": _label(s),
                        "zoneId": s.get("zoneId"), "suite": None, "isUsa": loc.get("countryId") in (None, US_COUNTRY_ID)})
            if suite:   # otherwise the saved location keeps the second line it was saved with
                loc["addressLine2"] = suite
            location = loc
            where = f"{_label(s)} — {_str(loc.get('displayName') or loc.get('name'))}"
    elif place_key and not place_key.startswith("saved:"):
        try:
            location = places.resolve(place_key)
        except PlacesError as exc:
            notes.append(str(exc))
        if location:
            if not suite:
                # A unit written into the address itself ("100 Example St Apt 12") is not part of the place on the
                # map, so picking the place would lose it: it goes into the box instead.
                suite = split_unit(place_q)[1]
                if suite:
                    notes.append(f"Apt/Suite/Room # set to “{suite}”, taken from the address as it was typed. Check it.")
            location = dict(location, addressLine2=suite or None)
            where = _str(location.get("displayName") or location.get("name"))
            if not location.get("placeId"):
                notes.append("Address matched by the US Census geocoder, so it has coordinates but no Google place id. "
                             "Add GOOGLE_MAPS_API_KEY to .env to look addresses up with Google Places, as Boostlingo does.")
    if not location:
        place_key = ""
        if place_q:
            missing.append("Location: pick one of the suggested addresses")
        elif rules["onsite"] or required("location"):
            missing.append("Location")
    if location and save_location and not location.get("companyAccountLocationId"):
        notes.append("“Save to Locations for Account” would also add this address to the account's saved locations (a separate save in Boostlingo).")
    rules["place_picked"] = location is not None
    loc_label = "Type or select saved location" if rules["onsite"] else "Type address or place"

    # --- Rates: standard / daily / override for the account and for interpreters -------------
    def rate_block(prefix: str) -> tuple[str, dict | None, str]:
        mode = _choice(v.get(f"{prefix}_rate_mode"), {m for m, _ in RATE_MODES}, "standard")
        block = {"mode": mode, "rate": _str(v.get(f"{prefix}_rate")), "unit": _int(v.get(f"{prefix}_rate_unit"), 1),
                 "rounding": _int(v.get(f"{prefix}_rounding"), 1), "direction": _int(v.get(f"{prefix}_direction")),
                 "minimum": _str(v.get(f"{prefix}_min"))}
        if block["unit"] not in {i for i, _ in RATE_UNITS}:
            block["unit"] = 1
        if block["rounding"] not in {i for i, _ in RATE_ROUNDING}:
            block["rounding"] = 1
        if block["direction"] not in {i for i, _ in RATE_DIRECTIONS}:
            block["direction"] = None
        override = None
        text = {"standard": "Standard", "daily": "Daily rate", "override": "Override"}[mode]
        if mode == "override":
            amount = _float(block["rate"])
            if amount is None:
                missing.append("Account rate" if prefix == "acct" else "Interpreter rate")
            override = {"id": 0, "rateAmount": amount or 0, "rateTimeUnitId": block["unit"], "rateRoundingRuleId": block["rounding"],
                        "rateRoundingDirectionId": block["direction"], "minimum": _float(block["minimum"]) or 0}
            if amount is not None:
                text = f"${amount:g}/{dict(RATE_UNITS)[block['unit']]}"
        return mode, override, text, block
    acct_mode, acct_override, acct_text, acct_rate = rate_block("acct")
    int_mode, int_override, int_text, int_rate = rate_block("int")
    rules["acct_override"] = acct_mode == "override"
    rules["int_override"] = int_mode == "override"
    acct_pay = _int(v.get("acct_pay_option"), 1)
    int_pay = _int(v.get("int_pay_option"), 1)
    acct_pay = acct_pay if acct_pay in {i for i, _ in PAY_OPTIONS} else 1
    int_pay = int_pay if int_pay in {i for i, _ in PAY_OPTIONS} else 1
    rate_settings = None
    if acct_mode != "standard" or int_mode != "standard" or rules["scheduled_call"]:
        rate_settings = {
            "id": 0,
            "clientRateInvoiceTypeId": RATE_TYPE_ID[acct_mode], "clientOverrideRateInvoice": acct_override,
            "interpreterRateInvoiceTypeId": RATE_TYPE_ID[int_mode], "interpreterOverrideRateInvoice": int_override,
            "scheduledCallClientPaymentOption": acct_pay if rules["scheduled_call"] else None,
            "scheduledCallInterpreterPaymentOption": int_pay if rules["scheduled_call"] else None,
        }
        if acct_mode != "standard" or int_mode != "standard":
            notes.append("Daily-rate and override rate type ids (2 and 3) are inferred from the spec, not yet confirmed against a real save.")

    # --- Options & notes ----------------------------------------------------------------
    auto = cc.get("autoBroadcastingSettings") or {}
    system_broadcast = bool(auto.get("autoBroadcastingEnabled"))
    system_confirm = bool(auto.get("autoConfirmEnabled"))
    auto_broadcast = _choice(v.get("auto_broadcast"), {"off", "on"}, "")
    auto_confirm = _choice(v.get("auto_confirm"), {"off", "on"}, "")
    # Broadcast after creating (invite the eligible interpreters once it is saved) is ticked unless the form says
    # otherwise. The page always says: a hidden 0 sits before the box, so an unticked box sends 0 and a ticked one 0
    # then 1. No value at all is a fresh form, a pasted request or a link, and those start ticked. A value that is
    # there but empty is off (the MCHD batch holds a group's later appointments back that way).
    said = v.getlist("broadcast")
    broadcast = _str(said[-1]) in ("1", "on", "true") if said else True
    requested = _str(v.get("requested"))  # ... or only the interpreter(s) the email asked for by name
    # ... as picked under the box: Boostlingo's interpreters by id ("123,456"), so a slip in the spelling doesn't matter
    requested_ids = interpreter_names.ids_text(interpreter_names.ids_of(v.get("requested_ids"))) if requested else ""
    # Interpreters the request says must not get it (a conflict of interest): left out of every broadcast of it, as
    # written and as picked under the box (appointments.writes.excluded_for)
    excluded = _str(v.get("excluded"))
    excluded_ids = interpreter_names.ids_text(interpreter_names.ids_of(v.get("excluded_ids"))) if excluded else ""
    # Right after saving, or later: in the evening and at night it starts out as later (the next morning)
    broadcast_when = _choice(v.get("broadcast_when"), {"now", "later"}, "later" if after_hours() else "now")
    broadcast_at = _str(v.get("broadcast_at"))  # local "YYYY-MM-DDTHH:MM" in the form's time zone
    broadcast_at_utc = None
    if broadcast_when == "later":
        at = _local_dt(broadcast_at, tz_name)
        if at and at > datetime.now(timezone.utc) + timedelta(minutes=1):
            broadcast_at_utc = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            if broadcast_at:
                notes.append(f"The broadcast time had passed, so it's set to the next {BROADCAST_HOUR}:00 AM.")
            broadcast_at = next_morning(tz_name)
            broadcast_at_utc = _local_dt(broadcast_at, tz_name).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    elif not broadcast_at:
        broadcast_at = next_morning(tz_name)
    description = _str(v.get("description"))
    pm_notes = _str(v.get("notes"))
    local_notes = _str(v.get("local_notes"))   # the scheduler's own notes (Intake's travel and billing lines): never in the payload
    interpreters = _int(v.get("interpreters"), 1) or 1
    interpreters = max(1, min(interpreters, 20))

    # Custom questions and the built-in options fields, in the account form's own order
    options_fields = []
    field_data = []
    for f in fields:
        label = _str(f.get("label"))
        key = label.lower()
        if f.get("fieldFormatTypeId") == CUSTOM_FORMAT and f.get("fieldId"):
            name = f"cf_{f['fieldId']}"
            opts = [(o.get("id"), _str(o.get("name") or o.get("value"))) for o in f.get("options") or [] if o.get("id") is not None]
            if opts:
                allowed = {i for i, _ in opts}
                picked = [i for i in _ints(v.getlist(name)) if i in allowed]
                if not picked and name not in v and "recorded" in key:  # "Will this meeting be recorded?" starts at No
                    picked = [i for i, n in opts if "not recorded" in n.lower() or n.lower().startswith("no")][:1]
                options_fields.append({"kind": "choices", "name": name, "label": label, "required": bool(f.get("required")),
                                       "options": opts, "value": picked, "description": _str(f.get("description"))})
                if picked:
                    one = f.get("fieldTypeId") == DROPDOWN_TYPE
                    field_data.append({"fieldId": f["fieldId"], "value": picked[0] if one else picked})
                elif f.get("required"):
                    missing.append(label)
            else:
                value = _str(v.get(name)) if name in v else (SCHEDULER_INITIALS if "scheduler" in key else "")
                phone = is_phone_question(label)
                valid = not (phone and value) or is_phone(value)
                kind = "phone" if phone else "textarea" if f.get("fieldTypeId") == TEXTAREA_TYPE else "text"
                options_fields.append({"kind": kind, "name": name,
                                       "label": label, "required": bool(f.get("required")), "value": value, "valid": valid,
                                       "description": _str(f.get("description")),
                                       "attn": phone or any(k in key for k in ATTENTION_FIELDS)})
                if value and valid:
                    field_data.append({"fieldId": f["fieldId"], "value": value})
                elif value:   # not sent: the question holds a phone number or nothing
                    missing.append(f"{label}: a phone number only, like {PHONE_EXAMPLE}")
                elif f.get("required"):
                    missing.append(label)
        elif key in OPTIONS_SECTION:
            options_fields.append({"kind": "builtin", "name": key, "label": label, "required": bool(f.get("required")),
                                   "description": _str(f.get("description")), "attn": any(k in key for k in ATTENTION_FIELDS)})
            current = {"description": description, "notes for pm": pm_notes, "number of interpreters": str(interpreters)}[key]
            if f.get("required") and not current:
                missing.append(label)

    # --- The payload Boostlingo's form would POST to /api/web/appointment/appointment-edit ---
    payload = dict(defaults)
    payload.update({
        "id": None,
        "appointmentTypeId": appointment_type,
        "clientCompanyId": account_id,
        "clientCompanyName": _label(cc),
        "clientAccountId": requester_id or None,  # the real form shows -1 for "Not specified" but posts null; -1 is refused
        "clientRequiredName": requester["name"] if requester else None,
        "languageFromId": lang_from or 0,
        "languageToId": lang_to or 0,
        "serviceTypeId": service_type or 0,
        "serviceSubTypeId": sub_type,
        "subject": subject or None,
        "description": description or None,
        "notes": pm_notes or None,
        "priorityId": priority,
        "specialPriority": special_priority or None if rules["priority_special"] else None,
        "interpreterPriorityId": interpreter_priority,
        "interpreterSpecialPriority": interpreter_special or None if rules["interpreter_special"] else None,
        "recordId": record_id or None,
        "translationTypeId": translation_type_id or 0,
        "isOnsiteOrThirdPartyInterpretation": communication == "onsite",
        "isOPIInterpretation": communication == "opi",
        "isVRIInterpretation": communication == "vri",
        "numberOfInterpreters": interpreters,
        "genderPreferenceId": gender,
        "autoBroadcastingEnabled": None if not auto_broadcast else auto_broadcast == "on",
        "autoConfirmEnabled": None if not auto_confirm else auto_confirm == "on",
        "timezone": tz_name,
        "startTime": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if start else defaults.get("startTime"),
        "endTime": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if end else defaults.get("endTime"),
        "duration": _iso_duration(duration),
        "recurrenceSettings": recurrence_settings,
        "location": location,
        "consumer": consumer_payload,
        "rateSettings": rate_settings,
        "invitees": invite_payload or None,
        "fieldData": field_data or None,
        "bookingChannel": 1,  # Web
    })

    # Every booking: the first, then each extra row with its own times and language
    lang_names = dict(languages)

    def booking(n, b_start, b_end, b_duration, b_lang_to):
        p = dict(payload)
        p.update({
            "languageToId": b_lang_to or 0,
            "startTime": b_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if b_start else defaults.get("startTime"),
            "endTime": b_end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if b_end else defaults.get("endTime"),
            "duration": _iso_duration(b_duration),
        })
        when = (f"{b_start.strftime('%a, %b')} {b_start.day}, {b_start.year} · {b_start.strftime('%I:%M %p').lstrip('0')} – "
                f"{b_end.strftime('%I:%M %p').lstrip('0')}") if b_start else "Date and time missing"
        minutes = int(b_duration.total_seconds() // 60)
        return {"n": n, "when": when, "language": lang_names.get(b_lang_to, "Language missing"),
                "duration": _human_duration(b_duration), "ok": bool(b_start and b_lang_to), "payload": p,
                "short": 0 < minutes < MIN_MINUTES and not is_scheduling_call(subject), "minutes": minutes, "start": b_start, "end": b_end}
    bookings = []         # one line per distinct booking, with how many copies it makes
    payloads = []         # every appointment to create, copies included
    payload_labels = []

    def add(b_start, b_end, b_duration, b_lang_to, n_copies):
        b = booking(len(bookings) + 1, b_start, b_end, b_duration, b_lang_to)
        b["copies"] = n_copies
        bookings.append(b)
        for i in range(n_copies):
            payloads.append(dict(b["payload"]))
            payload_labels.append(f"{b['when']} · {b['language']}" + (f" (copy {i + 1} of {n_copies})" if n_copies > 1 else ""))
    for d in days or [None]:  # the first block: one appointment per chosen date, times the copies
        b_start, b_end, b_duration = span(d, start_td, end_td, duration, prefer_end=(time_mode == "end"))
        add(b_start, b_end, b_duration, lang_to, copies)
    for r in extra_rows:
        for b_start, b_end, b_duration in r["spans"]:
            add(b_start, b_end, b_duration or duration, r["lang_to_used"], r["copies"])

    # IRCO books a minimum of an hour; anything shorter is almost always a slip
    warnings = [f"Under 1 hour: {b['when']} is booked for {b['duration']}. IRCO's minimum is 1 hour from the start time; "
                "extend the end time unless this is intended." for b in bookings if b["short"]]
    # Simultaneous over an hour and a half takes two interpreters, booked as two appointments (Copies), never as
    # Number of interpreters 2; the subject carries "(2 interpreters)" so the requester sees both numbers
    simultaneous = translation_type_id == 4 or "simultaneous" in subject.lower()
    for b in bookings:
        if simultaneous and b["minutes"] > SIMULTANEOUS_SOLO_MINUTES:
            if b["copies"] < 2:
                warnings.append(f"Simultaneous for {b['duration']} ({b['when']}): over 1.5 hours takes two interpreters. IRCO books one "
                                "appointment each: set Copies to 2, keep Number of interpreters at 1, and add \"(2 interpreters)\" to the subject.")
            elif "(2 interpreters)" not in subject.lower():
                warnings.append(f"Simultaneous for {b['duration']} as {b['copies']} copies: add \"(2 interpreters)\" to the subject so the "
                                "requester sees both appointment numbers.")
    if not requester_id:
        warnings.append("No requester selected. Boostlingo allows it, but a booking almost always has one; pick the requester "
                        "(Refresh the list if they were just added) unless this is one of the rare bookings without.")
    if interpreters != 1:
        warnings.append(f"Number of interpreters is {interpreters}. IRCO books one appointment per interpreter: set it to 1 and use Copies "
                        f"({interpreters}) instead, with \"({interpreters} interpreters)\" in the subject.")
    # The checks the scheduling team asked for after this month's slips (checks.py): AM/PM swaps, very long bookings,
    # MCHD's 1 hr 15 minimum, a link left on an onsite booking, a third-party virtual with no link, telephonic without
    # who calls whom. The form has its own wording for the short and simultaneous rules above, and blocks a missing address.
    own_rules = {"short", "simultaneous_solo", "onsite_no_address"}
    found: dict[str, list[str]] = {}
    for b in bookings:
        for issue in checks.check_booking(start=b["start"], end=b["end"], translation_type_id=translation_type_id, subject=subject,
                                          description=description, address="set" if location is not None else "",
                                          account=_label(cc), copies=b["copies"], simultaneous=simultaneous):
            if issue["code"] not in own_rules:
                found.setdefault(issue["text"], []).append(b["when"])
    for text_, whens in found.items():
        warnings.append(text_ if len(whens) == len(bookings) else f"{text_} ({'; '.join(whens)})")
    for issue in checks.check_details(subject=subject, description=description, notes=pm_notes, address=where, suite=suite, account=_label(cc),
                                      consumer=" ".join(p for p in (consumer_details["c_first"], consumer_details["c_last"]) if p),
                                      mode="onsite" if rules["onsite"] else communication, details_known=True):
        warnings.append(issue["text"])
    if checks.is_odds_account(_label(cc)):   # the one part of ODHS that needs the ODDS form (appointments.watches.odds_watch)
        notes.append("ODHS ODDS: this booking needs the ODDS form, which you email the interpreter. Saving it adds a watch that comes up "
                     "on Watches the business day before, with an email to the interpreter who confirmed.")
    # A requested interpreter: first (everyone else later) or only. The language decides unless the scheduler chose.
    requested_default = requested_mode_for(lang_names.get(lang_to, ""))
    requested_choice = _choice(v.get("requested_mode"), set(REQUESTED_MODES), "")
    requested_mode = requested_choice or requested_default
    names = checks.requested_names(subject)
    if names and broadcast and not requested:
        warnings.append(f"The subject requests {' or '.join(names)}, but the broadcast would go to every eligible interpreter at once. "
                        "Put the full name in Requested interpreter so they are invited first.")
    # What the subject and description should carry besides what was typed, offered as one fix under the phone box:
    # the requester's phone on the description's Requester line, and, for a telephonic appointment, who calls whom.
    phone_field = next((f for f in options_fields if f["kind"] == "phone" and f["value"] and f["valid"]), None)
    phone = phone_field["value"] if phone_field else ""
    fix_subject, fix_description, fix_note = subject, with_requester_phone(description, phone), ""
    if fix_description != description:
        fix_note = "The requester's phone is not in the description yet."
        warnings.append(f"The requester's phone ({phone}) is in {phone_field['label']} but not in the description. "
                        "Add it to the description's Requester line (the button under the phone box does it).")
    if checks.mode_of(translation_type_id) == "phone":
        with_line = with_call_line(fix_subject, fix_description, phone)
        if with_line != (fix_subject, fix_description):
            where = " and ".join(w for w, a, b in (("subject", fix_subject, with_line[0]), ("description", fix_description, with_line[1])) if a != b)
            fix_subject, fix_description = with_line
            fix_note = f"The {where} {'do' if ' and ' in where else 'does'} not say who calls whom yet."
            warnings.append(f"Telephonic: the {where} should say who calls whom. IRCO's line is “{CALL_LINE.format(phone=phone or '…')}”, unless the "
                            "requester asked for something else (the button under the phone box adds it).")
        elif not says_who_calls(subject, description) and not is_scheduling_call(subject):
            warnings.append(f"Telephonic: nothing says who calls whom. Fill in the requester's phone, then add “{CALL_LINE.format(phone='…')}” "
                            "to the subject and the description, unless the requester asked for something else.")
    fix_subject = "" if fix_subject == subject else fix_subject
    fix_description = "" if fix_description == description else fix_description

    # --- The preview summary, as Boostlingo lists it ---------------------------------------
    when = "—"
    if start:
        when = (f"{start.strftime('%a, %b')} {start.day}, {start.year} · "
                f"{start.strftime('%I:%M %p').lstrip('0')} – {end.strftime('%I:%M %p').lstrip('0')}")
    rates_text = f"Account: {acct_text} · Interpreter: {int_text}"
    if rules["scheduled_call"]:
        rates_text += f" · charged on {dict(PAY_OPTIONS)[acct_pay].lower()}, paid on {dict(PAY_OPTIONS)[int_pay].lower()}"
    summary = [
        ("Type", _label(translation_types.get(translation_type_id) or {}) or "—"),
        ("Language", f"{lang_names.get(lang_from, '—')} → {lang_names.get(lang_to, '—')}"),
        ("Customer", _label(cc)),
        ("Date", when),
        ("Duration", _human_duration(duration)),
        ("Priority", dict(priorities).get(priority, "—") + (f" ({special_priority})" if rules["priority_special"] and special_priority else "")),
        ("Requestor", requester["name"] if requester else "Not specified"),
        ("Appointment Type", dict(appointment_types).get(appointment_type, "—")),
        ("Service Type", dict(service_types).get(service_type, "—") + (f" · {dict(sub_types).get(sub_type)}" if sub_type else "")),
        ("Gender Preference", dict(genders).get(gender, "—")),
        ("Interpreters", str(interpreters)),
        ("Recurrence", recurrence_text),
        ("Where", (where + (f" · {suite}" if suite and location is not None else "")) or "—"),
        ("Consumer", (consumer_payload and _person(consumer_payload)) or "—"),
        ("Rates", rates_text),
    ]
    if rules["scheduled_call"]:
        summary.append(("Invitees", ", ".join(r["name"] or r["email"] or r["phone"] for r in invite_payload) or "None"))
    if len(payloads) > 1:
        summary.insert(0, ("Bookings", f"{len(payloads)} appointments" + (", some identical copies" if len(payloads) > len(bookings) else ", differing only in date, time or language")))
    # How long a requested interpreter has each booking before everyone else: by how far ahead it is from the broadcast
    first_at = datetime.strptime(broadcast_at_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if broadcast_at_utc else None
    rests = [rest_due(b["start"], first_at, tz_name) for b in bookings if b.get("start")] or [rest_due(None, first_at)]
    requested_hours = hours_span([r["hours"] for r in rests])
    held = f" (held to {BROADCAST_HOUR}:00 AM, since that falls at night)" if any(r["morning"] for r in rests) else ""
    # Nobody requested: a gender that is required narrows who is invited; one that is preferred is invited first
    gender_only, gender_first = GENDER_ONLY.get(gender, ""), GENDER_PREFERRED.get(gender, "")
    to_all = (f"first to {gender_first} interpreters, and to everyone else eligible {requested_hours} later{held}" if gender_first
              else f"to every eligible {gender_only + ' ' if gender_only else ''}interpreter except banned ones")
    broadcast_all = (f"{gender_first} interpreters first, and everyone else eligible {requested_hours} later" if gender_first
                     else f"all eligible {gender_only + ' ' if gender_only else ''}interpreters (banned ones skipped)")
    if broadcast:
        who = (to_all if not requested else f"only to {requested}" if requested_mode == "only"
               else f"first to {requested}, and to everyone else eligible {requested_hours} later{held}")
        when = f" at {_local_dt(broadcast_at, tz_name):%a, %b %d, %I:%M %p}".replace(" 0", " ") if broadcast_at_utc else " right after saving"
        summary.append(("After saving", f"Broadcast {who}{when}" + (f", never to {excluded}" if excluded else "")))

    # The fields the scheduler always fills in, and whether each is filled (the page colours them)
    attention = {
        "lang_to": bool(lang_to), "requester": bool(requester_id), "subject": bool(subject),
        "consumer": consumer_payload is not None, "dates": bool(days), "start": start_td is not None,
        "end": end is not None, "place": location is not None, "description": bool(description),
    }

    return {
        "pick": False, "attention": attention,
        "account": {"id": account_id, "name": _label(cc), "timezone": cc.get("timezone") or "", "disabled": bool(cc.get("disabled")),
                    "notes": got["notes"] or "", "travel": travel_policy(got["notes"] or "")},
        "shown": shown, "required": required, "rules": rules,
        "comm_options": comm_options, "comm": comm, "onsite_options": onsite_options, "onsite_type": onsite_type,
        "invitees": invitees,
        "languages": languages, "lang_from": lang_from, "lang_to": lang_to, "genders": genders, "gender": gender,
        "appointment_types": appointment_types, "appointment_type": appointment_type,
        "requesters": requesters, "requester": requester_id, "subject": subject,
        "service_types": service_types, "service_type": service_type, "sub_types": sub_types, "sub_type": sub_type,
        "priorities": priorities, "priority": priority, "interpreter_priority": interpreter_priority,
        "special_priority": special_priority, "interpreter_special": interpreter_special, "record_id": record_id,
        "consumer_types": consumer_types, "consumer_type": consumer_type, "consumer_q": consumer_q, "consumer": consumer_id,
        "consumer_options": consumer_options, "consumer_details": consumer_details, "consumer_fill": consumer_fill,
        "can_contact": can_contact, "consumer_inputs": CONSUMER_INPUTS,
        "dates": _dates_text(days), "tz": tz_name, "tz_common": common, "tz_all": tz_list, "start": start_text, "end": end_text,
        "time_options": TIME_OPTIONS, "start_sel": start_sel, "start_custom": start_custom, "end_sel": end_sel,
        "end_custom": end_custom, "time_mode": time_mode,
        "duration": duration_text, "recurrences": recurrences, "recurrence": recurrence,
        "rec_restrict": rec_restrict, "rec_count": rec_count or "", "rec_until": rec_until.isoformat() if rec_until else "",
        "rec_every": rec_every, "rec_days": rec_days, "weekdays": WEEKDAYS, "rec_month_mode": rec_month_mode,
        "rec_day_of_month": rec_day_of_month, "rec_week_of_month": rec_week_of_month, "weeks_of_month": WEEKS_OF_MONTH,
        "rec_weekday": rec_weekday, "rec_daily_mode": rec_daily_mode,
        "place_q": place_q, "place": place_key, "candidates": candidates, "where": where, "suite": suite,
        "save_loc": save_location, "loc_label": loc_label, "places_provider": places.provider,
        "rate_modes": RATE_MODES, "rate_units": RATE_UNITS, "rate_rounding": RATE_ROUNDING, "rate_directions": RATE_DIRECTIONS,
        "acct_rate": acct_rate, "int_rate": int_rate, "pay_options": PAY_OPTIONS, "acct_pay": acct_pay, "int_pay": int_pay,
        "automation": AUTOMATION, "auto_broadcast": auto_broadcast, "auto_confirm": auto_confirm,
        "system_broadcast": system_broadcast, "system_confirm": system_confirm, "broadcast": broadcast, "requested": requested,
        "requested_mode": requested_mode, "requested_choice": requested_choice, "requested_default": requested_default,
        "requested_ids": requested_ids, "excluded": excluded, "excluded_ids": excluded_ids,
        "requested_hours": requested_hours, "requested_rule": requested_first_rule(), "broadcast_all": broadcast_all,
        "fix_subject": fix_subject, "fix_description": fix_description, "fix_note": fix_note,
        "broadcast_when": broadcast_when, "broadcast_at": broadcast_at, "broadcast_at_utc": broadcast_at_utc, "broadcast_hour": BROADCAST_HOUR,
        "description": description, "notes": pm_notes, "local_notes": local_notes, "interpreters": interpreters, "options_fields": options_fields,
        "phone_example": PHONE_EXAMPLE, "invalid": [f["name"] for f in options_fields if f.get("valid") is False],
        "extra_rows": [{k: r[k] for k in ("dates", "start", "end", "duration", "lang_to", "copies")} for r in extra_rows],
        "bookings": [{k: b[k] for k in ("n", "when", "language", "duration", "ok", "copies", "short")} for b in bookings],
        "warnings": warnings,
        "copies": copies, "payload_labels": payload_labels,
        "summary": summary, "missing": missing, "missing_targets": missing_targets(missing, options_fields),
        "notes_list": notes, "payloads": payloads,
        "payload_json": json.dumps(payloads if len(payloads) > 1 else payloads[0], indent=2, ensure_ascii=False),
    }


JSON_KEYS = ("rules", "comm", "bookings", "onsite_options", "onsite_type", "sub_types", "sub_type", "consumer_options", "consumer",
             "consumer_fill", "where", "suite", "loc_label", "start", "end", "duration", "time_mode", "rec_days", "missing", "missing_targets", "notes_list",
             "warnings", "summary", "payload_json", "invalid", "requested_default", "requested_mode", "requested_hours", "broadcast_all", "fix_subject", "fix_description", "fix_note")


def as_json(ctx: dict) -> dict:
    """The parts of the form that change with other fields, for the page script."""
    return {k: ctx.get(k) for k in JSON_KEYS}
