"""The New appointment page's paste box and the payload the form builds, end to end through the app's routes.

Each case pastes a request the way the intake skill writes it (.claude/skills/interpreter-request-intake), follows
the redirect to the form, and reads the form's state as the page script does (/new.json). What comes out is
compared with a file in tests/golden: the form's query string, what it could not match, what is still missing,
and the payload it would send to Boostlingo.

The golden files are the record of today's behaviour. A refactoring must leave them unchanged; a deliberate
change to a payload updates them, and the diff shows exactly what changed:

    $env:IRCO_UPDATE_GOLDEN = "1"; .venv/Scripts/python.exe -m pytest tests/test_new_appointment.py

Every person, address and phone number in the cases is made up.
"""

import json
import os
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

import fakes
import intake
import paste

GOLDEN = Path(__file__).resolve().parent / "golden"

BASE = {"account": fakes.ACCOUNT_NAME, "requester": fakes.REQUESTER["email"], "interpreters": 1, "language_from": "English"}

REQUESTS = {
    # one onsite booking. The address starts with the venue's name, as the skill writes it, so it is looked up as
    # a place: today the account's saved location is only picked when the address starts with its street number
    # (the "several_dates_and_rows" case).
    "onsite_single": {
        **BASE, "mode": "onsite", "interpretation": "consecutive", "language_to": "Spanish",
        "subject": "In person at Example Program Office for an IEP meeting | Reminder Call Needed 1 day before meeting",
        "dates": ["2030-01-07"], "start": "9:30 AM", "end": "10:45 AM",
        "address": "Example Program Office, 100 Example St, Portland, OR 97201",
        "consumer": {"type": "Person", "first": "Group meeting"},
        "description": "Requester: Requester One 503-555-0101\nFamily Contact: 503-555-0109",   # someone to make the reminder call to
        "fields": {"Requester Tel #": "503-555-0101"},
    },
    # an address nobody saved, a room, a named person with details, a gender preference, simultaneous
    "onsite_new_address": {
        **BASE, "mode": "onsite", "interpretation": "simultaneous", "language_to": "Vietnamese", "gender": "Female Preferred",
        "appointment_type": "Follow-Up",
        "subject": "+$1hr Travel Pay | In person Simultaneous at Example Hall for a workshop | No Reminder Call Needed",
        "dates": ["2030-01-08"], "start": "1:00 PM", "duration": "1:30",
        "address": "200 Example Ave, Gresham, OR 97030", "suite": "Room 12",
        "consumer": {"type": "Student", "first": "Alex", "last": "Example", "dob": "2015-03-04", "phone": "503-555-0142", "mrn": "000123"},
        "description": "Requester: Requester One 503-555-0101\n\nNotes:\n- Park behind the building.",
        "notes": "Travel: 28 min x 2 = 56 min, 1 hr minimum.",
        "fields": {"Requester Tel #": "503-555-0101", "Billing Code": "EX-100"},
    },
    # a virtual meeting on the requester's own link, broadcast to a requested interpreter after saving
    "third_party_link": {
        **BASE, "mode": "third_party", "language_to": "Russian", "broadcast": True, "requested_interpreter": "Sam Sample",
        "subject": "Zoom: **LINK in description** (only use this link) | a parent meeting | Requested: Sam Sample | Reminder Call Needed 1 day before meeting",
        "dates": ["2030-01-09"], "start": "3:00 PM", "end": "4:00 PM",
        "consumer": {"type": "Person", "first": "Alex Example and Sam Example"},
        "description": "Requester: Requester One 503-555-0101\nMeeting link: https://zoom.us/j/0000000000",
        "fields": {"Requester Tel #": "503-555-0101", "Meeting Link": "https://zoom.us/j/0000000000", "Will this meeting be recorded?": "No"},
    },
    # a phone call asked for 30 minutes: booked for the 1-hour minimum; a time zone and a requester found by name;
    # it will be recorded, and nobody is named as the consumer, so that is still missing
    "telephonic_short": {
        **BASE, "requester": "Requester Two", "mode": "telephonic", "language_to": "Somali", "timezone": "America/Denver",
        "subject": "Telephonic for a call to arrange a home visit | Reminder Call Needed 1 day before meeting",
        "dates": ["2030-01-10"], "start": "7:30 PM", "end": "8:00 PM",
        "description": "Requester: Requester Two 503-555-0102",
        "fields": {"Requester Tel #": "503-555-0102", "Will this meeting be recorded?": "Yes"},
    },
    # three dates, two interpreters each, and two more blocks: another time, and another language
    "several_dates_and_rows": {
        **BASE, "mode": "onsite", "interpretation": "consecutive", "language_to": "Spanish", "copies": 2,
        "subject": "In person at Example Program Office for conferences | No Reminder Call Needed",
        "dates": ["2030-01-14", "2030-01-15", "2030-01-16"], "start": "8:00 AM", "end": "11:30 AM",
        "address": "100 Example St, Portland, OR 97201",
        "consumer": {"type": "Person", "first": "Group meeting"},
        "description": "Requester: Requester One 503-555-0101",
        "fields": {"Requester Tel #": "503-555-0101"},
        "bookings": [{"dates": ["2030-01-14"], "start": "5:00 PM", "end": "7:30 PM"},
                     {"dates": ["2030-01-14"], "start": "5:00 PM", "end": "7:30 PM", "language_to": "Russian", "copies": 1}],
    },
    # names the page cannot match: an unknown requester, a language it has never heard of, a question the form lacks
    "things_it_cannot_match": {
        **BASE, "requester": "nobody@example.org", "mode": "onsite", "language_to": "Elvish",
        "subject": "In person for a meeting", "dates": ["2030-01-07", "not a date"], "start": "half past nine",
        "fields": {"Favourite colour": "Blue"},
    },
}


def golden(name: str, value) -> None:
    path = GOLDEN / f"{name}.json"
    text = json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if os.environ.get("IRCO_UPDATE_GOLDEN"):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    assert path.exists(), f"{path.name} is missing; run with IRCO_UPDATE_GOLDEN=1 and read what it writes"
    assert json.loads(path.read_text(encoding="utf-8")) == json.loads(text)


