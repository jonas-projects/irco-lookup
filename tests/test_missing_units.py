"""A unit written into an existing appointment (appointments.writes.edit_unit), and the Missing units page that
proposes one from the request emails and writes what the scheduler confirms.

Boostlingo keeps an apartment, unit or suite in the address's second line (addressLine2). The edit is the Update
Appointment form's own post with that one line changed; the appointment is read again afterwards to see that the line
took. Every address, unit and email below is made up.
"""

import copy
from datetime import datetime

import pytest

import fakes
from boostlingo import Boostlingo
from test_edit_payload import MODEL

RECORD = "/api/web/appointment/appointment"
EDIT_MODEL = "/api/web/appointment/appointment-edit"


def serve(boostlingo, line2=None, state=2, keeps=True, appointments=(800001,)):
    """Let the fake answer for these appointments: the record, and the form's model. With keeps, the record shows
    the second line of the last edit that was posted for it, as Boostlingo does."""
    def location(appointment_id):
        loc = dict(MODEL["location"], addressLine2=line2)
        posted = [p["location"]["addressLine2"] for _, p in boostlingo.writes if p.get("id") == appointment_id]
        if keeps and posted:
            loc["addressLine2"] = posted[-1]
            loc["displayName"] = loc["streetAddress"] = f"100 Example St, {posted[-1]}, Portland, OR 97201, USA"
        return loc

    def record(q, body):
        appointment_id = q["appointmentId"]
        assert appointment_id in appointments, f"read an appointment the test didn't set up: {appointment_id}"
        return {"id": appointment_id, "accountUniqueId": 1000000000000 + appointment_id - 800000, "appointmentStateId": state,
                "appointmentStateName": {2: "New", 5: "Scheduled", 8: "Canceled"}[state], "translationTypeId": 1, "timezone": "America/Los_Angeles",
                "startTime": "2030-01-07T17:30:00Z", "clientCompanyId": fakes.ACCOUNT_ID, "clientCompanyName": fakes.ACCOUNT_NAME,
                "subject": MODEL["subject"], "interpreters": [], "location": location(appointment_id)}

    def model(q, body):
        if q.get("appointmentId") is None:    # the empty model the New appointment form starts from
            return copy.deepcopy(MODEL)
        m = copy.deepcopy(MODEL)
        m["id"] = q["appointmentId"]
        m["location"] = location(q["appointmentId"])
        return m
    boostlingo.answer("GET", RECORD, record)
    boostlingo.answer("GET", EDIT_MODEL, model)


# --- the write ---------------------------------------------------------------------------------------

def test_a_unit_goes_into_the_second_line_and_nothing_else_moves(web, boostlingo):
    from appointments.writes import edit_unit
    serve(boostlingo)
    answer, code = edit_unit(800001, "  Apt   12 ")
    assert code == 200 and answer["ok"] and answer["unit"] == "Apt 12" and not answer.get("warning"), answer
    (path, body), = boostlingo.writes
    assert path == Boostlingo.SAVE_PATH and body["id"] == 800001
    assert body["location"]["addressLine2"] == "Apt 12"
    assert set(body["location"]) == set(Boostlingo.EDIT_LOCATION), "the form's own keys, no more"
    for key in ("addressLine1", "city", "state", "zipCode", "placeId", "latitude", "longitude"):
        assert body["location"][key] == MODEL["location"][key], key
    for key in ("subject", "description", "languageToId", "startTime", "duration", "clientCompanyId"):
        expected = MODEL[key].replace("Z", ".000Z") if key == "startTime" else MODEL[key]
        assert body[key] == expected, key


def test_an_address_that_has_a_second_line_is_left_alone(web, boostlingo):
    from appointments.writes import edit_unit
    serve(boostlingo, line2="Suite 5")
    answer, code = edit_unit(800001, "Apt 12")
    assert code == 200 and answer["ok"] and answer["unchanged"] and answer["unit"] == "Suite 5" and "already has" in answer["warning"]
    same, _ = edit_unit(800001, "suite 5")
    assert same["unchanged"] and "warning" not in same
    assert boostlingo.writes == []


@pytest.mark.parametrize("state", [8])
def test_a_canceled_appointment_is_not_changed(web, boostlingo, state):
    from appointments.writes import edit_unit
    serve(boostlingo, state=state)
    answer, _ = edit_unit(800001, "Apt 12")
    assert not answer["ok"] and "Canceled" in answer["error"] and boostlingo.writes == []


def test_it_says_so_when_boostlingo_did_not_keep_the_line(web, boostlingo):
    """The check that the edit took: the appointment is read again, and a second line still empty is a failure."""
    from appointments.writes import edit_unit
    serve(boostlingo, keeps=False)
    answer, code = edit_unit(800001, "Apt 12")
    assert code == 502 and not answer["ok"] and "still has no second line" in answer["error"]
    assert len(boostlingo.writes) == 1


def test_an_empty_unit_reads_and_writes_nothing(web, boostlingo):
    from appointments.writes import edit_unit
    answer, code = edit_unit(800001, "   ")
    assert code == 400 and not answer["ok"] and boostlingo.asked == [] and boostlingo.writes == []


def test_what_is_logged_names_no_unit(web, boostlingo):
    import settings
    from appointments.writes import edit_unit
    serve(boostlingo)
    edit_unit(800001, "Apt 12")
    log = settings.LOG_FILE.read_text(encoding="utf-8")
    assert "edit:800001" in log and "second line" in log and "Apt 12" not in log


# --- the page ----------------------------------------------------------------------------------------

