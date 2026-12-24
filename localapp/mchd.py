"""MCHD batch: Multnomah County Health Department's "Interpreter Scheduling: LS Assigned T - T+7"
report rows turned into Boostlingo bookings.

This replaces the "MCHD Appointment Creation" Google Sheet and the Katalon Recorder scripts that
clicked through Boostlingo. The rules here follow them:

- the interpreter starts 15 minutes before the appointment, for at least 75 minutes
  (the appointment's length plus 15);
- coverage is checked in HealthTrio (CareOregon's provider portal) as of the appointment date.
  An active plan is booked on CareOregon Networks ("COA"); no plan (expired, or not found) on
  Multco Health Division ("MCHD"), billed to the clinic's cost code. A dental clinic needs a dental plan.
- the subject is "<cost code> | <clinic> | Reminder Call Needed | Extended Duration | ..."

Each row becomes the query string of IRCO lookup's New appointment form, so saving, duplicate
checks and broadcasting are the same code the form uses, and a row with a problem can be opened in
the form and finished by hand. Nothing here is stored.
"""

import difflib
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from core.text import first_name_fit

MCHD_ACCOUNT = 3344     # Multco Health Division
COA_ACCOUNT = 34673     # CareOregon Networks
TZ = ZoneInfo("America/Los_Angeles")

EARLY = timedelta(minutes=15)            # the interpreter arrives this much before the appointment
MIN_BOOKING = timedelta(minutes=75)
FIRST_START, LAST_START = (6, 45), (18, 45)   # interpreter start times the clinics accept

SERVICE_COA = 530          # CareOregon Priority
SERVICE_MCHD = 552         # Multco Priority
SERVICE_PLAIN = 25         # Medical (non-certified)
SERVICE_MEDICAL = 2        # Medical: for an interpreter with a medical qualification (walk-in forms use it)
ONSITE_CONSECUTIVE, ONSITE_SIMULTANEOUS = 1, 4
PRIORITY_REGULAR, PRIORITY_SPECIAL = 1, 4
PERSON = 2                 # consumer type
GENDER = {"Male Only": 1, "Female Only": 2, "Male Preferred": 3, "Female Preferred": 4, "": 5}

# Custom questions on the two accounts' forms (Boostlingo field ids)
COA_FIELDS = {"department": 116, "requester_phone": 1307, "first": 1310, "last": 8568, "ohp": 165,
              "plan": 8822, "dob": 2714, "type_of_care": 2713, "care_setting": 2712}
MCHD_FIELDS = {"csn": 179, "mrn": 178, "cost_code": 180, "apt_type": 181}


@dataclass(frozen=True)
class Clinic:
    code: str           # as Epic's Dept column names it
    department: str     # CareOregon's "Requesting Department" text
    name: str           # the subject's clinic name
    cost_code: str
    address: str
    phone: str          # the clinic's scheduling line ("Requester Tel #")
    requester: int      # the clinic's requester on Multco Health Division

    @property
    def dental(self) -> bool:
        return "DN" in self.code or "DC" in self.code

    @property
    def school(self) -> bool:
        """School-based health centers: the patient's phone isn't passed on (no reminder calls)."""
        return "SB" in self.code or self.code in ("MCRHS", "MC FTC")