def paste_and_read(web, pasted) -> dict:
    """Paste into the box, follow the redirect, and read the form's state as the page script does."""
    answer = web.post("/new/paste", data={"payload": pasted if isinstance(pasted, str) else json.dumps(pasted)})
    assert answer.status_code == 303, answer.get_data(as_text=True)[:300]
    target = urlsplit(answer.headers["Location"])
    assert target.path == "/new"
    query = parse_qsl(target.query, keep_blank_values=True)
    assert web.get("/new?" + target.query).status_code == 200            # the page itself renders with it
    state = web.get("/new.json?" + target.query)
    assert state.status_code == 200, state.get_data(as_text=True)[:300]
    state = state.get_json()
    payloads = json.loads(state["payload_json"])
    return {"query": [[k, v] for k, v in query if k != "_left"], "left": [v for k, v in query if k == "_left"],
            "missing": state["missing"], "payloads": payloads if isinstance(payloads, list) else [payloads]}


@pytest.mark.parametrize("name", list(REQUESTS))
def test_a_pasted_request_fills_the_form(web, boostlingo, name):
    golden(name, paste_and_read(web, REQUESTS[name]))
    assert boostlingo.writes == [], "pasting and previewing must not write to Boostlingo"


def test_a_fenced_block_pastes_like_plain_json(web):
    plain = paste_and_read(web, REQUESTS["onsite_single"])
    fenced = paste_and_read(web, "```json\n" + json.dumps(REQUESTS["onsite_single"], indent=2) + "\n```")
    assert fenced == plain


@pytest.mark.parametrize("name", ["onsite_single", "onsite_new_address", "third_party_link", "telephonic_short"])
def test_a_copied_payload_pastes_back_to_the_same_payload(web, name):
    """The second paste format: a payload copied from the preview rebuilds the form that made it."""
    first = paste_and_read(web, REQUESTS[name])
    again = paste_and_read(web, first["payloads"][0])
    assert again["payloads"] == first["payloads"]


def test_several_copied_payloads_become_dates_copies_and_rows(web):
    first = paste_and_read(web, REQUESTS["several_dates_and_rows"])
    again = paste_and_read(web, first["payloads"])
    assert sorted(json.dumps(p, sort_keys=True) for p in again["payloads"]) == sorted(json.dumps(p, sort_keys=True) for p in first["payloads"])


def test_a_weekly_series_survives_the_round_trip(web):
    payload = paste_and_read(web, REQUESTS["onsite_single"])["payloads"][0]
    payload["recurrenceSettings"] = {"recurrenceId": 2, "recurrenceInterval": 1, "recurrenceUntil": None, "recurrenceAppointmentsNumber": 4,
                                     "daysOfWeek": 2 | 8, "dayOfMonth": None, "weekOfMonth": None}     # Mondays and Wednesdays, four times
    result = paste_and_read(web, payload)
    golden("weekly_series", result)
    assert result["payloads"][0]["recurrenceSettings"] == payload["recurrenceSettings"]


# --- what the box accepts -------------------------------------------------------------------------

@pytest.mark.parametrize("text, message", [
    ("", "Paste the request or payload first."),
    ("   ", "Paste the request or payload first."),
    ("not json", "That isn't valid JSON"),
    ('{"language_to": "Spanish"}', "doesn't look like a request"),
    ("[]", "doesn't look like a request"),
])
def test_what_the_box_refuses(web, boostlingo, text, message):
    answer = web.post("/new/paste", data={"payload": text})
    assert answer.status_code == 400
    assert message in answer.get_data(as_text=True).replace("&#39;", "'")
    assert boostlingo.writes == []


def test_kind_tells_a_payload_from_a_request():
    assert paste.kind({"account": "Example School Program"}) == "request"
    assert paste.kind({"startTime": "2030-01-07T17:30:00Z", "clientCompanyId": 1}) == "payload"
    assert paste.kind([{"startTime": "2030-01-07T17:30:00Z", "clientCompanyId": 1}]) == "payload"
    with pytest.raises(paste.PasteError):
        paste.kind({"startTime": "2030-01-07T17:30:00Z"})


def test_an_account_boostlingo_does_not_know(web, boostlingo):
    boostlingo.answer("GET", "/api/web/appointment/client-companies", {"items": [], "totalPages": 1, "totalItems": 0})
    answer = web.post("/new/paste", data={"payload": json.dumps({**BASE, "account": "No Such Account"})})
    assert answer.status_code == 400
    assert "resolve the account" in answer.get_data(as_text=True)


def test_dates_with_unequal_copies_are_said():
    """Three payloads: two identical ones on the first date, one on the second. The form's Copies is per date."""
    one = {"clientCompanyId": 4424, "translationTypeId": 1, "languageToId": 35, "timezone": "America/Los_Angeles",
           "startTime": "2030-01-14T16:00:00Z", "endTime": "2030-01-14T17:00:00Z"}
    other_day = {**one, "startTime": "2030-01-15T16:00:00Z", "endTime": "2030-01-15T17:00:00Z"}
    query, notes = paste.query_from_payload([one, dict(one), other_day])
    assert (query["dates"], query["copies"]) == ("2030-01-14,2030-01-15", 2)
    assert any("same number of identical appointments" in n for n in notes)
    query, notes = paste.query_from_payload([one, dict(one), other_day, dict(other_day)])
    assert (query["dates"], query["copies"], notes) == ("2030-01-14,2030-01-15", 2, [])


# --- "Will this meeting be recorded?" ---------------------------------------------------------------

RECORDED = [(6442, "Yes, records and sharing purposes"), (6443, "Yes, records to share as a training source"),
            (6444, "No this meeting is not recorded")]


@pytest.mark.parametrize("answer, option, left_over", [
    ("Yes", 6442, False), ("yes", 6442, False), ("Yes.", 6442, False), ("Y", 6442, False), ("Yes - it will be recorded", 6442, False),
    ("Yes, training", 6443, False), ("Yes, records to share as a training source", 6443, False),
    ("Yes, records and sharing purposes", 6442, False),
    ("No", 6444, False), ("no", 6444, False), ("No this meeting is not recorded", 6444, False), ("Not stated", 6444, False),
    ("Maybe", 6444, True), ("Ask the requester", 6444, True),
])
def test_the_recorded_answer(answer, option, left_over):
    import intake
    report = intake.Report()
    assert intake.recorded_option(RECORDED, answer, "Will this meeting be recorded?", report) == option
    assert bool(report.left) is left_over, report.left


