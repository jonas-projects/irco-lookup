"""The shared helpers in localapp/core: how times and text are written, Boostlingo's numbers by name, and the
files kept in the data folder (their text is a format other code and older copies of the app read; on Windows
the lines end the way Windows text files do, as they always have)."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from core import ids, store
from core.text import address_tokens, is_sign_language, name_tokens, text
from core.timefmt import PACIFIC, clock, fmt_duration, fmt_time, parse_utc, zone


# --- times ----------------------------------------------------------------------------------------

def test_parse_utc():
    assert parse_utc("2026-12-04T15:25:00Z") == datetime(2026, 12, 4, 15, 25, tzinfo=timezone.utc)
    assert parse_utc("2026-12-04T15:25:00") == datetime(2026, 12, 4, 15, 25, tzinfo=timezone.utc), "no zone means UTC"
    assert parse_utc("2026-12-04T07:25:00-08:00") == datetime(2026, 12, 4, 15, 25, tzinfo=timezone.utc)
    assert parse_utc("") is None and parse_utc(None) is None and parse_utc("soon") is None


def test_zone_falls_back_to_pacific():
    assert str(zone("America/Denver")) == "America/Denver"
    assert str(zone(None)) == str(zone("")) == str(zone("Not/AZone")) == PACIFIC == "America/Los_Angeles"


def test_how_a_time_is_written():
    at = parse_utc("2026-12-04T15:25:00Z")
    assert clock(at.astimezone(zone(PACIFIC))) == "7:25 AM"
    assert clock(datetime(2026, 12, 4, 12, 5)) == "12:05 PM" and clock(datetime(2026, 12, 4, 0, 0)) == "12:00 AM"
    assert fmt_time(at, zone(PACIFIC)) == "Fri, Dec 4, 2026 · 7:25 AM"
    assert fmt_time(at, zone("America/New_York")) == "Fri, Dec 4, 2026 · 10:25 AM"


@pytest.mark.parametrize("value, written", [("PT1H", "1 hr"), ("PT1H15M", "1 hr 15 min"), ("PT45M", "45 min"), ("P1DT2H", "26 hr"),
                                            ("PT0M", "0 min"), ("PT0S", "PT0S"), ("PT30M12.5S", "30 min"), ("", ""), (None, ""), ("two hours", "two hours")])
def test_fmt_duration(value, written):
    assert fmt_duration(value) == written


# --- text -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("value, shown", [(None, ""), (True, "Yes"), (False, "No"), ("  padded  ", "padded"), (42, "42"),
                                          (["a", None, "b"], "a, b"), ({"displayName": "Shown", "name": "Not shown"}, "Shown"),
                                          ({"name": "Named"}, "Named"), ({"value": 7}, "7"), ({}, "")])
def test_text(value, shown):
    assert text(value) == shown


def test_names_and_addresses_compare_without_accents_or_spelling():
    assert name_tokens("José Pérez-López") == ["jose", "perez", "lopez"]
    assert name_tokens(None) == []
    assert address_tokens("100 Example Street, Portland, OR 97201, USA") == ["100", "example", "st", "portland", "or", "97201"]
    assert address_tokens("100 Example St.") == ["100", "example", "st"]
    assert address_tokens("") == [] and address_tokens(None) == []


@pytest.mark.parametrize("name, sign", [("American Sign Language (ASL)", True), ("Certified Deaf Interpreter (CDI)", True), ("asl", True),
                                        ("Spanish", False), ("", False), (None, False)])
def test_is_sign_language(name, sign):
    assert is_sign_language(name) is sign


# --- Boostlingo's numbers ---------------------------------------------------------------------------

def test_the_states_keep_boostlingos_numbers():
    assert (ids.DRAFT_APPROVAL, ids.NEW, ids.BROADCASTED, ids.CONFIRM, ids.SCHEDULED, ids.IN_PROGRESS, ids.COMPLETED, ids.CANCELED,
            ids.ARCHIVED) == (1, 2, 3, 4, 5, 6, 7, 8, 9)
    assert ids.NOT_BROADCAST == {1, 2} and ids.OPEN == {3, 4} and ids.NEEDS_ATTENTION == {1, 2, 3, 4} and ids.COVERED == {5, 6, 7}
    assert ids.CREATED_EVENTS == {1, 35}
    assert ids.ONSITE_TYPES == {1, 4, 5, 8} and ids.VIDEO_TYPES == {2, 6} and ids.PHONE_TYPES == {3, 7} and ids.THIRD_PARTY == 9


def test_the_recorded_translation_types_agree(boostlingo):
    """The names in core/ids.py against the list Boostlingo itself sends (the scrubbed fixture)."""
    by_id = {t["id"]: t["name"] for t in boostlingo.dictionaries()["translationTypes"]}
    assert by_id[ids.ONSITE_CONSECUTIVE] == "Onsite Consecutive" and by_id[ids.ONSITE_SIMULTANEOUS] == "Onsite Simultaneous"
    assert by_id[ids.ONSITE_WHISPER] == "Onsite Whisper" and by_id[ids.ONSITE] == "Onsite"
    assert by_id[ids.VIDEO] == "Scheduled Video Interpreting" and by_id[ids.PHONE] == "Scheduled Telephonic"
    assert by_id[ids.THIRD_PARTY] == "Third Party Platform"


# --- files in the data folder -----------------------------------------------------------------------

def test_a_json_file_is_written_whole_and_in_the_old_format(tmp_path):
    path = tmp_path / "new-folder" / "broadcasts.json"
    items = [{"id": "1-1", "label": "Señor · 9:00", "status": "pending"}]
    store.write_json(path, items)
    assert path.read_text(encoding="utf-8") == json.dumps(items, ensure_ascii=False, indent=1)
    assert not path.with_suffix(".tmp").exists(), "the half-written copy is gone once the file is in place"
    assert store.read_list(path) == items


def test_reading_is_forgiving(tmp_path):
    missing, broken, wrong = tmp_path / "missing.json", tmp_path / "broken.json", tmp_path / "wrong.json"
    broken.write_text("{not json", encoding="utf-8")
    wrong.write_text('{"a": 1}', encoding="utf-8")
    assert store.read_list(missing) == store.read_list(broken) == store.read_list(wrong) == []
    assert store.read_dict(missing) == store.read_dict(broken) == {} and store.read_dict(wrong) == {"a": 1}
    mixed = tmp_path / "mixed.json"
    mixed.write_text('[{"a": 1}, "not an object", 3]', encoding="utf-8")
    assert store.read_list(mixed) == [{"a": 1}]


def test_lines_are_added_read_and_changed(tmp_path):
    path = tmp_path / "saved.jsonl"
    assert store.read_lines(path) == [] and store.update_lines(path, lambda e: True, {"x": 1}) is False
    store.append_line(path, {"id": 1, "subject": "Señor"})
    store.append_line(path, {"id": 2})
    assert path.read_text(encoding="utf-8") == '{"id": 1, "subject": "Señor"}\n{"id": 2}\n'
    with path.open("a", encoding="utf-8") as f:
        f.write("a line that is not json\n")
    assert store.read_lines(path) == [{"id": 1, "subject": "Señor"}, {"id": 2}]

    assert store.update_lines(path, lambda e: e["id"] == 2, {"broadcast": 5}) is True
    assert path.read_text(encoding="utf-8") == '{"id": 1, "subject": "Señor"}\n{"id": 2, "broadcast": 5}\na line that is not json\n'
    before = path.read_bytes()
    assert store.update_lines(path, lambda e: e["id"] == 99, {"broadcast": 5}) is False and path.read_bytes() == before


# --- the app's own files through them ---------------------------------------------------------------

def test_saved_entries_newest_first_and_updated_by_id(app_module, home):
    from appointments import saved
    saved.record_saved({"id": 800001, "number": "1000000000001"})
    saved.record_saved({"id": 800002, "number": "1000000000002"})
    assert [e["id"] for e in saved.saved_entries()] == [800002, 800001]
    assert saved.update_saved(800001, subject="A new subject") is True and saved.update_saved(9, subject="x") is False
    assert saved.saved_entries()[1] == {"id": 800001, "number": "1000000000001", "subject": "A new subject"}


def test_a_broadcast_is_queued_and_canceled(app_module, home):
    due = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    from appointments import queue
    got = queue.schedule_broadcast(800001, "1000000000001", "Mon Jan 7 · Spanish", "Example School Program", due, "Sam Sample")
    item, = queue.queued_broadcasts()
    assert got["scheduled"] and item["status"] == "pending" and item["due"] == due and item["requested"] == "Sam Sample"
    assert json.loads(queue.BROADCAST_FILE.read_text(encoding="utf-8")) == [item]
    assert queue.cancel_broadcast(item["id"]) is True and queue.queued_broadcasts()[0]["status"] == "canceled"
    assert queue.cancel_broadcast(item["id"]) is False, "only a pending one can be canceled"


def test_the_lookup_log_gets_one_line_each(home):
    import settings
    from core.audit import log_lookup
    log_lookup("1000000000001", "found")
    log_lookup("save:800001", "saved")
    lines = settings.LOG_FILE.read_text(encoding="utf-8").splitlines()
    assert [line.split("\t")[1:] for line in lines] == [["1000000000001", "found"], ["save:800001", "saved"]]


# --- the unit inside an address ---------------------------------------------------------------------

@pytest.mark.parametrize("address, rest, unit", [
    ("100 Example St Apt 12", "100 Example St", "Apt 12"),
    ("100 Example St, Apt 12, Portland, OR 97201", "100 Example St, Portland, OR 97201", "Apt 12"),
    ("100 NE 122nd Ave #12 Portland OR", "100 NE 122nd Ave Portland OR", "#12"),
    ("100 Example St Bldg C, Apt 12, Gresham", "100 Example St, Gresham", "Bldg C, Apt 12"),
    ("Example Clinic, 100 Example St, Suite 210, Portland", "Example Clinic, 100 Example St, Portland", "Suite 210"),
    ("100 Example St apt. #4B, Portland", "100 Example St, Portland", "apt. #4B"),
    ("100 Example St Apt B", "100 Example St", "Apt B"),
    ("100 Example St, 3rd Floor", "100 Example St", "3rd Floor"),
    ("100 Example St Space 14", "100 Example St", "Space 14"),
    ("100 Example St\nUnit 5", "100 Example St", "Unit 5"),
    # not units: a building's name before its street number, a street called Unit, a state and ZIP, no street number at all
    ("Example Building 501 SE Main St", "Example Building 501 SE Main St", ""),
    ("100 Unit Rd, Salem, OR", "100 Unit Rd, Salem, OR", ""),
    ("Miami, FL 33101", "Miami, FL 33101", ""),
    ("Example Elementary School Room 12", "Example Elementary School Room 12", ""),
    ("100 Example St, Portland, OR 97201", "100 Example St, Portland, OR 97201", ""),
    ("", "", ""), (None, "", ""),
])
def test_split_unit(address, rest, unit):
    from core.text import split_unit
    assert split_unit(address) == (rest, unit)


def test_the_unit_an_email_writes_after_an_address():
    from core.text import unit_following
    body = "1) Language: Spanish\r\n2) Location: 100 NE 122nd Ave Apt 207\r\n3) Date: 01/07/30\r\nSecond visit: 200 Example Ave, Unit 5"
    assert unit_following("100 NE 122nd Ave, Portland, OR 97230", body) == "Apt 207"
    assert unit_following("Example Clinic, 100 NE 122nd Ave, Portland", body) == "Apt 207", "a venue name in front doesn't matter"
    assert unit_following("200 Example Ave, Gresham", body) == "Unit 5", "each address gets the unit that follows it"
    assert unit_following("300 Other St", body) == "", "an address the email doesn't have"
    assert unit_following("100 Example St", "Come to 100 Example St. Please go to Room 4 after check-in.") == "", "a room mentioned later isn't the address's"
    assert unit_following("100 Example St", "100 Example St\nApt 3") == "", "nor is one on the next line"
    assert unit_following("", body) == "" and unit_following("100 Example St", "") == ""


# --- a phone number, and nothing else ------------------------------------------------------------------

@pytest.mark.parametrize("value", ["503-555-0100", "(503) 555-0100", "503.555.0100", "5035550100", "+1 503 555 0100", "1-503-555-0100",
                                   "503-555-0100 x12", "503-555-0100 ext. 12", "503-555-0100 or 971-555-0101", "503-555-0100 / 971-555-0101 x4",
                                   "+52 55 1234 5678"])
def test_a_phone_number(value):
    from core.text import is_phone
    assert is_phone(value)


@pytest.mark.parametrize("value", ["", None, "555-0100", "N/A", "see email", "requester1@example.org", "503-555-0100 (cell)",
                                   "call Sam 503-555-0100", "503-555-01000", "503-555-0100,", "0", "Requester One"])
def test_not_a_phone_number(value):
    from core.text import is_phone, phones
    assert not is_phone(value) and phones(value) == []


def test_two_spellings_of_one_number_are_the_same_number():
    from core.text import phone_key, phones
    assert phone_key("(503) 555-0100 x12") == phone_key("+1 503.555.0100") == "5035550100"
    assert phones("503-555-0100 or 971-555-0101 x4") == ["503-555-0100", "971-555-0101 x4"]


# --- the requester's phone in a description, and first names in a subject ------------------------------

def test_phone_numbers_found_in_a_text():
    from core.text import phones_in, requester_phones
    text_ = "Requester: Requester One (503) 555-0101\nMeeting link: https://zoom.us/j/5035550100?pwd=1\n\nNotes:\n- Call 971-555-0102 x4 on arrival."
    assert phones_in(text_) == ["(503) 555-0101", "971-555-0102 x4"], "a meeting id inside a link is not a phone number"
    assert requester_phones(text_) == ["(503) 555-0101"]
    assert requester_phones("Requester/Provider: Sam Sample, DPT 503-555-0101 or 971-555-0102") == ["503-555-0101", "971-555-0102"]
    assert requester_phones("Provider: Sam Sample 503-555-0101") == [] and requester_phones("") == [] and requester_phones(None) == []


@pytest.mark.parametrize("description, phone, result", [
    ("Requester: Requester One", "503-555-0101", "Requester: Requester One 503-555-0101"),
    ("Requester: Requester One 503-555-0101", "(503) 555-0101", "Requester: Requester One 503-555-0101"),        # there already, written another way
    ("Requester/Provider: Sam Sample, DPT\nFamily Contact: (971) 555-0102", "503-555-0101 x4",
     "Requester/Provider: Sam Sample, DPT 503-555-0101 x4\nFamily Contact: (971) 555-0102"),
    ("Requester: Requester One 971-555-0109", "503-555-0101", "Requester: Requester One 971-555-0109 or 503-555-0101"),
    ("Notes:\n- Park behind.", "503-555-0101", "Requester: 503-555-0101\nNotes:\n- Park behind."),
    ("", "503-555-0101", "Requester: 503-555-0101"),
    ("Requester: Requester One", "see email", "Requester: Requester One"),                                         # not a phone number
    ("Requester: Requester One", "", "Requester: Requester One"),
    ("Provider: Sam 971-555-0102\nRequester: Requester One", "503-555-0101", "Provider: Sam 971-555-0102\nRequester: Requester One 503-555-0101"),
])
def test_the_requesters_phone_goes_on_the_requester_line(description, phone, result):
    from core.text import with_requester_phone
    assert with_requester_phone(description, phone) == result


@pytest.mark.parametrize("subject, short", [
    ("In person at Example Hall for a visit | Requested: Sam Sample | Reminder Call Needed", "In person at Example Hall for a visit | Requested: Sam | Reminder Call Needed"),
    ("Zoom for a meeting | Requested: Sam Sample or Alex Q. Example | No Reminder Call Needed", "Zoom for a meeting | Requested: Sam or Alex | No Reminder Call Needed"),
    ("Requested: Sam Sample, Alex Example and Pat Example | Zoom", "Requested: Sam, Alex and Pat | Zoom"),
    ("Zoom for a meeting | Requested: Sam", "Zoom for a meeting | Requested: Sam"),
    ("In person for a meeting | Reminder Call Needed", "In person for a meeting | Reminder Call Needed"),
    ("", ""), (None, ""),
])
def test_a_subject_names_a_requested_interpreter_by_first_name(subject, short):
    from core.text import requested_first_names
    assert requested_first_names(subject) == short


LINKED = "**LINK in description** (only use this link)"


@pytest.mark.parametrize("subject, result", [
    ("In person MECP home visit | Reminder Call Needed", "In person MECP home visit | Reminder Call Needed 1 day before meeting"),
    ("In person MECP home visit | reminder call needed | Requested: Sam", "In person MECP home visit | Reminder Call Needed 1 day before meeting | Requested: Sam"),
    ("In person for a meeting | No Reminder Call Needed", "In person for a meeting | No Reminder Call Needed"),
    ("In person for a meeting | Reminder Call Needed 1 day before meeting", "In person for a meeting | Reminder Call Needed 1 day before meeting"),
    ("In person for a meeting | Reminder call needed to family a day before", "In person for a meeting | Reminder call needed to family a day before"),
    ("", ""), (None, ""),
])
def test_the_reminder_tag_says_when(subject, result):
    from core.text import with_reminder_tag
    assert with_reminder_tag(subject) == result


@pytest.mark.parametrize("subject, result", [
    ("Zoom for a parent meeting | Reminder Call Needed", f"Zoom: {LINKED} | a parent meeting | Reminder Call Needed"),
    ("Google Meet", f"Google Meet: {LINKED}"),
    ("75138-PPS | Zoom Simultaneous for a board meeting | No Reminder Call Needed", f"75138-PPS | Zoom: {LINKED} | Simultaneous | a board meeting | No Reminder Call Needed"),
    ("Virtual via Google Meet for MECP meeting", f"Google Meet: {LINKED} | MECP meeting"),
    ("Teams for a case meeting | Requested: Sam", f"Teams: {LINKED} | a case meeting | Requested: Sam"),
    ("Virtual for a meeting", f"Virtual: {LINKED} | a meeting"),
    (f"Zoom: {LINKED} | a meeting", f"Zoom: {LINKED} | a meeting"),                          # already there
    ("Virtual via Zoom: **LINK in description** / Reminder call needed", "Virtual via Zoom: **LINK in description** / Reminder call needed"),
    ("Teams (link to be provided) | a meeting", "Teams (link to be provided) | a meeting"),   # the link is still to come
    ("Parent education class | Reminder Call Needed", "Parent education class | Reminder Call Needed"),   # no platform named
    ("Zoomed-out planning session", "Zoomed-out planning session"),
])
def test_a_virtual_subject_says_to_use_the_link_in_the_description(subject, result):
    from core.text import with_link_part
    assert with_link_part(subject) == result


def test_the_phone_a_requester_made_appointment_gets_in_its_description():
    review = pytest.importorskip("created_review", reason="this copy has no Intake")
    assert review.requester_phone({"form_fields": {"Requester Tel #": "503.555.0101", "Meeting Link": "x"}, "requester_phone": "+19715550102"}) == "503.555.0101"
    assert review.requester_phone({"form_fields": {"Requester Tel #": "see email"}, "requester_phone": "+19715550102"}) == "971-555-0102", "else the profile's"
    assert review.requester_phone({"form_fields": {}, "requester_phone": ""}) == "" and review.requester_phone({}) == ""


# --- who calls whom on a telephonic appointment ---------------------------------------------------------

@pytest.mark.parametrize("words, says", [
    ("Interpreter please call requester at 503-555-0101 upon start time", True),
    ("Requester will call the interpreter at start time", True),
    ("Dial-in: 503-555-0199, code 1234", True),
    ("Interpreter calls the clinic at 503-555-0101", True),
    ("Please join the conference line", True),
    ("3-way call with the family", True),
    ("Telephonic for a call to arrange a home visit | Reminder Call Needed", False),      # the job is a call; the tag has the word
    ("Telephonic for a call | No Reminder Call Needed", False),
    ("Family Contact: 971-555-0102", False),
    ("Notes:\n- Call the family contact when you arrive.", False),
    ("Interpreter needed for a call about housing", False),
    ("", False), (None, False),
])
def test_what_says_who_calls_whom(words, says):
    from core.text import says_who_calls
    assert says_who_calls(words) is says


LINE = "Interpreter please call requester at 503-555-0102 upon start time"


@pytest.mark.parametrize("subject, description, phone, new_subject, new_description", [
    # nothing said: the line goes into both; in the subject before the reminder tag, in the description under the Requester line
    ("Telephonic for a call to arrange a home visit | Reminder Call Needed", "Requester: Requester Two 503-555-0102", "503-555-0102",
     f"Telephonic for a call to arrange a home visit | {LINE} | Reminder Call Needed", f"Requester: Requester Two 503-555-0102\n{LINE}"),
    # a request id in front, a requested interpreter and notes: each stays where it was
    ("75138-PPS | Telephonic for a parent call | Requested: Sam | No Reminder Call Needed", "Requester: Requester Two 503-555-0102\n\nNotes:\n- Speak slowly.",
     "503-555-0102", f"75138-PPS | Telephonic for a parent call | {LINE} | Requested: Sam | No Reminder Call Needed",
     f"Requester: Requester Two 503-555-0102\n{LINE}\n\nNotes:\n- Speak slowly."),
    ("Telephonic for a parent call", "", "503-555-0102", f"Telephonic for a parent call | {LINE}", LINE),
    # the requester's own arrangement stands, wherever it is written
    ("Telephonic for a parent call | Reminder Call Needed", "Requester: Requester Two\nDial-in: 503-555-0199, code 1234", "503-555-0102", None, None),
    ("Telephonic for a parent call | Requester will call the interpreter | Reminder Call Needed", "Requester: Requester Two 503-555-0102", "503-555-0102", None, None),
    # the line already in one of them is copied to the other as it is written there
    ("Telephonic for a parent call | Interpreter please call requester at 971-555-0109 upon start time | Reminder Call Needed", "Requester: Requester Two",
     "503-555-0102", None, "Requester: Requester Two\nInterpreter please call requester at 971-555-0109 upon start time"),
    # no number, nothing to say; and both already there
    ("Telephonic for a parent call | Reminder Call Needed", "Requester: Requester Two", "", None, None),
    ("Telephonic for a parent call | Reminder Call Needed", "Requester: Requester Two", "see email", None, None),
    (f"Telephonic for a parent call | {LINE} | Reminder Call Needed", f"Requester: Requester Two 503-555-0102\n{LINE}", "503-555-0102", None, None),
])
def test_the_call_line_goes_into_the_subject_and_the_description(subject, description, phone, new_subject, new_description):
    from core.text import with_call_line
    assert with_call_line(subject, description, phone) == (new_subject or subject, new_description or description)


def test_the_call_line_with_two_numbers_or_none():
    from core.text import call_line
    assert call_line("503-555-0101 or 971-555-0102") == "Interpreter please call requester at 503-555-0101 or 971-555-0102 upon start time"
    assert call_line("see email") == "" and call_line("") == "" and call_line(None) == ""


# --- the email telling a requester their own appointment was broadcast ------------------------------------

def test_the_requester_is_told_their_request_was_received_and_broadcast():
    review = pytest.importorskip("created_review", reason="this copy has no Intake")
    rec = {"requester": "Requester One", "requester_email": "requester1@example.org", "language_to": "Arabic",
           "date": "2030-01-04", "start": "9:00 AM", "end": "10:30 AM", "number": "1000000000003"}
    assert review.confirmation_email(rec, today=datetime(2030, 1, 1)) == {
        "to": "requester1@example.org", "subject": "Interpreter request received: Arabic, Jan 4",
        "body": "Hi Requester,\n\nWe have received your request for an Arabic interpreter on Friday, January 4, 9:00 AM to 10:30 AM "
                "(appointment 1000000000003), and have sent it out to our interpreters.\n\nThank you,"}
    asked = review.confirmation_email({**rec, "language_to": "Spanish"}, requested="Sam", today=datetime(2029, 6, 1))
    assert "a Spanish interpreter on Friday, January 4, 2030," in asked["body"] and asked["body"].endswith(
        "and have offered it to the interpreter you requested.\n\nThank you,"), "a requested interpreter, and next year's date"
    assert asked["subject"] == "Interpreter request received: Spanish, Jan 4, 2030"
    bare = review.confirmation_email({})
    assert bare == {"to": "", "subject": "Interpreter request received",
                    "body": "Hello,\n\nWe have received your request for an interpreter, and have sent it out to our interpreters.\n\nThank you,"}