# From the Katalon scripts' lookup tables; requester ids from Boostlingo (Multco Health Division).
CLINICS = {c.code: c for c in [
    Clinic("ECCPC", "ECCPC Medical (3rd floor) - 417500", "East County Medical", "417500", "600 NE 8th St, Gresham, OR 97030", "503-988-5558", 28561),
    Clinic("MCCPC", "MCCPC Medical - 417550", "Mid County Medical", "417550", "12710 SE Division St, Portland, OR 97236", "503-988-5558", 28570),
    Clinic("KTCSB", "MC MCH (KTCSB) McDaniel High School - 414530", "McDaniel High School", "414530", "2735 NE 82nd Ave, Portland, OR 97220", "503-988-3382", 270305),
    Clinic("MCRHC", "MCRHC Medical - 417400", "Rockwood Medical", "417400", "2020 SE 182nd Ave, Portland, OR 97233", "503-988-5558", 28554),
    Clinic("MCCDN", "MCCDN Dental - 416650", "Mid County Dental", "416650", "12710 SE Division St, Portland, OR 97236", "503-988-3410", 28544),
    Clinic("NECPC", "NECPC Medical - 417650", "NE Medical", "417650", "5329 NE Martin Luther King Jr Blvd, Portland, OR 97211", "503-988-5558", 28524),
    Clinic("RCCDN", "RCCDN Dental - 416800", "Rockwood Dental", "416800", "2020 SE 182nd Ave, Portland, OR 97233", "503-988-4988", 28547),
    Clinic("SECDN", "SECDN Dental - 416550", "SE Dental", "416550", "3653 SE 34th Ave, Portland, OR 97202", "503-988-4410", 28542),
    Clinic("NECDN", "NECDN Dental - 416600", "NE Dental", "416600", "5329 NE Martin Luther King Jr Blvd, Portland, OR 97211", "503-988-3664", 28543),
    Clinic("BODC", "BODC Bill Odegaard Dental - 416300", "Bill Odegaard Dental", "416300", "33 NW Broadway, Portland, OR 97209", "503-988-5770", 28541),
    Clinic("ECCDN", "ECCDN Dental (2nd Floor) - 416750", "East County Dental", "416750", "600 NE 8th St, Gresham, OR 97030", "503-988-4900", 28545),
    Clinic("NPDC", "NPDC North Portland Dental - 416400", "North Portland Dental", "416400", "9000 N Lombard St, Portland, OR 97203", "503-988-5990", 270441),
    Clinic("MC SEHC", "MC SEHC Medical - 417700", "SE Medical", "417700", "3653 SE 34th Ave, Portland, OR 97202", "503-988-5558", 28578),
    Clinic("LBSPC", "LBSPC La Clinica Clinic - 417800", "La Clinica", "417800", "6736 NE Killingsworth St, Portland, OR 97218", "503-988-5558", 0),  # no LBSPC requester on Multco Health Division
    Clinic("HSCDP", "HSCDP (STD Downtown Clinic 3rd Floor) - 413800", "STD Downtown", "413800", "619 NW 6th Ave, Portland, OR 97209", "503-988-5020", 28510),
    Clinic("NPCPC", "NPCPC Medical - 417600", "North Portland Medical", "417600", "9000 N Lombard St, Portland, OR 97203", "503-988-5558", 28655),
    Clinic("CHSSB", "CHSSB Centennial High School (Health Clinic) - 414585", "Centennial High School (Health Clinic)", "414585", "3505 SE 182nd Ave, Portland, OR 97236", "503-988-5488", 28528),
    Clinic("PTCSB", "PTCSB Parkrose High School (Health Clinic) - 414545", "Parkrose High School (Health Clinic)", "414545", "12003 NE Shaver St, Portland, OR 97220", "503-988-3392", 28521),
    Clinic("MCRHS", "MCRHS Reynolds High School (Health Clinic) - 414590", "Reynolds High School (Health Clinic)", "414590", "1698 SW Cherry Park Rd, Troutdale, OR 97060", "503-988-3340", 274497),
    Clinic("RTCSB", "RTCSB Roosevelt High School (Health Clinic) - 414555", "Roosevelt High School (Health Clinic)", "414555", "6941 N Central St, Portland, OR 97203", "503-988-3909", 270286),
    Clinic("DTCSB", "DTCSB David Douglas High School (Health Clinic) - 414540", "David Douglas High School (Health Clinic)", "414540", "1034 SE 130th Ave, Portland, OR 97233", "503-988-3554", 28520),
    Clinic("JTCSB", "JTCSB MC JTC Jefferson School (Health Clinic) - 414515", "Jefferson High School (Health Clinic)", "414515", "5210 N Kerby Ave, Portland, OR 97217", "503-988-3360", 28636),
    Clinic("MC FTC", "MC FTC Franklin High School (Health Center) - 414570", "Franklin High School (Health Center)", "414570", "5405 SE Woodward St, Portland, OR 97206", "503-988-3370", 28525),
    Clinic("CTCSB", "MC CTC Cleveland High School (Health Clinic) - 414565", "Cleveland High School (Health Clinic)", "414565", "3400 SE 26th Ave, Portland, OR 97202", "503-988-3350", 28522),
    Clinic("FHC", "Fernhill Medical - 417800", "Fernhill Medical", "417800", "5530 NE 42nd Ave, Portland, OR 97218", "503-988-5558", 665606),
    Clinic("FHCDC", "Fernhill Dental - 416700", "Fernhill Dental", "416700", "5530 NE 42nd Ave, Portland, OR 97218", "503-988-5558", 665606),
]}
CLINIC_ALIASES = {"MC CTC": "CTCSB", "MC JTC": "JTCSB", "MC MHC": "KTCSB", "FQHC": "FHC", "MCSEHC": "MC SEHC", "MCFTC": "MC FTC"}

