"""CareOregon requests: the client's coverage looked up in HealthTrio when a request is pasted or prepared, and what that means for the form."""

import re
from datetime import date, datetime

from core.audit import log_lookup
import healthtrio
import mchd
import newform
import services


def places_link(address: str) -> str:
    """The Google Maps search link the skill gives for an on-site address."""
    from urllib.parse import quote_plus
    return "https://www.google.com/maps/search/?api=1&query=" + quote_plus(address)


CAREOREGON = re.compile(r"care\s*oregon", re.I)
CAREOREGON_ACCOUNT = "CareOregon Networks"
CAREOREGON_LABELS = {"agency": "CareOregon Requesting Department or Networks Agency Name", "first": "Clients First Name",
                     "last": "Clients Last Name", "ohp": "OHP/Billing Code", "plan": "Benefit Plan",
                     "dob": "Clients Date of Birth (MM/DD/YYYY)", "care": "Type of Care", "setting": "Care Setting"}
# An answer that says "not CareOregon": N/A, none, no, a dash, or nothing
NOT_ANSWERED = re.compile(r"(?i)^(?:n\.?\s*/?\s*a\b\.?|none\b|no\b|not\s+applicable\b|not\s+care\s*oregon\b|-+$|$)")
QUESTION = re.compile(r"(?i)\b(?:if|is|are|does|do|has|have)\b[^:?]*$")


def names_careoregon(text: str) -> bool:
    """True when an email names CareOregon as the payer, plan or account. A request form's own question about
    CareOregon ("If CareOregon, then please provide your client's DOB & OHP #: N/A") counts only when it is
    answered: N/A, none, no or an empty answer means the request is billed elsewhere (Multnomah County's
    forms ask it of every request)."""
    lines = [re.sub(r"^[\s>]+", "", l).strip() for l in (text or "").splitlines()]
    for i, line in enumerate(lines):
        m = CAREOREGON.search(line)
        if not m:
            continue
        rest = line[m.end():]
        asked = bool(QUESTION.search(line[:m.start()]))
        cut = re.search(r"[:?]", rest)
        if not cut and asked and i + 1 < len(lines):   # a question the mail wrapped onto the next line
            rest = rest + " " + lines[i + 1]
            i += 1
            cut = re.search(r"[:?]", rest)
        if not cut:
            return True      # named outright: "Account name: Care Oregon", "the client has CareOregon"
        answer = rest[cut.end():].strip()
        if not answer:       # the answer on the next line, unless that line is the form's next question
            nxt = next((l for l in lines[i + 1:] if l), "")
            answer = "" if re.search(r"[:?]", nxt) else nxt
        if not NOT_ANSWERED.match(answer.strip(" *_\"',")):
            return True
    return False


