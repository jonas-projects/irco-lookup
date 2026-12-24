"""Walk-in forms: the rules that turn a clinic's sheet into the appointment to create (localapp/walkin.py), and the
pieces they share with the MCHD batch (localapp/mchd.py).

The clinics are the county's own, from mchd.CLINICS. Every person, birth date, MRN and Medicaid ID is made up.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

import fakes
import mchd
import walkin
from test_mchd_batch import COA_QUESTIONS, MCHD_QUESTIONS, built, county   # noqa: F401  (test_walkin_page takes them from here)

NOW = datetime(2026, 12, 21, 10, 0)      # a Monday morning; the sheet below is for the Tuesday before
SHEET = {"clinic": "ECCPC", "date": "12/15/2026", "start": "4:30 PM", "end": "5:15 PM", "first": "Alex",
         "last": "Example", "dob": "01/02/1990", "medicaid": "AB123C4D", "mrn": "1234567", "language": "Spanish",
         "interpreter": "Sam Sample", "interpreter_id": 77, "signed": True}
ACTIVE = {"status": "active", "how": "member ID", "first": "Alex", "last": "Example", "dob": "01/02/1990", "member_id": "AB123C4D_XYZ",
          "plan": "Example Plan", "product": "Example Medical"}
NO_PLAN = {"status": "not found", "how": "member ID"}
EXPIRED = {"status": "expired", "how": "member ID", "first": "Alex", "last": "Example"}

MEDICAL, NON_CERTIFIED, MULTCO_PRIORITY, CAREOREGON_PRIORITY = mchd.SERVICE_MEDICAL, mchd.SERVICE_PLAIN, mchd.SERVICE_MCHD, mchd.SERVICE_COA
REGULAR, SPECIAL = mchd.PRIORITY_REGULAR, mchd.PRIORITY_SPECIAL


def sheet(coverage=NO_PLAN, **changes) -> dict:
    """The plan for the sheet above with these boxes changed, for the scheduler whose initials are XX."""
    form = {**SHEET, **changes}
    if coverage is not None:
        form["coverage"] = coverage
    return walkin.plan(form, "XX", NOW)


# --- The service type and the interpreter priority -------------------------------------------------------

@pytest.mark.parametrize("coverage, changes, account, prefix", [
    (ACTIVE, {}, mchd.COA_ACCOUNT, "CON"),
    (NO_PLAN, {}, mchd.MCHD_ACCOUNT, "MCHD"),
    (EXPIRED, {}, mchd.MCHD_ACCOUNT, "MCHD"),
    (ACTIVE, {"coverage_override": "MCHD"}, mchd.MCHD_ACCOUNT, "MCHD"),
])
def test_coverage_on_the_day_decides_the_account(coverage, changes, account, prefix):
    b = sheet(coverage, **changes)
    assert (b["query"]["account"], b["prefix"], b["problems"]) == (account, prefix, [])


@pytest.mark.parametrize("changes", [{}, {"simultaneous": True}, {"language": "Tigrinya"}, {"language": "American Sign Language"}])
def test_careoregon_is_never_a_priority_type(changes):
    b = sheet(ACTIVE, **changes)
    assert (b["service_type"], b["service_fallback"]) == (MEDICAL, NON_CERTIFIED)
    assert (b["query"]["service_type"], b["query"]["interpreter_priority"], b["query"]["interpreter_special"]) == (MEDICAL, REGULAR, "")
    assert CAREOREGON_PRIORITY not in (b["service_type"], b["service_fallback"]) and not b["priority_bonus"]


def test_multco_is_multco_priority_with_special_and_the_initials():
    b = sheet(NO_PLAN)
    assert (b["service_type"], b["service_fallback"], b["priority_bonus"]) == (MULTCO_PRIORITY, None, True)
    assert (b["query"]["service_type"], b["query"]["interpreter_priority"], b["query"]["interpreter_special"]) == (MULTCO_PRIORITY, SPECIAL, "XX")
    assert b["query"]["priority"] == REGULAR


@pytest.mark.parametrize("changes", [
    {"simultaneous": True},
    {"language": "American Sign Language"},                      # sign language is simultaneous work
    {"language": "Tigrinya"}, {"language": "Chin"}, {"language": "Haitian Creole"}, {"language": "Zomi"}, {"language": "Akateco"},
    {"language": "Chuukese"},
    {"language": "Chin (Zo, Zomi) - Zo"}, {"language": "Hakha Chin - Laiholh"}, {"language": "Trukese"},   # as Boostlingo lists some
])
def test_multco_without_the_priority_bonus(changes):
    b = sheet(NO_PLAN, **changes)
    assert b["problems"] == []
    assert (b["service_type"], b["service_fallback"], b["priority_bonus"]) == (MEDICAL, NON_CERTIFIED, False)
    assert (b["query"]["service_type"], b["query"]["interpreter_priority"], b["query"]["interpreter_special"]) == (MEDICAL, REGULAR, "")


@pytest.mark.parametrize("name, no_bonus", [
    ("Tigrinya - ትግርኛ", True), ("Chin", True), ("Falam Chin - Laiṭawng", True), ("Chin (Tedim) - Tedim", True), ("Zomi - Zomi", True),
    ("Akateco - Akatek, Acateco", True), ("Acateco", True), ("Chuukese - Trukese", True), ("Haitian Creole - Kreyòl ayisyen", True),
    ("French Creole", True),                                      # IRCO's own name for Haitian Creole
    ("Spanish - español", False), ("Chinese (Cantonese)", False), ("Kachin - Kachin", False), ("Chinanteco", False),
    ("Cape Verdean Creole - Kriolu", False), ("Guianese Creole French", False), ("", False),
])
def test_which_languages_earn_no_bonus(name, no_bonus):
    assert walkin.no_bonus_language(name) is no_bonus


def test_simultaneous_work_is_booked_as_simultaneous():
    assert sheet(NO_PLAN)["query"]["onsite_type"] == mchd.ONSITE_CONSECUTIVE
    assert sheet(NO_PLAN, simultaneous=True)["query"]["onsite_type"] == mchd.ONSITE_SIMULTANEOUS
    assert sheet(ACTIVE, language="American Sign Language")["query"]["onsite_type"] == mchd.ONSITE_SIMULTANEOUS


# --- Times, and nothing sent to interpreters -------------------------------------------------------------

def test_a_visit_is_booked_for_75_minutes_from_when_the_interpreter_arrived():
    b = sheet(NO_PLAN)                                                          # 4:30 PM to 5:15 PM on the sheet
    assert (b["query"]["dates"], b["query"]["start"], b["query"]["end"], b["query"]["time_mode"]) == ("2026-12-15", "16:30", "17:45", "end")
    assert (b["date"], b["weekday"], b["start"], b["end"], b["minutes"]) == ("12/15/2026", "Tue", "4:30 PM", "5:45 PM", 75)
    assert (b["visit_end"], b["visit_minutes"]) == ("5:15 PM", 45)              # what the sheet says is kept beside it
    # the MCHD batch, for a visit at the same time, also books the interpreter 15 minutes early
    batch = mchd.plan_booking({"dept": "ECCPC", "date": "12/22/2026", "time": "4:30 PM", "duration": "45", "patient": "EXAMPLE, ALEX",
                               "mrn": "1234567", "dob": "01/02/1990", "language": "Spanish", "coverage": NO_PLAN}, "XX", date(2026, 12, 21))
    assert (batch["query"]["start"], batch["query"]["end"]) == ("16:15", "17:30")


@pytest.mark.parametrize("end, booked_end, minutes", [
    ("4:48 PM", "17:45", 75), ("5:45 PM", "17:45", 75),                         # 75 minutes or less: 75 minutes
    ("5:46 PM", "17:46", 76), ("6:38 PM", "18:38", 128),                        # longer: to the sheet's own end, to the minute
])
def test_only_a_longer_visit_ends_when_the_sheet_says(end, booked_end, minutes):
    b = sheet(NO_PLAN, end=end)
    assert (b["problems"], b["query"]["start"], b["query"]["end"], b["minutes"]) == ([], "16:30", booked_end, minutes)


def test_nobody_is_invited():
    b = sheet(NO_PLAN)
    assert (b["query"]["broadcast"], b["query"]["auto_broadcast"]) == ("0", "off")
    # the value must survive the step that swaps names for Boostlingo's ids: an empty one is dropped there, and
    # the form then broadcasts
    resolved, _ = mchd.resolve_ids(b["query"], {35: "Spanish - español"}, fakes.PLACE_KEY, {})
    assert (resolved["broadcast"], resolved["auto_broadcast"]) == ("0", "off")


def test_the_subject_names_the_clinic_and_says_walk_in():
    clinic = mchd.CLINICS["ECCPC"]
    assert sheet(NO_PLAN)["subject"] == f"{clinic.cost_code} | {clinic.name} | Walk-in"


@pytest.mark.parametrize("written, description", [
    ("Robin", "Provider: Robin"), ("  Dr.  Robin   Sample ", "Provider: Dr. Robin Sample"), ("SAMPLE, ROBIN [1234567]", "Provider: SAMPLE, ROBIN"),
    ("", "Provider: Not listed"), (None, "Provider: Not listed"),
])
def test_the_description_names_the_provider_or_says_none_is_listed(written, description):
    for coverage in (NO_PLAN, ACTIVE):                                          # on either account
        b = sheet(coverage, provider=written)
        assert (b["problems"], b["description"], b["query"]["description"]) == ([], description, description)


# --- What keeps a sheet from being created ---------------------------------------------------------------

def test_a_complete_sheet_has_no_problems_and_no_notes():
    b = sheet(NO_PLAN)
    assert (b["problems"], b["notes"], b["tag"]) == ([], [], True)


@pytest.mark.parametrize("coverage, changes, problem", [
    (NO_PLAN, {"clinic": "NOWHERE"}, "Unknown clinic NOWHERE"),
    (NO_PLAN, {"date": ""}, "No date"),
    (NO_PLAN, {"date": "12/25/2026"}, "The date is ahead of today"),
    (NO_PLAN, {"start": ""}, "No start time"),
    (NO_PLAN, {"end": ""}, "No end time"),
    (NO_PLAN, {"end": "4:00 PM"}, "The end time is not after the start time"),
    (NO_PLAN, {"date": "12/21/2026", "start": "9:00 AM", "end": "11:00 AM"}, "The visit is not over yet: it ends at 11:00 AM"),
    (NO_PLAN, {"date": "12/21/2026", "start": "9:00 AM", "end": "9:30 AM"}, "It is booked until 10:15 AM (1 hr 15 min from its start)"),
    (NO_PLAN, {"date": "12/20/2026", "start": "11:20 PM", "end": "11:50 PM"}, "Booked for 1 hr 15 min from 11:20 PM it runs past midnight"),
    (NO_PLAN, {"signed": False}, "Not signed by the requester: it is not created until it is"),
    (NO_PLAN, {"first": ""}, "No patient name"),
    (NO_PLAN, {"dob": ""}, "No birth date"),
    (NO_PLAN, {"dob": "01/02"}, "No birth date"),
    (NO_PLAN, {"mrn": "12345"}, "MRN isn't 7 digits"),
    (NO_PLAN, {"medicaid": "XX"}, "Medicaid ID XX doesn't look like one"),
    (NO_PLAN, {"language": ""}, "No language"),
    (NO_PLAN, {"interpreter": ""}, "No interpreter"),
    (NO_PLAN, {"interpreter_id": None}, "Pick Sam Sample from Boostlingo's interpreters"),
    (None, {}, "Coverage not checked in HealthTrio yet"),
    ({**ACTIVE, "dob": "03/04/1991"}, {}, "Birth date differs from CareOregon's (03/04/1991)"),
    (ACTIVE, {"clinic": "MCCDN"}, "Dental clinic, but the CareOregon plan isn't dental"),
    (NO_PLAN, {"clinic": "LBSPC"}, "Multco Health Division has no requester for LBSPC"),
])
def test_what_stands_in_the_way(coverage, changes, problem):
    problems = sheet(coverage, **changes)["problems"]
    assert len(problems) == 1 and problems[0].startswith(problem), problems


def test_a_sheet_without_its_times_or_account_has_nothing_to_send():
    assert sheet(NO_PLAN, start="")["query"] == {}
    assert sheet(None)["query"] == {}
    assert sheet(NO_PLAN, clinic="NOWHERE")["query"] == {}


def test_a_medicaid_id_is_not_needed_when_the_sheet_has_none():
    assert sheet(NO_PLAN, medicaid="")["problems"] == []
    assert sheet(NO_PLAN, medicaid="none")["problems"] == []


@pytest.mark.parametrize("changes, note", [
    ({"start": "4:30"}, "Read the start as 4:30 PM: no AM or PM was typed"),
    ({"end": "515"}, "Read the end as 5:15 PM: no AM or PM was typed"),
    ({"date": "9/15/2026"}, "Tue, Sep 15 is 97 days ago: check the year"),
    ({"start": "9:00 AM", "end": "4:30 PM"}, "7 hr 30 min is long for one visit"),
])
def test_what_is_only_worth_a_look(changes, note):
    b = sheet(NO_PLAN, **changes)
    assert b["problems"] == [] and b["query"]
    assert len(b["notes"]) == 1 and b["notes"][0].startswith(note), b["notes"]


def test_a_sheet_on_today_is_fine_once_its_booked_time_is_over():
    assert sheet(NO_PLAN, date="12/21/2026", start="8:30 AM", end="8:50 AM")["problems"] == []   # booked to 9:45 AM; it is 10:00


def test_a_spelling_healthtrio_has_differently_is_said():
    b = sheet({**ACTIVE, "first": "Alexander"}, first="Alex")
    assert b["problems"] == []
    assert b["notes"] == ["HealthTrio has the name as Alexander Example; the sheet says Alex Example: it is booked under HealthTrio's spelling"]
    assert sheet({**ACTIVE, "first": "ALEX", "last": "example"})["notes"] == []           # the same name in other letters
    assert sheet(NO_PLAN)["notes"] == []                                                  # Multco: the sheet's own spelling


# --- HealthTrio found someone else of that last name and birth date (the rule is the batch's: mchd.name_doubt) ----

BY_NAME = {**ACTIVE, "how": "last name and birth date"}


def test_a_sibling_found_by_last_name_and_birth_date_holds_the_sheet_and_nothing_is_taken_from_the_answer():
    b = sheet({**BY_NAME, "first": "Alexa", "member_id": "ZZ999Z9Z_XYZ"})
    assert b["coverage_doubt"] == "HealthTrio found Alexa Example by the last name and birth date, not Alex"
    assert b["problems"] == [b["coverage_doubt"] + ": for the same person, write the first name as HealthTrio has it; for someone else, "
                             "choose the account yourself"]
    assert b["query"]["c_first"] == "Alex" and "ZZ999Z9Z_XYZ" not in b["query"].values() and b["notes"] == []
    assert sheet({**BY_NAME, "first": "Alexa"}, coverage_override="MCHD")["problems"] == []      # someone else: booked on Multco by choice


def test_the_same_first_name_written_another_way_is_still_booked_under_healthtrios_spelling():
    b = sheet({**BY_NAME, "first": "ALEX"}, first="Al ex")
    assert (b["problems"], b["coverage_doubt"], b["query"]["c_first"]) == ([], "", "ALEX")
    assert b["notes"] == ["HealthTrio has the name as ALEX Example; the sheet says Al ex Example: it is booked under HealthTrio's spelling"]
    # looked up with the names swapped, the sheet's last-name box holds the first name
    assert sheet(BY_NAME, first="Example", last="Alex", swap="1")["problems"] == []


def test_a_sibling_healthtrio_also_found_is_named_beside_the_one_taken():
    b = sheet({**BY_NAME, "others": [{"first": "Alexa", "last": "Example"}]})
    assert b["problems"] == [] and b["notes"] == [
        "HealthTrio has more than one person with that last name and birth date: Alex Example was taken by the first name, not Alexa Example"]


# --- The sheet as clinics really fill it in ----------------------------------------------------------------
# Sheets name the clinic by its name, its address or its codes, on whichever line; the time may only be on the Date
# and Time line. The Duration and Total time Onsite lines are not asked for: the two clock times say how long it was.

@pytest.mark.parametrize("written, clinics", [
    ("ECCDN", ["ECCDN"]), ("MC CTC", ["CTCSB"]),                                # the department code, or the county's other name for it
    ("416750 ECCDN 2nd Floor Dental", ["ECCDN"]),                               # codes among other words
    ("417800", ["LBSPC", "FHC"]),                                               # a cost code two clinics share
    ("East County Dental", ["ECCDN"]), ("Mid County Medical", ["MCCPC"]), ("la clinica", ["LBSPC"]), ("NE Dental", ["NECDN"]),
    ("David Douglas High School", ["DTCSB"]), ("David Douglas Student Health Center", ["DTCSB"]),
    ("East County", ["ECCPC", "ECCDN"]), ("Rockwood", ["MCRHC", "RCCDN"]),     # a name two clinics share
    ("600 NE 8th St", ["ECCPC", "ECCDN"]), ("600 NE 8th st Gresham OR", ["ECCPC", "ECCDN"]),   # an address two clinics share
    ("1034 SE 130th Av.", ["DTCSB"]), ("12710 SE Division", ["MCCPC", "MCCDN"]),
    ("5329 NE MLK Blvd", ["NECPC", "NECDN"]),                                   # the street written another way: by its number
    ("East County Dental, 600 NE 8th St", ["ECCDN"]),                           # the name settles what the address leaves open
    # ... and so does the kind of clinic written with it, or the floor the clinic's department name gives
    ("600 NE 8th St (Dental)", ["ECCDN"]), ("600 NE 8th St medical", ["ECCPC"]), ("12710 SE Division, primary care", ["MCCPC"]),
    ("9000 N Lombard St dentist", ["NPDC"]), ("5530 NE 42nd Ave Dental", ["FHCDC"]),
    ("600 NE 8th, 2nd Floor Gresham, OR 97030", ["ECCDN"]), ("600 NE 8th St 3rd fl.", ["ECCPC"]), ("Floor 2, 600 NE 8th St", ["ECCDN"]),
    ("600 NE 8th St dental 3rd floor", ["ECCPC", "ECCDN"]),                     # the kind and the floor point to different clinics: asked
    ("600 NE 8th St, medical or dental", ["ECCPC", "ECCDN"]),                   # both kinds: asked
    ("12710 SE Division 2nd floor", ["MCCPC", "MCCDN"]),                        # a floor neither clinic is known by
    ("417800 dental", ["LBSPC", "FHC"]),                                        # neither of the two is dental
    ("1034 SE 130th Ave dental", ["DTCSB"]),                                    # one clinic there, whatever else is written
    ("Dental", []), ("Nowhere Clinic", []), ("#", []), ("", []),
])
def test_the_clinic_however_the_sheet_names_it(written, clinics):
    assert [c.code for c in walkin.clinic_candidates(written)] == clinics


def test_a_clinic_named_by_its_name_is_booked_like_one_named_by_its_code():
    by_name, by_code = sheet(NO_PLAN, clinic="East County Dental"), sheet(NO_PLAN, clinic="ECCDN")
    assert by_name["problems"] == [] and by_name["clinic"] == "ECCDN" and by_name["clinic_choices"] == []
    assert by_name["query"] == by_code["query"]


def test_an_address_two_clinics_share_has_to_be_picked():
    b = sheet(NO_PLAN, clinic="600 NE 8th St")
    assert b["problems"] == ["600 NE 8th St could be East County Medical or East County Dental: pick one"]
    assert [c["code"] for c in b["clinic_choices"]] == ["ECCPC", "ECCDN"] and b["query"] == {}


def test_a_shared_address_is_settled_by_the_kind_or_floor_written_with_it_and_the_plan_says_so():
    b = sheet(NO_PLAN, clinic="600 NE 8th St, Gresham (Dental)")
    assert (b["problems"], b["clinic"], b["clinic_choices"], b["dental"]) == ([], "ECCDN", [], True)
    assert b["notes"] == ["East County Medical and East County Dental both fit: taken as East County Dental, because the Location box says dental"]
    assert b["query"] == sheet(NO_PLAN, clinic="ECCDN")["query"]                # booked like the clinic named outright
    by_floor = sheet(NO_PLAN, clinic="600 NE 8th, 2nd Floor Gresham, OR 97030")
    assert by_floor["clinic"] == "ECCDN" and by_floor["notes"] == [
        "East County Medical and East County Dental both fit: taken as East County Dental, because the Location box says floor 2"]
    assert sheet(NO_PLAN, clinic="East County Dental")["notes"] == []           # a clinic named outright needs no such note


def test_the_sheets_written_lengths_decide_nothing():
    # a length still kept with a sheet from before (the boxes are gone) neither ends the visit nor holds it back
    b = sheet(NO_PLAN, start="8:40 am", end="", duration="1:15", total="1:15")
    assert (b["problems"], b["query"]) == (["No end time"], {})
    assert sheet(NO_PLAN, duration="1 hr 15 min", total="2 hr") == sheet(NO_PLAN)


def test_a_missing_arrival_time_comes_from_the_date_and_time_line():
    b = sheet(NO_PLAN, time="4:30 PM", start="", end="5:15 PM")
    assert (b["problems"], b["start"], b["visit_end"]) == ([], "4:30 PM", "5:15 PM")
    assert b["notes"] == ["No arrival time on the sheet: the start is the 4:30 PM of its Date and Time line"]


def test_the_arrival_time_wins_over_the_date_and_time_line():
    b = sheet(NO_PLAN, time="4:00 PM", start="4:30 PM", end="5:15 PM")
    assert (b["problems"], b["start"], b["query"]["start"]) == ([], "4:30 PM", "16:30")
    assert b["notes"] == ["The Date and Time line says 4:00 PM, but the interpreter arrived at 4:30 PM: it starts at 4:30 PM"]
    assert sheet(NO_PLAN, time="4:30 PM", start="4:30 PM", end="5:15 PM")["notes"] == []


# --- Reading what was typed ------------------------------------------------------------------------------

@pytest.mark.parametrize("typed, read, guessed", [
    ("4:30 PM", (16, 30), False), ("430p", (16, 30), False), ("4p", (16, 0), False), ("4:30 p.m.", (16, 30), False), ("12a", (0, 0), False),
    ("12:05 pm", (12, 5), False), ("16:30", (16, 30), False), ("1630", (16, 30), False), ("0930", (9, 30), False), ("09:30", (9, 30), False),
    ("9:30", (9, 30), True), ("930", (9, 30), True), ("9", (9, 0), True), ("11:45", (11, 45), True), ("12", (12, 0), True),
    ("1230", (12, 30), True), ("1", (13, 0), True), ("4:30", (16, 30), True), ("645", (18, 45), True), ("7", (7, 0), True),
    ("", None, False), ("noon", None, False), ("25:00", None, False), ("4:75", None, False), ("13pm", None, False),
])
def test_a_time_typed_loosely(typed, read, guessed):
    assert walkin.parse_clock(typed) == (read, guessed)


def test_an_end_without_am_or_pm_is_read_after_the_start():
    assert walkin.parse_clock("7:45", after=(18, 30)) == ((19, 45), True)      # 6:30 PM to "7:45"
    assert walkin.parse_clock("10:15", after=(9, 0)) == ((10, 15), True)
    assert walkin.parse_clock("1", after=(11, 30)) == ((13, 0), True)
    assert walkin.parse_clock("9:45 AM", after=(18, 30)) == ((9, 45), False)   # as typed: the plan then says it is not after the start


@pytest.mark.parametrize("typed, day", [
    ("12/15/2026", date(2026, 12, 15)), ("12/15/26", date(2026, 12, 15)), ("12.15.2026", date(2026, 12, 15)), ("2026-12-15", date(2026, 12, 15)),
    ("12/15", date(2026, 12, 15)), ("12-21", date(2026, 12, 21)),
    ("12/22", date(2025, 12, 22)),          # without a year, never ahead of today
    ("2/30/2026", None), ("the 15th", None), ("", None),
])
def test_the_day_of_the_visit(typed, day):
    assert walkin.parse_day(typed, NOW.date()) == day


@pytest.mark.parametrize("typed, born", [
    ("01/02/1990", date(1990, 1, 2)), ("1/2/90", date(1990, 1, 2)), ("1/2/15", date(2015, 1, 2)), ("1990-01-02", date(1990, 1, 2)),
    ("12/25/26", date(1926, 12, 25)),       # this century would be ahead of today
    ("1/2", None), ("01/02/2090", None), ("", None),
])
def test_a_birth_date_needs_its_year(typed, born):
    assert walkin.parse_birth(typed, NOW.date()) == born


# --- The uploaded sheet's name ---------------------------------------------------------------------------

def test_the_sheet_is_named_after_the_account_the_start_and_the_number():
    start = datetime(2026, 12, 15, 16, 30)
    assert walkin.form_file_name("COA", start, 7900000000000, "Scan 12.PDF") == "CON_12.15.2026_16.30&7900000000000.pdf"
    assert walkin.form_file_name("MCHD", datetime(2026, 1, 5, 9, 5), "7900000000001", "sheet.jpg") == "MCHD_01.05.2026_09.05&7900000000001.jpg"
    assert walkin.form_file_name("COA", start, 7900000000000) == "CON_12.15.2026_16.30&7900000000000"


def test_the_name_comes_from_the_plan():
    b = sheet(ACTIVE)
    assert walkin.form_file_name(b["kind"], datetime.fromisoformat(b["start_at"]), 7900000000000, "a.pdf") == "CON_12.15.2026_16.30&7900000000000.pdf"


@pytest.mark.parametrize("kind, number", [("COA", ""), ("COA", "DRY-3"), ("", 7900000000000), ("COA", None)])
def test_a_sheet_is_not_named_without_its_account_and_number(kind, number):
    with pytest.raises(ValueError):
        walkin.form_file_name(kind, datetime(2026, 12, 15, 16, 30), number, "a.pdf")


# --- What the two accounts' own questions get (shared with the MCHD batch) -------------------------------

def test_careoregon_gets_healthtrios_spelling_and_plan():
    q = sheet({**ACTIVE, "first": "Alexander"}, first="Alex")["query"]
    clinic = mchd.CLINICS["ECCPC"]
    assert (q["c_first"], q["c_last"], q["c_dob"], q["c_mrn"]) == ("Alexander", "Example", "1990-01-02", "1234567")
    assert {k: v for k, v in q.items() if k.startswith("cf_")} == {
        "cf_116": clinic.department, "cf_1307": clinic.phone, "cf_1310": "Alexander", "cf_8568": "Example", "cf_165": "AB123C4D_XYZ",
        "cf_8822": "Example Plan", "cf_2714": "01/02/1990", "cf_2713": "Physical", "cf_2712": "Office Outpatient"}
    assert "requester" not in q


def test_multco_gets_the_clinics_requester_and_cost_code():
    q = sheet(NO_PLAN, clinic="RCCDN")["query"]
    clinic = mchd.CLINICS["RCCDN"]
    assert q["requester"] == clinic.requester
    assert {k: v for k, v in q.items() if k.startswith("cf_")} == {"cf_179": "N/A", "cf_178": "1234567", "cf_180": clinic.cost_code, "cf_181": "Dental"}


# --- Through the New appointment form's own build: what would be sent to Boostlingo ------------------------

# county (the fake taught the two county accounts) and built (the form's build of a planned booking) come from the
# MCHD batch's tests.

def answers(payload: dict) -> dict:
    return {f["fieldId"]: f["value"] for f in payload["fieldData"]}


def test_a_careoregon_walk_in_as_it_would_be_sent(county, places):
    ctx = built(county, places, sheet(ACTIVE))
    assert ctx["missing"] == [] and ctx["broadcast"] is False
    payload, = ctx["payloads"]
    clinic = mchd.CLINICS["ECCPC"]
    assert (payload["clientCompanyId"], payload["serviceTypeId"], payload["translationTypeId"]) == (mchd.COA_ACCOUNT, MEDICAL, mchd.ONSITE_CONSECUTIVE)
    assert (payload["priorityId"], payload["interpreterPriorityId"], payload["interpreterSpecialPriority"]) == (REGULAR, REGULAR, None)
    # from 4:30 PM Pacific on Dec 15, when the interpreter arrived, for 75 minutes: no lead
    assert (payload["startTime"], payload["endTime"], payload["timezone"]) == ("2026-12-16T00:30:00Z", "2026-12-16T01:45:00Z", "America/Los_Angeles")
    assert payload["autoBroadcastingEnabled"] is False
    assert (payload["subject"], payload["description"]) == (f"{clinic.cost_code} | {clinic.name} | Walk-in", "Provider: Not listed")
    assert (payload["languageToId"], payload["numberOfInterpreters"], payload["id"]) == (35, 1, None)
    consumer = payload["consumer"]
    assert (consumer["firstName"], consumer["lastName"], consumer["mrn"], consumer["birthDate"]) == ("Alex", "Example", "1234567", "1990-01-02T00:00:00Z")
    assert answers(payload) == {116: clinic.department, 1307: clinic.phone, 1310: "Alex", 8568: "Example", 165: "AB123C4D_XYZ", 8822: "Example Plan",
                                2714: "01/02/1990", 2713: [9001], 2712: [9011], 8868: "XX"}


def test_a_multco_walk_in_as_it_would_be_sent(county, places):
    ctx = built(county, places, sheet(NO_PLAN))
    assert ctx["missing"] == [] and ctx["broadcast"] is False
    payload, = ctx["payloads"]
    clinic = mchd.CLINICS["ECCPC"]
    assert (payload["clientCompanyId"], payload["clientAccountId"], payload["serviceTypeId"]) == (mchd.MCHD_ACCOUNT, clinic.requester, MULTCO_PRIORITY)
    assert (payload["priorityId"], payload["interpreterPriorityId"], payload["interpreterSpecialPriority"]) == (REGULAR, SPECIAL, "XX")
    assert (payload["startTime"], payload["endTime"]) == ("2026-12-16T00:30:00Z", "2026-12-16T01:45:00Z")
    assert payload["autoBroadcastingEnabled"] is False
    assert answers(payload) == {179: "N/A", 178: "1234567", 180: clinic.cost_code, 181: [9021], 8868: "XX"}


def test_a_multco_walk_in_without_the_bonus_as_it_would_be_sent(county, places):
    payload, = built(county, places, sheet(NO_PLAN, language="Tigrinya", simultaneous=True))["payloads"]
    assert (payload["serviceTypeId"], payload["interpreterPriorityId"], payload["interpreterSpecialPriority"]) == (MEDICAL, REGULAR, None)
    assert (payload["translationTypeId"], payload["languageToId"]) == (mchd.ONSITE_SIMULTANEOUS, 197)


@pytest.mark.parametrize("coverage, first, fallback", [(ACTIVE, MEDICAL, NON_CERTIFIED), (NO_PLAN, MULTCO_PRIORITY, None)])
def test_each_account_may_use_the_types_the_rules_name(county, coverage, first, fallback):
    b = sheet(coverage)
    allowed = county.list_policy(1)[b["query"]["account"]]
    assert (b["service_type"], b["service_fallback"]) == (first, fallback)
    assert b["service_type"] in allowed and (fallback is None or fallback in allowed)


def test_building_a_walk_in_writes_nothing(county, places):
    built(county, places, sheet(ACTIVE))
    built(county, places, sheet(NO_PLAN))
    assert county.writes == []