# Languages IRCO covers (the sheet's References list). Others go back to the county.
IRCO_LANGUAGES = {
    "Acateco", "Afghani", "American Sign Language", "Amharic", "Arabic", "Burmese", "Cantonese", "Chuukese",
    "Congo Swahili", "Dari", "Egyptian Arabic", "Farsi", "French", "French Creole", "Hindi", "Iraqi Arabic",
    "Japanese", "Kanjobal", "Karen", "Kinyarwanda", "Kirundi", "Korean", "Kurdish", "Lao", "Lingala", "Maay Maay",
    "Malay", "Mandarin", "Mandinka", "Nepali", "Oromo", "Pashto", "Persian", "Polish", "Punjabi", "Rohingya",
    "Romanian", "Russian", "Samoan", "Somali", "Spanish", "Swahili", "Tactile", "Taishanese", "Taiwanese", "Tamil",
    "Thai", "Tigre", "Tigrinya", "Turkish", "Ukrainian", "Urdu", "Vietnamese", "Zomi", "Fijian", "Cambodian",
    "Khmer", "Marshallese", "Kibembe", "Indonesian",
}
# Epic's language names (squashed: lower case, letters only, so OCR splits like "Kinyarwand a" match)
# -> the name IRCO uses
LANGUAGE_NAMES = {
    "americansignlanguage": "American Sign Language", "signlanguage": "American Sign Language", "asl": "American Sign Language",
    "chinesecantonese": "Cantonese", "cantonese": "Cantonese", "chinesemandarin": "Mandarin", "mandarin": "Mandarin",
    "chinesetaishanese": "Taishanese", "taishanese": "Taishanese", "toishanese": "Taishanese", "taishan": "Taishanese",
    "chinesetaiwanese": "Taiwanese", "arabicegyptian": "Egyptian Arabic", "egyptianarabic": "Egyptian Arabic",
    "arabiciraqi": "Iraqi Arabic", "iraqiarabic": "Iraqi Arabic", "haitiancreole": "French Creole", "creolefrench": "French Creole",
    "creolesandpidginsfrenchbased": "French Creole", "trukese": "Chuukese", "trukesechuukese": "Chuukese",
    "maimai": "Maay Maay", "maimaimaaymaay": "Maay Maay", "maay": "Maay Maay", "pashtopashtu": "Pashto",
    "dariafghandari": "Dari", "afgan": "Afghani", "laotian": "Lao", "acatecoakateko": "Acateco", "akateco": "Acateco",
    "otherakateco": "Acateco", "mandingo": "Mandinka", "swahilikibembe": "Kibembe", "indonesian": "Indonesian",
    "persianfarsi": "Farsi", "farsi": "Farsi", "kinyarwanda": "Kinyarwanda",
}
# IRCO name -> how Boostlingo's language list names it (the start of its name); the rest match by name
BOOSTLINGO_LANGUAGE = {
    "American Sign Language": "American Sign Language (ASL) - ", "Cantonese": "Chinese (Cantonese)", "Mandarin": "Chinese (Mandarin)",
    "Taishanese": "Chinese (Taishanese)", "Farsi": "Persian (Farsi)", "Persian": "Persian (Farsi)", "Dari": "Dari (",
    "Egyptian Arabic": "Arabic - Egyptian", "Iraqi Arabic": "Arabic - Iraqi", "Maay Maay": "Maay Maay", "Afghani": "Afghani",
    "Chuukese": "Chuukese", "Portuguese": "Portuguese - P", "Acateco": "Akateco", "Mandinka": "Mandinka", "Lao": "Lao -",
}
# On CareOregon Networks these are booked as Medical (non-certified), not CareOregon Priority
# (the Katalon script's list; for some, only when a female interpreter is wanted).
PLAIN_SERVICE_LANGUAGES = {"American Sign Language", "Congo Swahili", "French Creole", "Gujarati", "Kanjobal", "Malay",
                           "Kinyarwanda", "Kirundi", "Lingala", "Oromo", "Portuguese", "Samoan", "Tactile", "Kikuyu",
                           "Zomi", "Polish", "Turkish"}
PLAIN_IF_FEMALE = {"Hindi", "Nepali", "Tigrinya"}

MEDICAID = re.compile(r"^[A-Z]{2}\d{3}[A-Z0-9]\d[A-Z]$")
PHONE = re.compile(r"\(?(\d{3})\)?[\s.-]*(\d{3})[\s.-]*(\d{4})")
DUMMY_PHONES = {"999-999-9999", "000-000-0000"}


def squash(text: str) -> str:
    return re.sub(r"[^a-z]", "", (text or "").lower())