def test_the_fixtures_form_has_the_recorded_options_the_cases_use(boostlingo):
    question = next(f for f in boostlingo.account_form(fakes.ACCOUNT_ID)["fields"] if f["fieldId"] == 3300)
    assert [(o["id"], o["name"]) for o in question["options"]] == RECORDED


def test_a_request_that_says_recorded_yes_is_saved_as_recorded(web):
    result = paste_and_read(web, REQUESTS["telephonic_short"])
    answers = {f["fieldId"]: f["value"] for f in result["payloads"][0]["fieldData"]}
    assert answers[3300] == 6442 and not [line for line in result["left"] if "recorded" in line]


def test_a_request_that_does_not_say_is_saved_as_not_recorded(web):
    result = paste_and_read(web, REQUESTS["onsite_single"])
    assert {f["fieldId"]: f["value"] for f in result["payloads"][0]["fieldData"]}[3300] == 6444


def test_a_one_answer_question_is_sent_as_one_option_id(web):
    """Boostlingo keeps a dropdown's answer as one option id and drops a list sent for it without an error: every
    booking saved with [6444] showed "Will this meeting be recorded?" unanswered until it was edited."""
    result = paste_and_read(web, REQUESTS["onsite_single"])
    sent = {f["fieldId"]: f["value"] for f in result["payloads"][0]["fieldData"]}
    assert isinstance(sent[3300], int)


# --- the apartment, unit, suite or room ---------------------------------------------------------------
# Boostlingo keeps it in the address's second line (addressLine2) and nowhere else; the location's "suite"
# property is not stored. An appointment saved with the unit in "suite" lost it.

def location_of(result: dict) -> dict:
    return result["payloads"][0]["location"]


def test_the_unit_is_saved_as_the_second_address_line(web):
    location = location_of(paste_and_read(web, REQUESTS["onsite_new_address"]))
    assert location["addressLine2"] == "Room 12" and location["suite"] is None
    assert location["addressLine1"] == "200 Example Ave", "the street line stays the street"


@pytest.mark.parametrize("address, suite, saved", [
    ("200 Example Ave Apt 12, Gresham, OR 97030", None, "Apt 12"),            # written inside the address
    ("200 Example Ave, Gresham, OR 97030 #12", None, "#12"),
    ("200 Example Ave Bldg C, Gresham, OR 97030", "Apt 12", "Bldg C, Apt 12"),  # one in the address, another in suite
    ("200 Example Ave Apt 12, Gresham, OR 97030", "Apt 12", "Apt 12"),          # the same one twice is said once
])
def test_a_unit_written_inside_the_address_is_not_lost(web, places, address, suite, saved):
    request = {**REQUESTS["onsite_new_address"], "address": address}
    if suite is None:
        request.pop("suite")
    else:
        request["suite"] = suite
    result = paste_and_read(web, request)
    assert location_of(result)["addressLine2"] == saved
    assert dict(result["query"])["suite"] == saved, "the box on the form shows what will be saved"
    assert "Apt" not in dict(result["query"])["place_q"] and "#" not in dict(result["query"])["place_q"], "the place is looked up without the unit"


def test_a_unit_typed_into_the_address_box_goes_to_its_own_box(web, places):
    """Without the page script: the typed text is sent as it is, with a suggestion picked. The place has no unit."""
    query = dict(paste_and_read(web, REQUESTS["onsite_new_address"])["query"])
    query.pop("suite")
    query["place_q"] = "200 Example Ave Apt 7, Gresham, OR 97030"
    state = web.get("/new.json", query_string=query).get_json()
    assert json.loads(state["payload_json"])["location"]["addressLine2"] == "Apt 7"
    assert state["suite"] == "Apt 7" and any("Apt 7" in note for note in state["notes_list"]), "the page fills the box and says so"


def test_the_address_suggestions_set_a_typed_unit_aside(web):
    answer = web.get("/new/places.json", query_string={"q": "200 Example Ave Apt 7", "account": fakes.ACCOUNT_ID, "onsite": "1"}).get_json()
    assert answer["unit"] == "Apt 7"
    plain = web.get("/new/places.json", query_string={"q": "200 Example Ave", "account": fakes.ACCOUNT_ID, "onsite": "1"}).get_json()
    assert plain["unit"] == "" and answer["suggestions"] == plain["suggestions"], "the places are looked up without the unit"


def test_a_saved_location_keeps_its_own_second_line_unless_one_is_typed(web, boostlingo):
    saved = paste_and_read(web, REQUESTS["several_dates_and_rows"])
    assert location_of(saved)["companyAccountLocationId"] and location_of(saved)["addressLine2"] is None
    typed = paste_and_read(web, {**REQUESTS["several_dates_and_rows"], "suite": "Room 3"})
    assert location_of(typed)["companyAccountLocationId"] and location_of(typed)["addressLine2"] == "Room 3"


def test_an_older_copied_payload_with_the_unit_in_suite_still_fills_the_box():
    old = {"clientCompanyId": 4424, "translationTypeId": 1, "languageToId": 35, "timezone": "America/Los_Angeles",
           "startTime": "2030-01-14T16:00:00Z", "endTime": "2030-01-14T17:00:00Z",
           "location": {"placeId": "fake-place-1", "displayName": "200 Example Ave, Gresham, OR 97030, USA", "suite": "Room 12", "addressLine2": None}}
    assert paste.query_from_payload([old])[0]["suite"] == "Room 12"
    new = {**old, "location": {**old["location"], "suite": None, "addressLine2": "Apt 4"}}
    assert paste.query_from_payload([new])[0]["suite"] == "Apt 4"


# --- the requester's phone question takes a phone number only ------------------------------------------

PHONE = "cf_1307"     # "Requester Tel #" on the fixture's form


def form_state(web, request: dict, **changes) -> dict:
    query = dict(paste_and_read(web, request)["query"])
    query.update(changes)
    return web.get("/new.json", query_string=query).get_json()