EMAILS = [
    {"body": "1) Language: Spanish\r\n2) Location: 100 Example St Apt 12\r\n3) Date: 01/07/30", "received": "01/02/2030 09:00:00"},
    {"body": "Following up on the visit at 100 Example St, Apt 12. Thank you.", "received": "01/03/2030 10:00:00"},
    {"body": "A second family: 200 Example Ave Unit 5, Gresham.", "received": "01/02/2030 11:00:00"},
    {"body": "And their neighbours at 200 Example Ave #7 on the same day.", "received": "01/04/2030 11:00:00"},
    {"body": "The clinic is at 300 Example Blvd, Portland. Park in the back.", "received": "01/02/2030 12:00:00"},
]


@pytest.fixture
def page(app_module, web):
    if not any(rule.rule == "/units" for rule in app_module.app.url_map.iter_rules()):
        pytest.skip("this copy has no Missing units page")
    import pages.missing_units as module
    return module


def saved(appointment_id: int, start: str = "2030-01-07T17:30:00Z") -> None:
    from appointments.saved import record_saved
    record_saved({"id": appointment_id, "number": str(1000000000000 + appointment_id - 800000), "account": fakes.ACCOUNT_NAME, "start": start,
                  "subject": MODEL["subject"]})


def test_the_units_the_emails_give_for_a_street(page):
    assert page.candidates("100 Example St", EMAILS) == [{"unit": "Apt 12", "emails": 2, "latest": "Thu, Jan 3, 2030"}]
    two = page.candidates("200 Example Ave", EMAILS)
    assert [(c["unit"], c["emails"]) for c in two] == [("#7", 1), ("Unit 5", 1)], "the emails disagree: both are offered"
    assert page.candidates("300 Example Blvd", EMAILS) == [] and page.candidates("", EMAILS) == [] and page.candidates("Example Hall", EMAILS) == []


def test_looking_lists_what_is_missing_and_writes_nothing(page, web, boostlingo, monkeypatch):
    for appointment_id in (800001, 800002, 800003):
        saved(appointment_id)
    saved(800004, start="2020-01-07T17:30:00Z")                               # in the past: not looked at
    boostlingo.day = [fakes.list_row(800001, 1000000000001, "2030-01-07T17:30:00Z", "2030-01-07T18:30:00Z"),
                      fakes.list_row(800002, 1000000000002, "2030-01-07T17:30:00Z", "2030-01-07T18:30:00Z", translationTypeId=3),   # telephonic
                      fakes.list_row(800003, 1000000000003, "2030-01-07T17:30:00Z", "2030-01-07T18:30:00Z")]
    serve(boostlingo, appointments=(800001, 800003))
    result = page.find_missing(EMAILS)
    assert result["upcoming"] == 3 and result["have"] == 0 and result["bare"] == []
    assert [(r["id"], r["unit"], r["street"]) for r in result["found"]] == [(800001, "Apt 12", "100 Example St, Portland"), (800003, "Apt 12", "100 Example St, Portland")]
    assert boostlingo.writes == []

    monkeypatch.setattr(page, "_ready", lambda: "")
    monkeypatch.setattr(page, "_emails", lambda: EMAILS)
    before = len(boostlingo.asked)
    plain = web.get("/units")
    assert plain.status_code == 200 and "Look for missing units" in plain.get_data(as_text=True) and len(boostlingo.asked) == before, "opening the page reads nothing"
    looked = web.get("/units?look=1").get_data(as_text=True)
    assert 'value="Apt 12"' in looked and 'data-id="800001"' in looked and "js/pages/units.js" in looked and "Write the 2 that have one unit" in looked
    assert boostlingo.writes == []


def test_writing_asks_first_and_takes_only_this_computers_appointments(page, web, boostlingo):
    saved(800001)
    serve(boostlingo)
    refused = web.post("/units/save", json={"items": [{"id": 800009, "unit": "Apt 12"}], "confirm": True})
    assert refused.status_code == 400 and refused.get_json()["code"] == "unknown"
    empty = web.post("/units/save", json={"items": [{"id": 800001, "unit": "  "}], "confirm": True})
    assert empty.status_code == 400 and empty.get_json()["code"] == "empty"
    asked = web.post("/units/save", json={"items": [{"id": 800001, "unit": "Apt 12"}]}).get_json()
    assert asked["needs_confirm"] and asked["count"] == 1 and "1 appointment" in asked["text"]
    assert boostlingo.writes == [], "nothing is written until it is confirmed"

    done = web.post("/units/save", json={"items": [{"id": 800001, "unit": "Apt 12"}], "confirm": True}).get_json()
    assert done["ok"] and done["results"] == [{"id": 800001, "ok": True, "unit": "Apt 12", "state": "New", "interpreters": 0, "moved": []}]
    assert [p["location"]["addressLine2"] for _, p in boostlingo.writes] == ["Apt 12"]
    again = web.post("/units/save", json={"items": [{"id": 800001, "unit": "Apt 12"}], "confirm": True}).get_json()
    assert again["results"][0]["unchanged"] and len(boostlingo.writes) == 1, "a second press writes nothing more"


def test_the_write_is_refused_from_another_site(page, web, boostlingo):
    saved(800001)
    answer = web.post("/units/save", json={"items": [{"id": 800001, "unit": "Apt 12"}], "confirm": True}, headers={"Sec-Fetch-Site": "cross-site"})
    assert answer.status_code == 403 and boostlingo.writes == []


def test_received_dates_are_read_both_ways(page):
    assert page._received("01/02/2030 09:00:00") == datetime(2030, 1, 2, 9, 0) and page._received("1/2/2030") == datetime(2030, 1, 2)
    assert page._received("") == datetime.min