def clean(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


# --- Reading the report -------------------------------------------------------------------------

# Column -> field, by how the heading starts (Epic cuts long headings short: "Pref La…", "Medicai…")
HEADINGS = [("visit", "date"), ("time", "time"), ("dept", "dept"), ("type", "visit_type"), ("appointment", "appointment"),
            ("mrn", "mrn"), ("patient", "patient"), ("dob", "dob"), ("phone", "phone"), ("pref", "language"),
            ("lan", "language"), ("appt notes", "notes"), ("provider", "provider"), ("benefit", "plan"),
            ("medicai", "medicaid"), ("perman", "comments"), ("appt c", "csn"), ("interp st", "interp_status"),
            ("interp", "interp_other")]


def field_of(heading: str, index: int) -> str:
    h = re.sub(r"[*…]|\.\.\.", "", heading or "").strip().lower()
    if index == 2 and (not h or h.startswith("t")) and not h.startswith("type"):
        return "duration"     # "Total" (minutes), the column right after Time, often cut to "T…" or "…"
    for start, field in HEADINGS:
        if h.startswith(start):
            return field
    return ""


def rows_from_table(table: dict) -> list[dict]:
    """The report's rows as fields (one dict per appointment), with which fields the scan wasn't sure of,
    each field's place in the page image (boxes: [page, x0, y0, x1, y1], for showing the snippet), and the
    scan's other readings of the unsure ones (alts)."""
    fields = [field_of(h, i) for i, h in enumerate(table.get("headers") or [])]
    unsure, boxes, alts = table.get("unsure") or [], table.get("boxes") or [], table.get("alts") or []
    at = lambda grid, r, i: grid[r][i] if r < len(grid) and i < len(grid[r]) else None
    out = []
    for r, cells in enumerate(table.get("rows") or []):
        row: dict = {"unsure": [], "boxes": {}, "alts": {}}
        for i, field in enumerate(fields):
            if not field or field in row:
                continue
            row[field] = clean(cells[i] if i < len(cells) else "")
            if at(boxes, r, i):
                row["boxes"][field] = at(boxes, r, i)
            if at(unsure, r, i) and row[field]:
                row["unsure"].append(field)
                others = [clean(a) for a in at(alts, r, i) or [] if clean(a) and clean(a) != row[field]]
                if others:
                    row["alts"][field] = others[:4]
        if row.get("date") or row.get("patient"):
            out.append(row)
    return out


def split_name(patient: str) -> tuple[str, str]:
    """Epic's "LAST, FIRST MIDDLE" -> (first, last), in the report's capitalization."""
    last, _, first = (patient or "").partition(",")
    return clean(first), clean(last)


def parse_date(text: str) -> date | None:
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text or "")
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
    except ValueError:
        return None


def parse_time(text: str) -> tuple[int, int] | None:
    m = re.search(r"(\d{1,2}):(\d{2})\s*([AaPp])", text or "")
    if not m:
        return None
    h, mi = int(m.group(1)) % 12, int(m.group(2))
    if m.group(3).lower() == "p":
        h += 12
    return (h, mi) if mi < 60 else None


def first_phone(text: str) -> str:
    for m in PHONE.finditer(text or ""):
        p = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        if p not in DUMMY_PHONES:
            return p
    return ""


def clinic_for(dept: str) -> Clinic | None:
    code = re.sub(r"\s*\[.*", "", dept or "").strip().upper()
    code = CLINIC_ALIASES.get(code, code)
    return CLINICS.get(code)


def language_name(epic: str) -> str:
    """Epic's language as IRCO names it ("Chinese, Cantonese" -> "Cantonese"). A note in brackets is
    dropped ("American Sign Language (Prefers male interpreter)"), "Other (Mien)" is Mien, and a name
    the scan misread by a letter or two ("Zorni", "Kinyanvanda") is matched to the nearest one."""
    text = clean(epic)
    m = re.fullmatch(r"other\s*\((.*)\)", text, re.IGNORECASE)
    if m:
        text = m.group(1)
    candidates = [text, re.sub(r"\s*\(.*$", "", text)]
    for t in candidates:
        key = squash(t)
        if key in LANGUAGE_NAMES:
            return LANGUAGE_NAMES[key]
        for name in IRCO_LANGUAGES:
            if squash(name) == key:
                return name
    base = squash(candidates[1])
    known = {squash(n): n for n in IRCO_LANGUAGES} | {k: v for k, v in LANGUAGE_NAMES.items()}
    for guess in (base, base.replace("rn", "m").replace("vv", "w").replace("nv", "rw")):   # OCR: "Zorni" is Zomi
        if guess in known:
            return known[guess]
        close = difflib.get_close_matches(guess, list(known), n=1, cutoff=0.8) if len(guess) >= 4 else []
        if close:
            return known[close[0]]
    return candidates[1].title() if candidates[1] else ""


def provider_name(text: str) -> str:
    p = clean(re.sub(r"\[[^\]]*\]?", "", text or ""))
    return re.sub(r"\bI[lI1|]\b", "II", p)   # "CHAIR Il" -> "CHAIR II"


def gender_wanted(*texts: str) -> tuple[str, str]:
    """A gender preference the notes ask for, and the words that say so (to show the scheduler)."""
    for text in texts:
        t = text or ""
        for sex in ("female", "male"):
            m = re.search(rf"[^.;\n]{{0,40}}\b{sex}\b[^.;\n]{{0,40}}", t, re.IGNORECASE)
            if not m:
                continue
            said = m.group(0).strip()
            if sex == "male" and re.search(r"\bfemale\b", said, re.IGNORECASE):
                continue
            only = re.search(r"\bonly\b|\bmust\b|\brequire", said, re.IGNORECASE)
            return (f"{sex.title()} {'Only' if only else 'Preferred'}", said)
    return "", ""


