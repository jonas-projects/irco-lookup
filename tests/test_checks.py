"""The booking checks (localapp/checks.py). Each rule answers a problem the scheduling team reported
(docs/teams-scheduling-problems.md): the section is named beside each group of cases. Accounts and people in
the cases are made up; the account names only carry the words a rule looks for.
"""

from datetime import datetime, timedelta

import pytest

import checks

DAY = datetime(2030, 1, 7)          # a Monday


def at(hour: int, minute: int = 0) -> datetime:
    return DAY.replace(hour=hour, minute=minute)


def codes(issues: list[dict]) -> set[str]:
    return {i["code"] for i in issues}


def booking(**changes) -> list[dict]:
    """An onsite booking with nothing wrong with it, changed as the case says."""
    base = dict(start=at(10), end=at(11), translation_type_id=1, subject="In person at Example Program Office for a meeting",
                description="Requester: Requester One 503-555-0101", address="100 Example St, Portland, OR 97201",
                account="Example School Program", copies=1)
    return checks.check_booking(**{**base, **changes})


def test_a_plain_booking_raises_nothing():
    assert booking() == []


# --- 2. Wrong duration or time -------------------------------------------------------------------

@pytest.mark.parametrize("changes, expected", [
    (dict(end=at(10, 30)), {"short"}),                                                       # 30 minutes against the 1-hour minimum
    (dict(end=at(11)), set()),                                                               # exactly an hour is fine
    (dict(end=at(9)), {"ends_before_start"}),
    (dict(end=at(10)), {"ends_before_start"}),
    (dict(end=at(16)), {"long"}),                                                            # 6 hours: usually an AM/PM or end-time slip
    (dict(end=at(15)), set()),                                                               # 5 hours is not yet "long"
    (dict(end=at(16), account="Relay Resources"), set()),                                    # accounts that book whole days
    (dict(start=at(22, 30), end=at(23, 30)), {"odd_hour"}),                                  # 10:30 PM typed for 10:30 AM
    (dict(start=at(6, 30), end=at(7, 30)), {"odd_hour"}),
    (dict(start=at(7), end=at(8)), set()),
    (dict(start=at(20), end=at(21)), {"odd_hour"}),
    (dict(end=at(11), account="Multco Health Division clinic"), {"mchd_short"}),             # their minimum is 1 hr 15 min
    (dict(end=at(11, 15), account="Multco Health Division clinic"), set()),
    (dict(subject="In person at Example Program Office, 2:00 PM session"), {"time_mismatch"}),   # a clone that kept the old time
    (dict(subject="In person at Example Program Office, 10:00 am session"), set()),
])
def test_time_checks(changes, expected):
    assert codes(booking(**changes)) == expected


@pytest.mark.parametrize("account, odds", [
    ("ODHS Developmental Disabilities (ODDS) (submit NTP)", True), ("ODHS ODDS Stabilization & Crisis Unit (SACU)", True),
    ("ODHS Office of Developmental Disability Services", True), ("ODHS Child Welfare (CW)", False),
    ("ODHS Oregon Home Care Commission (OHCC)", False), ("Clackco Developmental Disabilities", False),
])
def test_only_odhs_odds_accounts_need_the_odds_form(account, odds):
    assert checks.is_odds_account(account) is odds


def test_an_odds_form_note_on_another_odhs_division_is_flagged():
    note = "ODHS ODDS Form Required (ILB will email)"
    flagged = checks.check_details(notes=note, account="ODHS Child Welfare (CW)")
    assert [i["code"] for i in flagged] == ["odds_form_not_needed"] and "isn't ODHS ODDS" in flagged[0]["text"]
    assert checks.check_details(notes=note, account="ODHS Developmental Disabilities (ODDS) (submit NTP)") == []
    assert checks.check_details(description="Bring the intake form", account="ODHS Child Welfare (CW)") == []


def test_a_short_scheduling_call_for_the_early_childhood_program_is_the_one_exception():
    call = dict(translation_type_id=3, end=at(10, 15), address="", subject="Telephonic call to arrange a home visit")
    assert "short" not in codes(booking(account="MECP", **call))
    assert "short" in codes(booking(account="Example School Program", **call))


