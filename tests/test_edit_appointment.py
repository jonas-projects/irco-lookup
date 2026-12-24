"""Editing an existing appointment with the New appointment form (appointments.edit).

The appointment is loaded into the form, the form is changed, and only what changed is sent back, in the body
Boostlingo's own Update form posts (Boostlingo.edit_payload). These tests pin that nothing changes by itself, that each
change gives the body it should, that nothing is written before the confirm step, and that a change not yet checked
against Boostlingo's form is refused. The appointment is the made-up one in test_edit_payload.
"""

import copy

import pytest

import fakes
from boostlingo import Boostlingo
from test_edit_payload import MODEL

RECORD = "/api/web/appointment/appointment"
EDIT_MODEL = "/api/web/appointment/appointment-edit"
NUMBER = "1000000000001"
AID = MODEL["id"]


@pytest.fixture
def appt(web, boostlingo):
    """The fake answers for one appointment: found by its number, its record and the form's model. The model shows
    what the last edit posted, as Boostlingo does once it saves. Returns a holder whose state and interpreters a
    test can set."""
    holder = {"state": 2, "interpreters": [], "model": copy.deepcopy(MODEL), "keeps": True}
    boostlingo.day.append(fakes.list_row(AID, int(NUMBER), MODEL["startTime"], MODEL["endTime"]))

    def current():
        m = copy.deepcopy(holder["model"])
        posted = [p for path, p in boostlingo.writes if path == Boostlingo.SAVE_PATH and p.get("id") == AID]
        if holder["keeps"] and posted:
            last = posted[-1]
            for key in ("subject", "description", "languageToId", "startTime", "duration", "genderPreferenceId"):
                m[key] = last[key].replace(".000Z", "Z") if isinstance(last[key], str) and last[key].endswith(".000Z") else last[key]
            m["location"] = {**m["location"], **(last.get("location") or {})}
            m["fieldData"] = [f for f in last["fieldData"] if f["value"] is not None]
        return m

    def record(q, body):
        names = {2: "New", 5: "Scheduled", 7: "Completed"}
        return {**current(), "id": AID, "accountUniqueId": int(NUMBER), "appointmentStateId": holder["state"],
                "appointmentStateName": names[holder["state"]], "interpreters": holder["interpreters"]}

    def model(q, body):
        if q.get("appointmentId") is None:   # the empty model the form starts a new appointment from
            return copy.deepcopy(MODEL)
        assert q["appointmentId"] == AID, f"read an appointment the test didn't set up: {q}"
        return current()
    boostlingo.answer("GET", RECORD, record)
    boostlingo.answer("GET", EDIT_MODEL, model)
    boostlingo.answer("GET", f"/api/web/consumers/consumer/{MODEL['consumer']['id']}", copy.deepcopy(MODEL["consumer"]))
    return holder


def edit():
    from appointments import edit as module
    return module


def opened(holder=None) -> dict:
    """The form's query for the appointment as it stands."""
    e = edit()
    _, _, model = e.load(NUMBER)
    return e.edit_query(model)


def saved_bodies(boostlingo) -> list[dict]:
    return [p for path, p in boostlingo.writes if path == Boostlingo.SAVE_PATH]


# --- opening it changes nothing ----------------------------------------------------------------------

def test_the_appointment_as_it_stands_is_no_change(appt, boostlingo):
    e = edit()
    _, _, model = e.load(NUMBER)
    seen = e.review(model, e.edit_query(model))
    assert seen["changes"] == [], seen["changes"]
    answer, code = e.save(NUMBER, opened(), confirm=True)
    assert code == 200 and answer.get("unchanged"), answer
    assert saved_bodies(boostlingo) == []


def test_values_the_form_would_default_are_kept(appt, boostlingo):
    appt["model"].update(genderPreferenceId=3, languageFromId=9, appointmentTypeId=1, numberOfInterpreters=1)
    appt["model"]["consumer"]["canContact"] = False
    e = edit()
    _, _, model = e.load(NUMBER)
    assert e.review(model, e.edit_query(model))["changes"] == []


def test_the_current_address_is_kept_without_a_new_search(appt, boostlingo, places):
    e = edit()
    _, _, model = e.load(NUMBER)
    q = e.edit_query(model)
    assert q["place"] == e.CURRENT_PLACE
    ctx = e.review(model, q)["ctx"]
    assert ctx["payloads"][0]["location"]["addressLine1"] == "100 Example St"


# --- a change -----------------------------------------------------------------------------------------

def test_a_new_subject_asks_first_then_sends_only_that(appt, boostlingo):
    e = edit()
    q = dict(opened(), subject="In person at Example Program Office for a new meeting")
    answer, code = e.save(NUMBER, q)
    assert code == 200 and answer["needs_confirm"], answer
    assert [c["kind"] for c in answer["changes"]] == ["subject", "initials"] or [c["kind"] for c in answer["changes"]] == ["subject"]
    assert "Subject" in answer["summary"]
    assert saved_bodies(boostlingo) == [], "nothing is written before the confirm step"

    answer, code = e.save(NUMBER, q, confirm=True)
    assert code == 200 and answer["ok"], answer
    (body,) = saved_bodies(boostlingo)
    assert body["id"] == AID and body["subject"] == q["subject"]
    plain = boostlingo.edit_payload(copy.deepcopy(MODEL))
    for key in ("description", "languageToId", "startTime", "duration", "genderPreferenceId", "clientAccountId", "serviceTypeId", "location", "consumer"):
        assert body[key] == plain[key], key