# --- One booking ---------------------------------------------------------------------------------

def coverage_kind(row: dict, clinic: Clinic | None) -> str:
    """"COA" (an active CareOregon plan, of the clinic's kind), "MCHD" (none), or "" (not checked yet).
    A choice the scheduler made ("coverage_override") wins."""
    if row.get("coverage_override") in ("COA", "MCHD"):
        return row["coverage_override"]
    cov = row.get("coverage") or {}
    if not cov:
        return ""
    if cov.get("status") != "active":
        return "MCHD"
    return "COA"


# What a booking for one of the county's patients needs whichever page plans it (the batch below, and walk-in forms).

def name_doubt(cov: dict, first: str) -> str:
    """Whether HealthTrio's answer may be about someone else than the patient, by the first name: "other" (it found
    someone, but nobody of this first name), "unclear" (the first name fits more than one person it found), or "".
    Only an answer found by last name and birth date is doubted. That search finds everyone who shares the two,
    and siblings born on one day share both; a member ID names one person. The names are compared each time a
    booking is planned (core.text.first_name_fit), so correcting the first name settles it without a new lookup."""
    cov = cov or {}
    if not str(cov.get("how") or "").startswith("last name") or not clean(first) or not cov.get("first"):
        return ""
    fit = first_name_fit(first, cov["first"])
    if not fit:
        return "other"
    return "unclear" if fit == 1 and any(first_name_fit(first, o.get("first", "")) for o in cov.get("others") or []) else ""


def doubt_said(cov: dict, first: str) -> str:
    """name_doubt in words, without what to do about it ("" when there is none)."""
    doubt = name_doubt(cov, first)
    found = clean(f"{cov.get('first', '')} {cov.get('last', '')}") if doubt else ""
    if doubt == "other":
        return f"HealthTrio found {found} by the last name and birth date, not {clean(first)}"
    if doubt == "unclear":
        twins = [clean(f"{o.get('first', '')} {o.get('last', '')}") for o in cov.get("others") or [] if first_name_fit(first, o.get("first", ""))]
        return f"HealthTrio has more than one person {clean(first)} could be ({', '.join([found] + twins)})"
    return ""


def usable_coverage(row: dict, first: str) -> dict:
    """HealthTrio's answer as a booking may take from it (the spelling of the name, the member ID, the plan): nothing
    of it while it may be about someone else (name_doubt)."""
    cov = row.get("coverage") or {}
    return {} if name_doubt(cov, first) else cov


def coverage_problems(kind: str, cov: dict, clinic: Clinic | None, dob: date | None, first: str = "", chosen: bool = False) -> list[str]:
    """What to check by hand before booking on CareOregon Networks: whether HealthTrio found this patient or someone
    else of the same last name and birth date (by `first`, the patient's first name), HealthTrio's birth date
    against the one given, and a dental clinic against the plan. `chosen`: the scheduler picked the account, so an
    answer about someone else is set aside, not asked about."""
    problems = []
    if kind == "COA":
        doubt = name_doubt(cov, first)
        if doubt and not chosen:
            what = ("for the same person, write the first name as HealthTrio has it; for someone else, choose the account yourself"
                    if doubt == "other" else "write the first name in full, as HealthTrio has it")
            return [f"{doubt_said(cov, first)}: {what}"]
        if doubt:
            cov = {}
        if cov.get("dob") and dob and cov["dob"] != f"{dob:%m/%d/%Y}":
            problems.append(f"Birth date differs from CareOregon's ({cov['dob']}): check it's the same person")
        if clinic and clinic.dental and "dental" not in (cov.get("plan", "") + cov.get("product", "")).lower():
            problems.append("Dental clinic, but the CareOregon plan isn't dental")
    return problems


def consumer_names(kind: str, cov: dict, first: str, last: str) -> tuple[str, str]:
    """The patient's (first, last) name as booked: on CareOregon Networks as HealthTrio spells it, when it gave one."""
    return (cov.get("first") or first, cov.get("last") or last) if kind == "COA" else (first, last)