@pytest.mark.parametrize("changes, expected", [
    (dict(translation_type_id=4, end=at(12)), {"simultaneous_solo"}),                         # 2 hours simultaneous, one interpreter
    (dict(translation_type_id=4, end=at(12), copies=2), set()),
    (dict(translation_type_id=4, end=at(11, 30)), set()),                                     # 1.5 hours is still one interpreter's job
    (dict(translation_type_id=4, end=at(12), copies=None), {"simultaneous_solo"}),            # Day view: the subject is read instead
    (dict(translation_type_id=4, end=at(12), copies=None, subject="In person Simultaneous (2 interpreters)"), set()),
    (dict(translation_type_id=1, end=at(12), subject="In person Simultaneous at Example Hall"), {"simultaneous_solo"}),
])
def test_long_simultaneous_work_takes_two(changes, expected):
    assert codes(booking(**changes)) == expected


# --- 3. Onsite vs virtual vs telephonic mix-ups ---------------------------------------------------

LINK = "Meeting link: https://zoom.us/j/0000000000"


ZOOM = "Zoom: **LINK in description** (only use this link) | a meeting"


@pytest.mark.parametrize("changes, expected", [
    (dict(description=LINK), {"onsite_link"}),                                                # a link left on an onsite booking
    (dict(address=""), {"onsite_no_address"}),
    (dict(address="", details_known=False), set()),                                           # the Day view's list has no address to judge
    (dict(translation_type_id=9, address="", subject=ZOOM, description=LINK), set()),
    (dict(translation_type_id=9, address="", subject=ZOOM), {"no_link"}),                     # no link until the morning of
    (dict(translation_type_id=9, address="", subject="Zoom (link to be provided) | a meeting", description="Meeting link to be provided"), set()),
    (dict(translation_type_id=9, address="", subject="Zoom for a meeting", description=LINK), {"link_subject"}),   # says Zoom, not where the link is
    (dict(translation_type_id=9, address="", subject="Virtual session", description=LINK), {"link_subject"}),
    (dict(translation_type_id=9, address="", subject="Virtual session", details_known=False), {"link_subject"}),
    (dict(translation_type_id=3, address="", subject="Telephonic for a check-in"), {"call_direction"}),   # who calls whom
    (dict(translation_type_id=3, address="", subject="Telephonic: interpreter calls requester at 503-555-0101"), set()),
    (dict(translation_type_id=2, address="", subject="Video session"), set()),                # Boostlingo's own room needs no link
])
def test_how_the_interpreter_joins(changes, expected):
    assert codes(booking(**changes)) == expected


@pytest.mark.parametrize("type_id, mode", [(1, "onsite"), (4, "onsite"), (5, "onsite"), (8, "onsite"), (2, "video"), (6, "video"),
                                           (3, "phone"), (7, "phone"), (9, "third"), (10, ""), (None, ""), ("1", "")])
def test_mode_of(type_id, mode):
    assert checks.mode_of(type_id) == mode


# --- 4. Address details interpreters cannot use ---------------------------------------------------

def details(**changes) -> set[str]:
    base = dict(subject="In person at Example Program Office for a meeting", description="", notes="",
                address="100 Example St, Portland, OR 97201", suite="", account="Example Clinic", consumer="Group meeting", mode="onsite")
    return codes(checks.check_details(**{**base, **changes}))


@pytest.mark.parametrize("changes, expected", [
    (dict(), set()),
    (dict(address="Example Program Office, Portland, OR 97201"), {"no_street_number"}),       # picked by place name
    (dict(description="Meet at Suite 210"), {"unit_missing"}),                                # the unit never reached the address
    (dict(description="Meet at Suite 210", suite="210"), set()),
    (dict(description="Meet at Apt 4B", suite=None, address="100 Example St Apt 4B, Portland, OR 97201"), set()),   # Day view: already in the address
    (dict(description="Meet at Apt 4B", suite=None), {"unit_missing"}),
    (dict(description="Meet at Suite 210", mode="third"), set()),
])
def test_address_checks(changes, expected):
    assert details(**changes) == expected


# --- 6. Subject line and required details ---------------------------------------------------------

@pytest.mark.parametrize("changes, expected", [
    (dict(subject="In person for parent-teacher conference", account="Example School District"), {"parking_note"}),
    (dict(subject="In person for parent-teacher conference **arrive earlier to find parking**", account="Example School District"), set()),
    (dict(subject="In person for parent-teacher conference", account="Example Clinic"), set()),
    (dict(subject="Bonus $20 | In person | bonus"), {"double_bonus"}),
    (dict(consumer="J."), {"consumer_short"}),
    (dict(consumer="Multiple families"), set()),
    (dict(consumer=""), set()),
    (dict(account="Multco Preschool & Early Learning"), {"billing_code"}),
    (dict(account="Multco Preschool & Early Learning", description="Billing code 40210"), set()),
    (dict(account="IRCO Example Services", subject="In person for a meeting"), {"program_name"}),
    (dict(account="IRCO Example Services", subject="In person for a meeting", description="Example program"), set()),
])
def test_subject_and_detail_checks(changes, expected):
    assert details(**changes) == expected