@pytest.mark.parametrize("typed", ["503-555-0101", "(503) 555-0101 x12", "503-555-0101 or 971-555-0102"])
def test_a_phone_number_is_saved_as_typed(web, typed):
    state = form_state(web, REQUESTS["onsite_single"], **{PHONE: typed})
    answers = {f["fieldId"]: f["value"] for f in json.loads(state["payload_json"])["fieldData"]}
    assert answers[1307] == typed and state["invalid"] == [] and not [m for m in state["missing"] if "Tel" in m]


@pytest.mark.parametrize("typed", ["see email", "Requester One", "requester1@example.org", "555-0101", "503-555-0101 (cell)"])
def test_anything_else_in_the_phone_question_is_not_saved(web, boostlingo, typed):
    state = form_state(web, REQUESTS["onsite_single"], **{PHONE: typed})
    assert 1307 not in {f["fieldId"] for f in json.loads(state["payload_json"])["fieldData"]}
    assert state["invalid"] == [PHONE]
    needs = [m for m in state["missing"] if m.startswith("Requester Tel #")]
    assert needs == ["Requester Tel #: a phone number only, like 503-555-0123"]
    assert state["missing_targets"][needs[0]] == f"[name={PHONE}]", "the pill in the preview jumps to the box"
    # and Save refuses while it stands
    query = dict(paste_and_read(web, REQUESTS["onsite_single"])["query"])
    query[PHONE] = typed
    from urllib.parse import urlencode
    answer = web.post("/new/save", json={"query": urlencode(query)})
    assert answer.status_code == 400 and "phone number only" in answer.get_json()["error"] and boostlingo.writes == []


def test_a_request_whose_phone_answer_is_not_a_number_leaves_the_box_empty(web):
    result = paste_and_read(web, {**REQUESTS["onsite_single"], "description": "Requester: Requester One", "fields": {"Requester Tel #": "not provided"}})
    assert PHONE not in dict(result["query"]) and any("isn't a phone number" in line for line in result["left"])
    assert "Requester Tel #" in result["missing"], "the question is required on this form, so it is still asked for"


def test_the_phone_question_is_found_by_its_label():
    import newform
    for label in ("Requester Tel #", "Requester Tel#", "Requestor Phone", "requester telephone"):
        assert newform.is_phone_question(label), label
    for label in ("Meeting Link", "Billing Code", "Scheduler's Initial", "Consumer phone", "", None):
        assert not newform.is_phone_question(label), label


# --- the requester's phone is in the description as well as in the phone question ---------------------

def test_a_phone_given_only_in_the_question_is_added_to_the_description(web):
    result = paste_and_read(web, {**REQUESTS["onsite_single"], "description": "Requester: Requester One\n\nNotes:\n- Park behind the building."})
    assert result["payloads"][0]["description"] == "Requester: Requester One 503-555-0101\n\nNotes:\n- Park behind the building."
    answers = {f["fieldId"]: f["value"] for f in result["payloads"][0]["fieldData"]}
    assert answers[1307] == "503-555-0101"


def test_a_phone_given_only_in_the_description_fills_the_question(web):
    request = {**REQUESTS["onsite_single"], "description": "Requester/Provider: Requester One, DPT (503) 555-0101"}
    request.pop("fields")
    result = paste_and_read(web, request)
    answers = {f["fieldId"]: f["value"] for f in result["payloads"][0]["fieldData"]}
    assert answers[1307] == "(503) 555-0101" and "Requester Tel #" not in result["missing"]


def test_a_description_with_no_requester_line_gets_one(web):
    result = paste_and_read(web, {**REQUESTS["onsite_single"], "description": "Notes:\n- Park behind the building."})
    assert result["payloads"][0]["description"].startswith("Requester: 503-555-0101\nNotes:")


def test_the_form_says_when_the_phone_is_not_in_the_description(web):
    """A number typed or picked on the form later: the preview warns, and offers the description with it added."""
    state = form_state(web, REQUESTS["onsite_single"], **{PHONE: "971-555-0102"})
    assert any("971-555-0102" in w and "not in the description" in w for w in state["warnings"])
    assert state["fix_description"] == "Requester: Requester One 503-555-0101 or 971-555-0102\nFamily Contact: 503-555-0109" and state["fix_subject"] == ""
    assert state["fix_note"] == "The requester's phone is not in the description yet."
    same = form_state(web, REQUESTS["onsite_single"])
    assert same["fix_description"] == "" and same["fix_note"] == "" and not any("not in the description" in w for w in same["warnings"])
    invalid = form_state(web, REQUESTS["onsite_single"], **{PHONE: "see email"})
    assert invalid["fix_description"] == "", "text that is not a phone number is never put in the description"


# --- a requested interpreter: first name in the subject, full name for the broadcast ---------------------

def test_the_subject_names_a_requested_interpreter_by_first_name(web):
    result = paste_and_read(web, REQUESTS["third_party_link"])
    assert result["payloads"][0]["subject"] == "Zoom: **LINK in description** (only use this link) | a parent meeting | Requested: Sam | Reminder Call Needed 1 day before meeting"
    assert dict(result["query"])["requested"] == "Sam Sample", "the box the broadcast goes by keeps the full name"


def test_a_full_name_only_in_the_subject_is_kept_for_the_broadcast(web):
    request = dict(REQUESTS["third_party_link"])
    request.pop("requested_interpreter")
    request["subject"] = "Zoom: **LINK in description** (only use this link) | a parent meeting | Requested: Sam Sample or Alex Example | Reminder Call Needed 1 day before meeting"
    result = paste_and_read(web, request)
    assert result["payloads"][0]["subject"] == "Zoom: **LINK in description** (only use this link) | a parent meeting | Requested: Sam or Alex | Reminder Call Needed 1 day before meeting"
    assert dict(result["query"])["requested"] == "Sam Sample or Alex Example"


def test_a_pasted_subject_gets_the_teams_wording(web):
    request = dict(REQUESTS["third_party_link"], subject="Zoom for a parent meeting | Requested: Sam Sample | Reminder Call Needed")
    result = paste_and_read(web, request)
    assert result["payloads"][0]["subject"] == ("Zoom: **LINK in description** (only use this link) | a parent meeting | Requested: Sam "
                                                "| Reminder Call Needed 1 day before meeting")
    onsite = dict(REQUESTS["onsite_single"], subject="In person MECP home visit | Reminder Call Needed")
    assert paste_and_read(web, onsite)["payloads"][0]["subject"] == "In person MECP home visit | Reminder Call Needed 1 day before meeting"
    assert "link" not in paste_and_read(web, dict(REQUESTS["onsite_single"], subject="Zoom room 2 | a meeting"))["payloads"][0]["subject"].lower(), \
        "only a virtual appointment gets the link part"