def account_query(kind: str, clinic: Clinic, cov: dict, first: str, last: str, dob: date | None, medicaid: str, mrn: str,
                  csn: str = "") -> tuple[dict, list[str]]:
    """The part of a booking's New appointment query that depends on the account, and its problems: CareOregon
    Networks' own questions (first and last as consumer_names gives them), or Multco Health Division's with the
    clinic's requester. Option names ("Dental") are turned into ids by resolve_ids."""
    if kind == "COA":
        return {
            f"cf_{COA_FIELDS['department']}": clinic.department, f"cf_{COA_FIELDS['requester_phone']}": clinic.phone,
            f"cf_{COA_FIELDS['first']}": first, f"cf_{COA_FIELDS['last']}": last,
            f"cf_{COA_FIELDS['ohp']}": cov.get("member_id") or medicaid, f"cf_{COA_FIELDS['plan']}": cov.get("plan", ""),
            f"cf_{COA_FIELDS['dob']}": cov.get("dob") or (f"{dob:%m/%d/%Y}" if dob else ""),
            f"cf_{COA_FIELDS['type_of_care']}": "Dental" if clinic.dental else "Physical",
            f"cf_{COA_FIELDS['care_setting']}": "Office Outpatient",
        }, []
    problems = [] if clinic.requester else [f"Multco Health Division has no requester for {clinic.code}: pick one in the form"]
    return {
        "requester": clinic.requester or "",
        f"cf_{MCHD_FIELDS['csn']}": re.sub(r"\D", "", csn or "") or "N/A",
        f"cf_{MCHD_FIELDS['mrn']}": mrn, f"cf_{MCHD_FIELDS['cost_code']}": clinic.cost_code,
        f"cf_{MCHD_FIELDS['apt_type']}": "Dental" if clinic.dental else "Medical",
    }, problems


_clinic_places: dict[str, str] = {}


def clinic_place(address: str) -> str:
    """The address search's key for a clinic's address (looked up once, then remembered while running)."""
    import services
    from places import PlacesError
    if address and address not in _clinic_places:
        try:
            hits = services.places.suggest(address, limit=1)
        except PlacesError:
            hits = []
        _clinic_places[address] = hits[0]["key"] if hits else ""
    return _clinic_places.get(address, "")


def form_options(account_id: int) -> dict[int, dict[str, int]]:
    """The account's multiple-choice questions: field id -> option name -> option id."""
    import newform
    import services
    from core.text import text
    return {f["fieldId"]: {text(o.get("name") or o.get("value")): o["id"] for o in f.get("options") or [] if o.get("id") is not None}
            for f in services.client.account_form(account_id).get("fields") or []
            if f.get("fieldFormatTypeId") == newform.CUSTOM_FORMAT and f.get("options")}