# --- 8. Requester-created and vendor bookings -----------------------------------------------------

def test_a_vendor_request_needs_a_site_contact():
    assert details(account="Propio") == {"vendor_contact"}
    assert details(account="Propio", description="Onsite contact 503-555-0101") == set()


# --- 5. Broadcast mistakes ------------------------------------------------------------------------

NOW = datetime(2030, 1, 1, 9, 0)


def broadcast(**changes) -> list[dict]:
    base = dict(state=2, in_state="PT1H", start=NOW + timedelta(days=10), subject="In person for a meeting", assigned=[], now=NOW)
    return checks.check_broadcast(**{**base, **changes})


def test_a_new_booking_far_ahead_and_just_created_is_left_alone():
    assert broadcast() == []


def test_a_new_booking_starting_soon_is_a_warning():
    issue, = broadcast(start=NOW + timedelta(days=2, hours=1))
    assert (issue["code"], issue["level"]) == ("not_broadcast", "warn")
    assert "starts in 2 days" in issue["text"] and "created 1 hour ago" in issue["text"]


def test_a_new_booking_that_has_sat_for_days_is_a_note():
    issue, = broadcast(in_state="P3DT2H")
    assert (issue["code"], issue["level"]) == ("not_broadcast", "note")
    assert "created 3 days ago" in issue["text"]


def test_a_broadcast_booking_is_not_reported_as_unsent():
    assert broadcast(state=3, start=NOW + timedelta(hours=5)) == []


@pytest.mark.parametrize("subject, names", [
    ("In person for a meeting | Requested: Alex Example | Reminder Call Needed", ["Alex Example"]),
    ("In person, requesting Alex Example or Sam Sample", ["Alex Example", "Sam Sample"]),
    ("Request interpreter: Alex Example", ["Alex Example"]),
    ("Requester will call the interpreter", []),                                              # "requester" is not a request
    ("In person for a meeting", []),
    ("Requested: Alex Reminder Call Needed", ["Alex"]),                                       # the words after the name are not part of it
])
def test_requested_names(subject, names):
    assert checks.requested_names(subject) == names


def test_someone_else_assigned_than_the_requested_interpreter():
    subject = "In person for a meeting | Requested: Alex Example"
    assert codes(broadcast(state=5, subject=subject, assigned=["Sam Sample"])) == {"requested_mismatch"}
    assert broadcast(state=5, subject=subject, assigned=["Alex Example"]) == []
    assert codes(broadcast(state=3, subject=subject)) == {"requested_open"}                    # broadcast, nobody yet: went only to them?


@pytest.mark.parametrize("value, expected", [("PT1H", timedelta(hours=1)), ("P2DT3H4M", timedelta(days=2, hours=3, minutes=4)),
                                             ("PT45M12.5S", timedelta(minutes=45)), ("", None), ("soon", None), (None, None)])
def test_parse_duration(value, expected):
    assert checks.parse_duration(value) == expected


# --- 7. Changes and cancellations under the policy window ------------------------------------------

START = datetime(2030, 1, 10, 9, 0)


def cancel(hours_before: float, language: str = "Spanish", assigned=("Alex Example",), state: int = 8) -> list[dict]:
    return checks.check_cancel(state=state, state_updated=START - timedelta(hours=hours_before), start=START,
                               language=language, assigned=list(assigned))


def test_a_cancellation_outside_the_window_is_fine():
    assert cancel(24) == []
    assert cancel(48, "American Sign Language (ASL)") == []


def test_a_cancellation_inside_the_window_is_billable():
    issue, = cancel(23)
    assert (issue["code"], issue["level"]) == ("late_cancel", "note") and "24-hour" in issue["text"] and "Alex Example was assigned" in issue["text"]
    issue, = cancel(30, "American Sign Language (ASL)")                                        # 48 hours for ASL and CDI
    assert "48-hour" in issue["text"]


def test_a_cancellation_after_the_start_is_a_warning():
    issue, = cancel(-2, assigned=())
    assert issue["level"] == "warn" and "after the start time" in issue["text"] and "was assigned" not in issue["text"]


def test_only_a_canceled_booking_is_judged():
    assert cancel(1, state=5) == []


@pytest.mark.parametrize("name, sign", [("American Sign Language (ASL)", True), ("Certified Deaf Interpreter (CDI)", True), ("ASL", True),
                                        ("Spanish", False), ("", False), (None, False)])
def test_is_sign_language(name, sign):
    assert checks.is_sign_language(name) is sign