def test_first_or_only_is_set_by_the_language_unless_chosen(web, monkeypatch):
    import settings
    query = dict(paste_and_read(web, REQUESTS["third_party_link"])["query"])        # Russian, broadcast, a requested interpreter
    state = web.get("/new.json", query_string=query).get_json()
    assert (state["requested_default"], state["requested_mode"]) == ("first", "first")
    assert dict(state["summary"])["After saving"].startswith("Broadcast first to Sam Sample, and to everyone else eligible 24 hours later"), "a booking weeks ahead waits a day"
    chosen = web.get("/new.json", query_string={**query, "requested_mode": "only"}).get_json()
    assert chosen["requested_mode"] == "only" and dict(chosen["summary"])["After saving"].startswith("Broadcast only to Sam Sample")
    monkeypatch.setattr(settings, "REQUESTED_ONLY_LANGUAGES", ["russian"])
    usual = web.get("/new.json", query_string=query).get_json()
    assert (usual["requested_default"], usual["requested_mode"]) == ("only", "only")
    kept = web.get("/new.json", query_string={**query, "requested_mode": "first"}).get_json()
    assert kept["requested_mode"] == "first" and kept["requested_default"] == "only"
    page = web.get("/new", query_string=query).get_data(as_text=True)
    assert 'name="requested_mode" value="first"' in page and 'name="requested_mode" value="only"' in page and "only them" in page


