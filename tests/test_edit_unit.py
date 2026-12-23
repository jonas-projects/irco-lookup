"""A unit written into an existing appointment (appointments.writes.edit_unit).

Boostlingo keeps an apartment, unit or suite in the address's second line (addressLine2). The edit is the Update
Appointment form's own post with that one line changed; the appointment is read again afterwards to see that the line
took. Every address and unit below is made up.
"""

import copy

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