def plan_booking(row: dict, initials: str, today: date | None = None) -> dict:
    """What to book for one report row: times, account, fields, problems, and the New appointment
    form's query for it. Boostlingo ids that need a lookup (language, place, option ids) are filled
    in by the caller (resolve_ids)."""
    today = today or datetime.now(TZ).date()
    clinic = clinic_for(row.get("dept", ""))
    first, last = split_name(row.get("patient", ""))
    day = parse_date(row.get("date", ""))
    hm = parse_time(row.get("time", ""))
    minutes = int(row["duration"]) if re.fullmatch(r"\d{1,3}", row.get("duration") or "") else None
    dob = parse_date(row.get("dob", ""))
    medicaid = re.sub(r"\s", "", row.get("medicaid") or "").upper()
    mrn = re.sub(r"\D", "", row.get("mrn") or "")
    language = language_name(row.get("language", ""))
    provider = provider_name(row.get("provider", ""))
    phone = "" if clinic and clinic.school else first_phone(row.get("phone", ""))
    gender = row.get("gender")
    gender_note = ""
    if gender is None:
        gender, gender_note = gender_wanted(row.get("comments", ""), row.get("notes", ""), row.get("language", ""))
    requested = clean(row.get("requested"))
    kind = coverage_kind(row, clinic)
    cov = usable_coverage(row, first)       # nothing is taken from an answer that may be about someone else

    problems: list[str] = []
    if not clinic:
        problems.append(f"Unknown clinic {row.get('dept') or '(blank)'}")
    if not day:
        problems.append("No visit date")
    elif day < today:
        problems.append("The visit date has passed")
    start = end = None
    if not hm:
        problems.append("No time")
    elif day:
        appt = datetime(day.year, day.month, day.day, *hm)
        start = appt - EARLY
        end = start + max(MIN_BOOKING, timedelta(minutes=(minutes or 0) + 15))   # at least 1h15, else to the visit's end
        if not (FIRST_START <= (start.hour, start.minute) <= LAST_START):
            problems.append(f"Interpreter start {start:%I:%M %p} is outside 6:45 AM–6:45 PM")
    if minutes is None:
        problems.append("No length (Total minutes)")
    if not re.fullmatch(r"\d{7}", mrn):
        problems.append("MRN isn't 7 digits")
    if not dob:
        problems.append("No birth date")
    if not first or not last:
        problems.append("Patient name isn't LAST, FIRST")
    if not language:
        problems.append("No language")
    elif language not in IRCO_LANGUAGES:
        problems.append(f"IRCO doesn't cover {language}: give it back to the county")
    if medicaid and medicaid not in ("NONE",) and not MEDICAID.match(medicaid):
        problems.append(f"Medicaid ID {medicaid} doesn't look like one (2 letters, 3 digits, letter, digit, letter)")
    for f in row.get("unsure") or []:
        if f == "medicaid" and row.get("coverage"):
            continue    # HealthTrio was searched (by ID, else by name and birth date); its answer stands
        if f in ("date", "time", "duration", "dept", "mrn", "patient", "dob", "phone", "language", "medicaid", "csn"):
            problems.append(f"The scan wasn't sure of {f.replace('_', ' ')}: check it against the report")
    if not kind:
        problems.append("Coverage not checked in HealthTrio yet")
    problems += coverage_problems(kind, row.get("coverage") or {}, clinic, dob, first, chosen=row.get("coverage_override") in ("COA", "MCHD"))
    sign = language == "American Sign Language"
    next_day = bool(day and day == today + timedelta(days=1))

    subject = ""
    if clinic:
        tail = [t for t in [
            "Reminder Call Needed" if phone else "",
            "Extended Duration" if (minutes or 0) > 60 else "",
            gender if gender in ("Female Preferred", "Male Preferred", "Female Only", "Male Only") else "",
            "Next Day Request" if next_day else "",
            f"Requesting {requested}" if requested else ""] if t]
        subject = " | ".join([f"{clinic.cost_code} | {clinic.name}"] + tail)

    name_first, name_last = consumer_names(kind, cov, first, last)
    # The description is shared outside the team, so it names nobody: the patient's name, birth date and MRN go in the
    # form's Consumer only, and the family's number appears as a bare "Family Contact:" line for the reminder call.
    description = "\n".join(l for l in [f"Provider: {provider}" if provider else "", f"Family Contact: {phone}" if phone else ""] if l)
    plain = sign or language in PLAIN_SERVICE_LANGUAGES or (language in PLAIN_IF_FEMALE and gender.startswith("Female"))

    query: dict[str, object] = {}
    if clinic and start and end and kind:
        query = {
            "account": COA_ACCOUNT if kind == "COA" else MCHD_ACCOUNT,
            "comm": "onsite", "onsite_type": ONSITE_SIMULTANEOUS if sign else ONSITE_CONSECUTIVE,
            "language": language,      # turned into lang_to by resolve_ids
            "gender": GENDER.get(gender, 5),
            "service_type": SERVICE_PLAIN if plain and kind == "COA" or sign else (SERVICE_COA if kind == "COA" else SERVICE_MCHD),
            "priority": PRIORITY_REGULAR,
            "interpreter_priority": PRIORITY_REGULAR if sign or (plain and kind == "COA") else PRIORITY_SPECIAL,
            "interpreter_special": "" if sign or (plain and kind == "COA") else initials,
            "subject": subject, "description": description,
            "dates": start.date().isoformat(), "start": f"{start:%H:%M}", "end": f"{end:%H:%M}", "time_mode": "end",
            "address": clinic.address,     # turned into place by resolve_ids
            "consumer_type": PERSON, "c_first": name_first, "c_last": name_last, "c_phone": phone,
            "c_dob": dob.isoformat() if dob else "", "c_mrn": mrn,
            "broadcast": "" if sign else "1", "requested": requested,
        }
        for_account, more = account_query(kind, clinic, cov, name_first, name_last, dob, medicaid, mrn, row.get("csn") or "")
        query.update(for_account)
        problems += more

    return {
        "clinic": clinic.code if clinic else "", "clinic_name": clinic.name if clinic else "",
        "dental": bool(clinic and clinic.dental),
        "date": f"{day:%m/%d/%Y}" if day else row.get("date", ""), "weekday": f"{day:%a}" if day else "",
        "appt_time": f"{datetime(2000, 1, 1, *hm):%I:%M %p}".lstrip("0") if hm else row.get("time", ""),
        "start": f"{start:%I:%M %p}".lstrip("0") if start else "", "end": f"{end:%I:%M %p}".lstrip("0") if end else "",
        "minutes": minutes, "first": first, "last": last, "dob": f"{dob:%m/%d/%Y}" if dob else "", "mrn": mrn,
        "phone": phone, "language": language, "provider": provider, "medicaid": medicaid, "kind": kind,
        "gender": gender, "gender_note": gender_note, "requested": requested, "sign": sign, "next_day": next_day,
        "subject": subject, "problems": problems, "query": query,
        "group": re.sub(r"[^A-Z0-9]", "", str(row.get("group") or "").upper())[:3],
        "address": clinic.address if clinic else "", "visit_at": appt.isoformat() if hm and day else "",
    }


# --- Back-to-back appointments for one interpreter --------------------------------------------------
# The sheet's "Group" column: the first appointment of a group is broadcast; the others are created
# held back, then offered to whoever takes the first (app.py follows them up), and broadcast to everyone
# if nobody takes the first in time, or that interpreter declines.

GROUP_GAP = timedelta(minutes=60)   # the most time between one visit's end and the next visit's start