def careoregon_coverage(text: str, req: dict, flags: list[str], log_key: str = "careoregon") -> dict | None:
    """A request billed to CareOregon, handled like the MCHD batch does: the client's coverage is checked in
    HealthTrio as of the first date, and with an active plan the booking goes on CareOregon Networks with
    the account's questions filled (agency, client, OHP id, plan, DOB, type of care, care setting) and the
    CareOregon service type and special interpreter priority. Anything billed through CareOregon goes on CareOregon
    Networks, coverage found or not: the flag says what HealthTrio found, so the details can be checked with the
    requester. Returns what was found (for the page), or None when it isn't a CareOregon request: then the
    booking stays on the requester's own account (a Multnomah County one books with that account's own service
    type, like the MCHD batch's rows without a plan), and CareOregon's questions are taken out of the request."""
    fields = req.get("fields") or {}
    if not (names_careoregon(text) or CAREOREGON.search(req.get("account", "")) or fields.get(CAREOREGON_LABELS["ohp"])):
        if isinstance(req.get("fields"), dict):
            for label in CAREOREGON_LABELS.values():
                req["fields"].pop(label, None)
        return None
    consumer = req.get("consumer") or {}
    first, last = consumer.get("first", ""), consumer.get("last", "")
    if not first and fields.get(CAREOREGON_LABELS["first"]):
        first, last = fields.get(CAREOREGON_LABELS["first"], ""), fields.get(CAREOREGON_LABELS["last"], "")
    dob = None
    for cand in (consumer.get("dob", ""), fields.get(CAREOREGON_LABELS["dob"], "")):
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y"):
            try:
                dob = datetime.strptime(cand.strip(), fmt).date()
                break
            except (ValueError, AttributeError):
                continue
        if dob:
            break
    member = re.sub(r"\s", "", fields.get(CAREOREGON_LABELS["ohp"], "") or "").upper()
    if not mchd.MEDICAID.match(member):   # a CPT/billing code isn't an OHP id; the OHP id is found in HealthTrio
        if member:
            req["notes"] = (req.get("notes", "") + f"\nBilling code given: {member}.").strip()
            fields.pop(CAREOREGON_LABELS["ohp"], None)
        member = ""
    dental = bool(re.search(r"\bdental|dentist|orthodont", text, re.I)) or "dental" in (fields.get(CAREOREGON_LABELS["care"], "") or "").lower()
    first_date = next((d for d in req.get("dates") or [] if d), "")
    try:
        asof = datetime.strptime(first_date, "%Y-%m-%d").date() if first_date else date.today()
    except ValueError:
        asof = date.today()
    result: dict = {"client": f"{first} {last}".strip(), "asof": asof.isoformat(), "member": member, "status": "", "how": "", "plan": "", "note": ""}
    agency = fields.get(CAREOREGON_LABELS["agency"]) or ("" if CAREOREGON.search(req.get("account", "")) else req.get("account", ""))
    try:
        cov = services.healthtrio.lookup(member, asof, last, dob, dental)
    except healthtrio.NotSignedIn as exc:   # its sentence says which: no window, no HealthTrio tab, the session ended
        result.update(status="not checked", note=f"HealthTrio: {exc}")
        cov = None
    except Exception as exc:  # noqa: BLE001
        result.update(status="not checked", note=f"HealthTrio lookup failed: {exc}")
        cov = None
    if cov:
        result.update(status=cov.get("status", ""), how=cov.get("how", ""), plan=cov.get("plan", ""),
                      member=cov.get("member_id") or member, found=f"{cov.get('first', '')} {cov.get('last', '')}".strip())
    active = bool(cov and cov.get("status") == "active")
    if True:   # billed through CareOregon: always booked on CareOregon Networks; the flag says what the coverage check found
        req["account"] = CAREOREGON_ACCOUNT
        plain = (req.get("language_to", "") in mchd.PLAIN_SERVICE_LANGUAGES
                 or (req.get("language_to", "") in mchd.PLAIN_IF_FEMALE and str(req.get("gender", "")).startswith("Female")))
        fields = dict(fields)
        fields.update({k: v for k, v in {
            CAREOREGON_LABELS["agency"]: agency, CAREOREGON_LABELS["first"]: first, CAREOREGON_LABELS["last"]: last,
            CAREOREGON_LABELS["ohp"]: result["member"], CAREOREGON_LABELS["plan"]: result["plan"],
            CAREOREGON_LABELS["dob"]: f"{dob:%m/%d/%Y}" if dob else fields.get(CAREOREGON_LABELS["dob"], ""),
            CAREOREGON_LABELS["care"]: fields.get(CAREOREGON_LABELS["care"]) or ("Dental" if dental else "Physical"),
            CAREOREGON_LABELS["setting"]: fields.get(CAREOREGON_LABELS["setting"]) or ("Telehealth" if req.get("mode") in ("third_party", "telephonic") else "Office Outpatient"),
        }.items() if v})
        req["fields"] = fields
        result["query"] = {"service_type": mchd.SERVICE_PLAIN if plain else mchd.SERVICE_COA,
                           "interpreter_priority": mchd.PRIORITY_REGULAR if plain else mchd.PRIORITY_SPECIAL,
                           **({} if plain else {"interpreter_special": newform.SCHEDULER_INITIALS})}
        if active:
            flags.insert(0, f"CareOregon coverage active on {asof:%m/%d/%Y}: {result['plan']} (found by {result['how']}); booked on {CAREOREGON_ACCOUNT}.")
        elif cov is None:
            flags.insert(0, f"CareOregon request, coverage NOT verified: {result['note']} Booked on {CAREOREGON_ACCOUNT} meanwhile.")
        else:
            result["note"] = f"No active CareOregon coverage on {asof:%m/%d/%Y} ({cov.get('status')}, searched by {cov.get('how')})."
            flags.insert(0, result["note"] + f" Booked on {CAREOREGON_ACCOUNT} as a CareOregon request; check the member details "
                            "(name, date of birth, OHP id) with the requester before saving.")
    log_lookup(log_key, f"careoregon {result['status']}")
    return result