def test_the_wait_for_everyone_else_follows_the_date_on_the_form(web, monkeypatch):
    """The requested interpreter has a next-day booking for 3 hours and one a week or more away for a day; the page's
    refresh answer carries the wait, so the "First" choice and the save note change with the date."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    import settings
    monkeypatch.setattr(settings, "BROADCAST_EVENING_HOUR", 0)     # every hour is night: the follow-up waits for the morning
    query = dict(paste_and_read(web, REQUESTS["third_party_link"])["query"], broadcast_when="now")
    tomorrow = datetime.now(ZoneInfo("America/Los_Angeles")).date() + timedelta(days=1)
    soon = web.get("/new.json", query_string={**query, "dates": tomorrow.isoformat()}).get_json()
    assert soon["requested_hours"] == "3 hours" and "everyone else eligible 3 hours later" in dict(soon["summary"])["After saving"]
    later_on = web.get("/new.json", query_string={**query, "dates": (tomorrow + timedelta(days=3)).isoformat()}).get_json()
    assert "later (held to 8:00 AM, since that falls at night)" in dict(later_on["summary"])["After saving"]
    later = web.get("/new.json", query_string={**query, "dates": (tomorrow + timedelta(days=9)).isoformat()}).get_json()
    assert later["requested_hours"] == "24 hours"
    both = web.get("/new.json", query_string={**query, "dates": f"{tomorrow.isoformat()}, {(tomorrow + timedelta(days=9)).isoformat()}"}).get_json()
    assert both["requested_hours"] == "3 to 24 hours", "bookings that wait differently show the range"
    page = web.get("/new", query_string={**query, "dates": tomorrow.isoformat()}).get_data(as_text=True)
    assert '<span id="requested_hours">3 hours</span>' in page and 'data-hours="3 hours"' in page


def test_saving_passes_the_choice_and_the_name_to_the_broadcast(web, boostlingo):
    from urllib.parse import urlencode
    from appointments.saved import saved_entries
    boostlingo.answer("GET", "/api/web/appointment/interpreters", {"items": [
        {"id": 11, "requiredName": "Sam Sample", "blacklisted": True, "whitelisted": False, "unavailable": False},
        {"id": 12, "requiredName": "Alex Example", "blacklisted": False, "whitelisted": False, "unavailable": False}]})
    boostlingo.answer("GET", "/api/web/appointment/appointment", lambda q, body: {
        "id": q["appointmentId"], "accountUniqueId": 1000000000001, "appointmentStateId": 2, "appointmentStateName": "New",
        "startTime": "2030-01-09T23:00:00Z", "timezone": "America/Los_Angeles", "languageToId": 37, "clientCompanyName": fakes.ACCOUNT_NAME, "interpreters": []})
    query = dict(paste_and_read(web, REQUESTS["third_party_link"])["query"])
    answer = web.post("/new/save", json={"query": urlencode({**query, "requested_mode": "only"}), "acknowledge": True}).get_json()
    sent = answer["results"][0]["broadcast"]
    assert sent["ok"] and sent["mode"] == "only" and sent["banned_invited"] == ["Sam Sample"], sent
    actions = [payload["actionInterpreterIds"] for path, payload in boostlingo.writes if path == "/api/web/appointment/action"]
    assert actions == [[11]], "the requested interpreter is invited although banned for the account, and nobody else"
    entry = saved_entries()[0]
    assert entry["requested"] == "Sam Sample" and entry["requested_mode"] == "only"


def test_dont_invite_comes_from_the_request_and_is_kept_with_the_saved_booking(web, boostlingo):
    from urllib.parse import urlencode
    from appointments.saved import saved_entries
    query = dict(paste_and_read(web, {**REQUESTS["onsite_single"], "excluded_interpreters": ["Sam Sample", "Rheti Example"]})["query"])
    assert query["excluded"] == "Sam Sample, Rheti Example"
    page = web.get("/new", query_string=query).get_data(as_text=True)
    assert 'name="excluded" id="excluded" value="Sam Sample, Rheti Example"' in page and 'id="excluded_picks"' in page
    state = web.get("/new.json", query_string={**query, "broadcast": "1"}).get_json()
    assert dict(state["summary"])["After saving"].endswith("never to Sam Sample, Rheti Example")
    boostlingo.answer("GET", "/api/web/appointment/interpreters", {"items": [
        {"id": 11, "requiredName": "Sam Sample", "blacklisted": False, "whitelisted": False, "unavailable": False},
        {"id": 12, "requiredName": "Alex Example", "blacklisted": False, "whitelisted": False, "unavailable": False}]})
    boostlingo.answer("GET", "/api/web/appointment/appointment", lambda q, body: {
        "id": q["appointmentId"], "accountUniqueId": 1000000000001, "appointmentStateId": 2, "appointmentStateName": "New",
        "startTime": "2030-01-09T23:00:00Z", "timezone": "America/Los_Angeles", "languageToId": 37, "clientCompanyName": fakes.ACCOUNT_NAME, "interpreters": []})
    answer = web.post("/new/save", json={"query": urlencode({**query, "broadcast": "1", "broadcast_when": "now"}), "acknowledge": True}).get_json()
    sent = answer["results"][0]["broadcast"]
    assert sent["ok"] and sent["left_out"] == ["Sam Sample"] and "not invited, as Don't invite says: Sam Sample" in sent["said"]
    assert [p["actionInterpreterIds"] for path, p in boostlingo.writes if path == "/api/web/appointment/action"] == [[12]]
    assert saved_entries()[0]["excluded"] == "Sam Sample, Rheti Example", "every later broadcast of it reads this"
    assert "Don't invite: Sam Sample, Rheti Example" in web.get("/saved").get_data(as_text=True)


def test_the_save_step_says_how_many_would_be_invited_before_anything_is_created(web, boostlingo):
    query = {**dict(paste_and_read(web, REQUESTS["onsite_single"])["query"]), "broadcast": "1", "broadcast_when": "now"}
    payload = json.loads(web.get("/new.json", query_string=query).get_json()["payload_json"])
    payload = payload[0] if isinstance(payload, list) else payload
    boostlingo.day = [fakes.list_row(800001, 1000000000001, "2029-12-01T17:00:00Z", "2029-12-01T18:00:00Z", companyId=payload["clientCompanyId"],
                                     companyName=payload["clientCompanyName"], languageToId=payload["languageToId"], translationTypeId=payload["translationTypeId"])]
    boostlingo.answer("GET", "/api/web/appointment/interpreters", {"items": [
        {"id": 11, "requiredName": "Sam Sample", "blacklisted": False, "whitelisted": False, "unavailable": False},
        {"id": 12, "requiredName": "Alex Example", "blacklisted": True, "whitelisted": False, "unavailable": False}]})
    boostlingo.answer("GET", "/api/web/appointment/appointment", {"id": 800001, "interpreters": [{"id": 13, "name": "Pat Example"}]})
    page = web.get("/new", query_string=query).get_data(as_text=True)
    assert 'id="save_bc_preview"' in page and 'data-broadcast-preview="/new/broadcast-preview.json"' in page
    html = web.get("/new/broadcast-preview.json", query_string=query, headers={"Sec-Fetch-Site": "same-origin"}).get_json()["html"]
    assert "Broadcast: About 2 interpreters (1 banned left out), going by 1000000000001" in html
    assert boostlingo.writes == [], "nothing is created to count them"
    off = web.get("/new/broadcast-preview.json", query_string={**query, "broadcast": "0"}, headers={"Sec-Fetch-Site": "same-origin"}).get_json()
    assert off == {"html": ""}


def test_saving_flags_a_booking_only_the_placeholder_is_eligible_for(web, boostlingo):
    from urllib.parse import urlencode
    boostlingo.answer("GET", "/api/web/appointment/interpreters", {"items": [
        {"id": 19, "requiredName": "On-demand Interpreter Reservations", "blacklisted": False, "whitelisted": False, "unavailable": False}]})
    boostlingo.answer("GET", "/api/web/appointment/appointment", lambda q, body: {
        "id": q["appointmentId"], "accountUniqueId": 1000000000001, "appointmentStateId": 2, "appointmentStateName": "New",
        "startTime": "2030-01-09T23:00:00Z", "timezone": "America/Los_Angeles", "languageToId": 37, "clientCompanyName": fakes.ACCOUNT_NAME, "interpreters": []})
    query = {**dict(paste_and_read(web, REQUESTS["onsite_single"])["query"]), "broadcast": "1", "broadcast_when": "now"}
    result, = web.post("/new/save", json={"query": urlencode(query), "acknowledge": True}).get_json()["results"]
    assert result["ok"] and not result["broadcast"]["ok"] and result["broadcast"]["only_placeholder"] == ["On-demand Interpreter Reservations"]
    assert "Nobody is eligible but On-demand Interpreter Reservations" in result["broadcast"]["said"]
    assert [path for path, _ in boostlingo.writes] == [boostlingo.SAVE_PATH], "created, and nobody invited"


# --- Broadcast after creating is ticked to start with, and set for later in the evening and at night ------

TICKED = 'name="broadcast" value="1" id="broadcast" checked'
LATER = 'name="broadcast_when" value="later" checked'


def form_page(web, **changes) -> str:
    query = dict(paste_and_read(web, REQUESTS["onsite_single"])["query"])      # a request that says nothing about broadcasting
    query.update(changes)
    return web.get("/new", query_string=query).get_data(as_text=True)


def test_a_new_form_starts_with_broadcast_ticked(web, monkeypatch):
    import newform
    monkeypatch.setattr(newform, "after_hours", lambda now=None: False)
    page = form_page(web)
    assert TICKED in page and 'type="hidden" name="broadcast" value="0"' in page, "ticked, and the page can say when it is unticked"
    assert LATER not in page and 'name="broadcast_when" value="now" checked' in page, "by day it goes out right after saving"
    state = form_state(web, REQUESTS["onsite_single"])
    assert dict(state["summary"])["After saving"] == "Broadcast to every eligible interpreter except banned ones right after saving"


@pytest.mark.parametrize("said, ticked", [(["0"], False), (["0", "1"], True), ([""], False), (["1"], True)])
def test_the_form_says_whether_to_broadcast(web, said, ticked):
    """An unticked box sends the hidden 0, a ticked one 0 then 1. A value that is there but empty is off: the MCHD
    batch holds a group's later appointments back that way."""
    from werkzeug.datastructures import MultiDict
    query = MultiDict(paste_and_read(web, REQUESTS["onsite_single"])["query"])
    query.setlist("broadcast", said)
    page = web.get("/new", query_string=query).get_data(as_text=True)
    assert (TICKED in page) is ticked