def _group_key(b: dict) -> tuple:
    return (b["date"], b["address"], b["language"], b["gender"] or "")


def groupable(b: dict) -> bool:
    return bool(b["visit_at"] and b["address"] and b["language"] and not b["sign"] and not b["requested"])


def suggest_groups(bookings: list[dict]) -> list[str]:
    """A group letter for each booking ("" for none): visits on one day, at one address, in one language
    (with the same gender need), each starting after the one before ends and at most GROUP_GAP later."""
    labels = [""] * len(bookings)
    order = sorted((i for i, b in enumerate(bookings) if groupable(b)), key=lambda i: (_group_key(bookings[i]), bookings[i]["visit_at"]))
    runs: list[list[int]] = []
    for i in order:
        b = bookings[i]
        prev = bookings[runs[-1][-1]] if runs else None
        if prev and _group_key(prev) == _group_key(b):
            prev_end = datetime.fromisoformat(prev["visit_at"]) + timedelta(minutes=prev["minutes"] or 0)
            start = datetime.fromisoformat(b["visit_at"])
            if prev_end <= start <= prev_end + GROUP_GAP:
                runs[-1].append(i)
                continue
        runs.append([i])
    n = 0
    for run in runs:
        if len(run) < 2:
            continue
        label = chr(ord("A") + n % 26) + (str(n // 26 + 1) if n >= 26 else "")
        n += 1
        for i in run:
            labels[i] = label
    return labels


def check_groups(bookings: list[dict]) -> None:
    """Mark each grouped booking first or next in its group (by visit time), and add a problem to any
    group whose appointments one interpreter couldn't do one after another."""
    groups: dict[str, list[dict]] = {}
    for b in bookings:
        b["group_role"] = ""
        if b["group"]:
            groups.setdefault(b["group"], []).append(b)
    for label, members in groups.items():
        members.sort(key=lambda b: b["visit_at"] or "")
        if len(members) == 1:
            continue
        for k, b in enumerate(members):
            b["group_role"] = "first" if k == 0 else "next"
        why = []
        if len({b["date"] for b in members}) > 1:
            why.append("different days")
        if len({b["address"] for b in members}) > 1:
            why.append("different addresses")
        if len({b["language"] for b in members}) > 1:
            why.append("different languages")
        if any(b["sign"] for b in members):
            why.append("ASL is booked by hand")
        for a, b in zip(members, members[1:]):
            if a["visit_at"] and b["visit_at"] and datetime.fromisoformat(a["visit_at"]) + timedelta(minutes=a["minutes"] or 0) > datetime.fromisoformat(b["visit_at"]):
                why.append(f"the {a['appt_time']} and {b['appt_time']} visits overlap")
        if why:
            for b in members:
                b["problems"].append(f"Group {label}: one interpreter can't do these one after another ({', '.join(why)})")


def resolve_ids(query: dict, languages: dict[int, str], place_key: str, form_options: dict[int, dict[str, int]]) -> tuple[dict, list[str]]:
    """Swap the names in a planned query for Boostlingo's ids: the language, the clinic's place, and
    the custom questions' option ids. Returns the query and anything that couldn't be matched."""
    q = dict(query)
    problems = []
    lang = q.pop("language", "")
    lang_id = language_id(lang, languages)
    if lang_id:
        q["lang_to"] = lang_id
    else:
        problems.append(f"Boostlingo has no language matching {lang}: pick it in the form")
    address = q.pop("address", "")
    if place_key:
        q["place"], q["place_q"] = place_key, address
    else:
        problems.append(f"Couldn't find the clinic's address ({address}) in the address search")
    for key in list(q):
        m = re.fullmatch(r"cf_(\d+)", key)
        if m and int(m.group(1)) in form_options and isinstance(q[key], str):
            opts = form_options[int(m.group(1))]
            hit = next((i for n, i in opts.items() if n.lower() == q[key].lower()), None)
            if hit is None:
                problems.append(f"No option {q[key]!r} in the account's form")
                q.pop(key)
            else:
                q[key] = hit
    return {k: v for k, v in q.items() if v not in (None, "")}, problems


def language_id(name: str, languages: dict[int, str]) -> int | None:
    """Boostlingo's language for an IRCO language name (its list says "Spanish - español")."""
    if not name:
        return None
    import languages as langlist   # the entry IRCO books for a name that fits several (languages.json)
    preferred = langlist.preferred_id(BOOSTLINGO_LANGUAGE.get(name) or name)
    if preferred and preferred in languages:
        return preferred
    want = BOOSTLINGO_LANGUAGE.get(name)
    items = sorted(languages.items())
    if want:
        hit = next((i for i, n in items if n.startswith(want)), None)
        if hit:
            return hit
    low = name.lower()
    return (next((i for i, n in items if n.lower().split(" - ")[0].strip() == low), None)
            or next((i for i, n in items if n.lower().startswith(low + " ")), None))