def test_a_unit_goes_into_the_second_line(appt, boostlingo):
    e = edit()
    answer, code = e.save(NUMBER, dict(opened(), suite="Suite 210"), confirm=True)
    assert code == 200 and answer["ok"], answer
    assert [c["kind"] for c in answer["changes"] if c["kind"] != "initials"] == ["unit"]
    (body,) = saved_bodies(boostlingo)
    assert body["location"]["addressLine2"] == "Suite 210" and body["location"]["placeId"] == MODEL["location"]["placeId"]


def test_a_language_change(appt, boostlingo):
    e = edit()
    other = next(i for i, _ in e.form(MODEL, opened())["languages"] if i != MODEL["languageToId"])
    answer, code = e.save(NUMBER, dict(opened(), lang_to=str(other)), confirm=True)
    assert code == 200 and answer["ok"], answer
    assert saved_bodies(boostlingo)[0]["languageToId"] == other


# --- what is refused ----------------------------------------------------------------------------------

def test_a_change_not_yet_checked_against_boostlingo_is_refused(appt, boostlingo):
    e = edit()
    answer, code = e.save(NUMBER, dict(opened(), tz="America/Denver"), confirm=True)
    assert code == 400 and answer["code"] == "unverified", answer
    assert "time zone" in answer["error"]
    assert saved_bodies(boostlingo) == []


def test_a_new_time_sends_the_start_and_length_and_keeps_the_assignment_date(appt, boostlingo):
    e = edit()
    answer, code = e.save(NUMBER, dict(opened(), start="11:00", end="12:00", time_mode="end"), confirm=True)
    assert code == 200 and answer["ok"], answer
    assert any("Draft" in c for c in e.save(NUMBER, dict(opened(), start="12:00", end="13:00", time_mode="end"))[0]["cautions"])
    body = saved_bodies(boostlingo)[0]
    assert body["startTime"] == "2030-01-07T19:00:00.000Z" and body["duration"] == "PT1H"
    assert body["assignmentDate"] == MODEL["startTime"], "the form sends the start the appointment was loaded with"


def test_moving_an_appointment_an_interpreter_is_on_is_refused(appt, boostlingo):
    appt["state"] = 5
    appt["interpreters"] = [{"id": 1, "name": "Interpreter One"}]
    answer, code = edit().save(NUMBER, dict(opened(), start="11:00", end="12:00", time_mode="end"), confirm=True)
    assert code == 400 and answer["code"] == "unverified", answer
    assert saved_bodies(boostlingo) == []


def test_an_appointment_that_is_over_is_not_changed(appt, boostlingo):
    appt["state"] = 7
    answer, code = edit().save(NUMBER, dict(opened(), subject="Something else"), confirm=True)
    assert code == 409 and answer["code"] == "state", answer
    assert saved_bodies(boostlingo) == []


def test_interpreters_on_it_are_named_before_a_change_that_concerns_them(appt, boostlingo):
    appt["state"] = 5
    appt["interpreters"] = [{"id": 1, "name": "Interpreter One"}]
    e = edit()
    other = next(i for i, _ in e.form(MODEL, opened())["languages"] if i != MODEL["languageToId"])
    answer, _ = e.save(NUMBER, dict(opened(), lang_to=str(other)))
    assert answer["needs_confirm"] and answer["cautions"], answer


def test_a_change_boostlingo_did_not_take_is_reported(appt, boostlingo):
    appt["keeps"] = False
    answer, code = edit().save(NUMBER, dict(opened(), subject="A subject that won't stick"), confirm=True)
    assert code == 502 and answer["not_taken"] == ["Subject"], answer


def test_a_dry_run_reads_nothing_back(appt, boostlingo):
    boostlingo.dry_run = True
    boostlingo.dry_writes = []
    answer, code = edit().save(NUMBER, dict(opened(), subject="A dry subject"), confirm=True)
    assert code == 200 and answer["dry_run"], answer


@pytest.mark.parametrize("change, kind", [
    ({"c_phone": "503-555-0177"}, "consumer_details"),
    ({"gender": "2"}, "genderPreferenceId"),
    ({"requester": str(fakes.REQUESTER["id"])}, "clientAccountId"),
    ({"cf_1307": "503-555-0188"}, "field"),
])
def test_each_kind_of_change_is_seen_and_named(appt, boostlingo, change, kind):
    e = edit()
    _, _, model = e.load(NUMBER)
    found = e.review(model, dict(e.edit_query(model), **change))["changes"]
    assert kind in [c["kind"] for c in found], found
    assert all(c["was"] != c["now"] for c in found)


def test_an_appointment_without_an_address_or_a_consumer_opens_unchanged(appt, boostlingo):
    appt["model"].update(location=None, consumer=None)
    e = edit()
    _, _, model = e.load(NUMBER)
    seen = e.review(model, e.edit_query(model))
    assert seen["changes"] == [] and seen["gaps"] == [], seen