def test_in_the_evening_and_at_night_the_broadcast_starts_out_as_later(web, monkeypatch):
    import newform
    monkeypatch.setattr(newform, "after_hours", lambda now=None: True)
    page = form_page(web)
    assert TICKED in page and LATER in page
    state = form_state(web, REQUESTS["onsite_single"])
    assert " at " in dict(state["summary"])["After saving"] and "right after saving" not in dict(state["summary"])["After saving"]
    assert LATER not in form_page(web, broadcast_when="now"), "a choice made on the form stands"


@pytest.mark.parametrize("hour, evening", [(17, False), (18, True), (23, True), (0, True), (7, True), (8, False), (12, False)])
def test_evening_is_six_to_eight(hour, evening):
    import newform
    from datetime import datetime
    assert newform.after_hours(datetime(2030, 1, 7, hour, 30)) is evening


def test_a_save_that_does_not_say_broadcasts_nothing(web, boostlingo, monkeypatch):
    """What is saved is what the page showed. A query without the box's value (a page left open from before the box
    was ticked by default, a script) is saved without a broadcast, and never set for later, whatever the hour."""
    import newform
    from urllib.parse import urlencode
    from appointments.queue import queued_broadcasts
    monkeypatch.setattr(newform, "after_hours", lambda now=None: True)
    query = dict(paste_and_read(web, REQUESTS["onsite_single"])["query"])
    assert "broadcast" not in query and "broadcast_when" not in query
    answer = web.post("/new/save", json={"query": urlencode(query), "acknowledge": True}).get_json()
    assert answer["results"][0]["ok"] and "broadcast" not in answer["results"][0]
    assert [path for path, _ in boostlingo.writes] == [boostlingo.SAVE_PATH] and queued_broadcasts() == []


def test_a_request_can_say_not_to_broadcast(web):
    off = dict(paste_and_read(web, {**REQUESTS["onsite_single"], "broadcast": False})["query"])
    assert off["broadcast"] == "0"
    assert TICKED not in web.get("/new", query_string=off).get_data(as_text=True)
    on = dict(paste_and_read(web, {**REQUESTS["onsite_single"], "broadcast": True})["query"])
    assert on["broadcast"] == "1"


# --- a telephonic appointment says who calls whom, in the subject and the description -----------------

CALL = "Interpreter please call requester at 503-555-0102 upon start time"


def test_a_telephonic_request_gets_the_call_line_in_both(web):
    result = paste_and_read(web, REQUESTS["telephonic_short"])
    payload = result["payloads"][0]
    assert payload["subject"] == f"Telephonic for a call to arrange a home visit | {CALL} | Reminder Call Needed 1 day before meeting"
    assert payload["description"] == f"Requester: Requester Two 503-555-0102\n{CALL}"


@pytest.mark.parametrize("change", [
    {"description": "Requester: Requester Two 503-555-0102\nDial-in: 503-555-0199, code 1234"},
    {"subject": "Telephonic for a call to arrange a home visit | Requester will call the interpreter upon start time | Reminder Call Needed 1 day before meeting"},
])
def test_an_arrangement_the_requester_asked_for_stands(web, change):
    request = {**REQUESTS["telephonic_short"], **change}
    payload = paste_and_read(web, request)["payloads"][0]
    assert payload["subject"] == request["subject"] and payload["description"] == request["description"]
    assert "please call requester" not in payload["subject"] + payload["description"]


def test_a_telephonic_request_without_a_phone_is_said(web):
    request = {**REQUESTS["telephonic_short"], "description": "Requester: Requester Two"}
    request["fields"] = {"Will this meeting be recorded?": "Yes"}
    result = paste_and_read(web, request)
    assert "please call" not in result["payloads"][0]["subject"]
    assert any("nothing says who calls whom" in line for line in result["left"])


def test_other_kinds_of_appointment_get_no_call_line(web):
    for name in ("onsite_single", "third_party_link"):
        payload = paste_and_read(web, REQUESTS[name])["payloads"][0]
        assert "please call requester" not in payload["subject"] + (payload["description"] or "")


def test_the_form_offers_the_call_line_once_the_phone_is_known(web):
    """Typed or picked on the form after the paste: the preview warns, and the fix under the phone box has both texts."""
    request = {**REQUESTS["telephonic_short"], "description": "Requester: Requester Two"}
    request["fields"] = {"Will this meeting be recorded?": "Yes"}
    state = form_state(web, request)
    assert any("nothing says who calls whom" in w for w in state["warnings"]) and state["fix_subject"] == "" and state["fix_description"] == ""
    state = form_state(web, request, **{PHONE: "503-555-0102"})
    assert state["fix_subject"] == f"Telephonic for a call to arrange a home visit | {CALL} | Reminder Call Needed 1 day before meeting"
    assert state["fix_description"] == f"Requester: Requester Two 503-555-0102\n{CALL}", "the phone on the Requester line, and the call line under it"
    assert state["fix_note"] == "The subject and description do not say who calls whom yet."
    assert any("should say who calls whom" in w for w in state["warnings"])
    done = form_state(web, request, **{PHONE: "503-555-0102", "subject": state["fix_subject"], "description": state["fix_description"]})
    assert done["fix_subject"] == done["fix_description"] == done["fix_note"] == "" and not any("who calls whom" in w for w in done["warnings"])


@pytest.mark.parametrize("consumer, description, keeps_tag", [
    ({"type": "Person", "first": "Client"}, "Requester: Requester One 503-555-0101", False),        # nobody to call
    ({"type": "Person", "first": "Client", "phone": "503-555-0109"}, "Requester: Requester One 503-555-0101", True),
    ({"type": "Person", "first": "Client"}, "Requester: Requester One 503-555-0101\nFamily Contact: 503-555-0109", True),
])
def test_an_in_person_request_keeps_the_reminder_tag_only_with_a_client_phone(web, consumer, description, keeps_tag):
    """A reminder call needs someone to call: an in-person request with no phone for the client or family (on the
    consumer, or a "Family Contact:" line) loses "Reminder Call Needed" from its subject."""
    request = dict(REQUESTS["onsite_single"], subject="In person MECP home visit | Reminder Call Needed", consumer=consumer,
                   description=description)
    subject = paste_and_read(web, request)["payloads"][0]["subject"]
    assert subject == ("In person MECP home visit | Reminder Call Needed 1 day before meeting" if keeps_tag else "In person MECP home visit")


def test_the_consumer_can_be_contacted_unless_the_box_is_unticked(web):
    """Interpreters make the reminder call, so "Can Contact?" starts ticked; the page script sends "0" when unticked."""
    read = paste_and_read(web, REQUESTS["onsite_single"])
    query = dict(read["query"])
    assert "c_can_contact" not in query, "the request said nothing about contact"
    assert read["payloads"][0]["consumer"]["canContact"] is True
    page = web.get("/new", query_string=query).get_data(as_text=True)
    assert 'id="c_can_contact" value="1" checked' in page
    unticked = json.loads(web.get("/new.json", query_string={**query, "c_can_contact": "0"}).get_json()["payload_json"])
    assert (unticked[0] if isinstance(unticked, list) else unticked)["consumer"]["canContact"] is False


def test_the_pm_notes_raise_no_warnings(web):
    """Interpreters never see the PM notes: a drive time ("leave at 5:00 AM") or a link written there is no warning.
    The same text in the description is."""
    query = dict(paste_and_read(web, REQUESTS["onsite_single"])["query"])
    text = "Leave at 5:00 AM. Directions: https://maps.example.org/dir/1"
    in_notes = web.get("/new.json", query_string={**query, "notes": text}).get_json()["warnings"]
    assert not any("The text mentions" in w or "meeting link in it" in w for w in in_notes), in_notes
    in_description = web.get("/new.json", query_string={**query, "description": query["description"] + "\n" + text}).get_json()["warnings"]
    assert any("The text mentions 5:00 AM" in w for w in in_description) and any("meeting link in it" in w for w in in_description)


def test_a_requests_notes_go_to_local_notes_and_never_to_boostlingo(web):
    """The request's notes (travel, billing) fill Local notes, which the page shows and the payload leaves out;
    Notes for PM stays empty until the scheduler types in it."""
    read = paste_and_read(web, REQUESTS["onsite_new_address"])
    query = dict(read["query"])
    assert query["local_notes"] == REQUESTS["onsite_new_address"]["notes"] and "notes" not in query
    assert read["payloads"][0]["notes"] is None
    assert REQUESTS["onsite_new_address"]["notes"] not in json.dumps(read["payloads"])
    page = web.get("/new", query_string=query).get_data(as_text=True)
    assert f'id="local_notes" placeholder="Local notes" aria-describedby="local_notes_hint">{REQUESTS["onsite_new_address"]["notes"]}</textarea>' in page
    typed = json.loads(web.get("/new.json", query_string={**query, "notes": "Typed by hand."}).get_json()["payload_json"])
    assert (typed[0] if isinstance(typed, list) else typed)["notes"] == "Typed by hand."


def test_local_notes_are_kept_with_the_saved_booking_and_shown_on_saved(web, boostlingo):
    """Saving keeps the Local notes in saved.jsonl, never in what is sent, and the Saved page shows them."""
    from urllib.parse import urlencode
    from appointments.saved import saved_entries
    notes = "Travel (made up): 28 min x 2\nDirections: https://maps.example.org/dir/1"
    query = {**dict(paste_and_read(web, REQUESTS["onsite_single"])["query"]), "local_notes": notes, "broadcast": "0"}
    answer = web.post("/new/save", json={"query": urlencode(query), "acknowledge": True}).get_json()
    assert all(r["ok"] for r in answer["results"]), answer
    assert notes not in json.dumps(boostlingo.writes) and "made up" not in json.dumps(boostlingo.writes)
    assert saved_entries()[0]["local_notes"] == notes
    page = web.get("/saved").get_data(as_text=True)
    assert "<summary>Local notes</summary>" in page and "Travel (made up): 28 min x 2" in page
    # nothing typed: no key in the record
    web.post("/new/save", json={"query": urlencode({**query, "local_notes": ""}), "acknowledge": True})
    assert "local_notes" not in saved_entries()[0]


def test_the_reminder_rule_leaves_other_appointments_alone():
    """Only an in-person subject loses the tag; "No Reminder Call Needed" is never touched."""
    assert intake.without_unreachable_reminder({"comm": "third", "subject": "Zoom for a meeting | Reminder Call Needed"}) \
        == "Zoom for a meeting | Reminder Call Needed"
    assert intake.without_unreachable_reminder({"comm": "onsite", "subject": "In person for a meeting | No Reminder Call Needed"}) \
        == "In person for a meeting | No Reminder Call Needed"


def test_the_form_says_a_preferred_gender_goes_first_and_a_required_one_only(web):
    query = {k: v for k, v in dict(paste_and_read(web, REQUESTS["third_party_link"])["query"]).items() if k != "requested"}
    preferred = web.get("/new.json", query_string={**query, "gender": "4", "broadcast_when": "now"}).get_json()
    assert dict(preferred["summary"])["After saving"].startswith("Broadcast first to female interpreters, and to everyone else eligible ")
    assert preferred["broadcast_all"].startswith("female interpreters first, and everyone else eligible ")
    required = web.get("/new.json", query_string={**query, "gender": "1", "broadcast_when": "now"}).get_json()
    assert dict(required["summary"])["After saving"] == "Broadcast to every eligible male interpreter except banned ones right after saving"
    assert required["broadcast_all"] == "all eligible male interpreters (banned ones skipped)"
    page = web.get("/new", query_string={**query, "gender": "1"}).get_data(as_text=True)
    assert 'data-all="all eligible male interpreters (banned ones skipped)"' in page


def test_the_picked_interpreters_ride_with_the_form(web):
    query = dict(paste_and_read(web, REQUESTS["third_party_link"])["query"])        # requested: Sam Sample
    page = web.get("/new", query_string={**query, "requested_ids": "11, 14"}).get_data(as_text=True)
    assert 'name="requested_ids" id="requested_ids" value="11,14"' in page and 'data-interpreters="/new/interpreters.json"' in page
    alone = web.get("/new", query_string={**{k: v for k, v in query.items() if k != "requested"}, "requested_ids": "11"}).get_data(as_text=True)
    assert 'id="requested_ids" value=""' in alone, "picks without a name in the box mean nothing"
