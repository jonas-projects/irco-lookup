"""A scheduling call: the interpreter phones the family so they can pick a time for a meeting, then tells IRCO.
It is booked for 15 minutes (the one exception to the hour minimum), its subject is fixed text, and its billing to the
account and pay to the interpreter are set to 15 minutes in Boostlingo. Every person and number here is made up."""

from datetime import datetime
from urllib.parse import urlencode

import pytest

import checks
from core import ids
from core.text import SCHEDULING_CALL_SUBJECT, SCHEDULING_CALL_TAG, is_scheduling_call, with_call_line
from test_new_appointment import BASE, paste_and_read

CALL_REQUEST = {
    **BASE, "mode": "telephonic", "language_to": "Somali", "subject": SCHEDULING_CALL_SUBJECT,
    "dates": ["2030-01-10"], "start": "10:00 AM", "duration": "0:15",
    "consumer": {"type": "Person", "first": "Alex", "last": "Example"},
    "description": "Requester/Provider: Requester One 503-555-0101\nFamily Contact: 503-555-0102\n\n"
                   "_Instructions: Interpreter please call the family to schedule an IFSP meeting on Friday 1/18 at 10:00 AM or 1:30 PM.",
    "fields": {"Requester Tel #": "503-555-0101", "Will this meeting be recorded?": "No"},
}


def test_the_fixed_subject_marks_a_scheduling_call():
    assert is_scheduling_call(SCHEDULING_CALL_SUBJECT) and is_scheduling_call("75138-PPS | " + SCHEDULING_CALL_TAG)
    assert is_scheduling_call("***REq scheduling call 15 mins only***"), "spelled a little differently by hand"
    assert not is_scheduling_call("Telephonic for MECP call to arrange a home visit | Reminder Call Needed")
    assert not is_scheduling_call("") and not is_scheduling_call(None)
    # the interpreter calls the family, so IRCO's "call the requester" line is never added
    description = "Requester: Requester One 503-555-0101"
    assert with_call_line(SCHEDULING_CALL_SUBJECT, description, "503-555-0101") == (SCHEDULING_CALL_SUBJECT, description)


def test_a_scheduling_call_is_booked_for_15_minutes_without_a_call_line(web):
    result = paste_and_read(web, CALL_REQUEST)
    payload = result["payloads"][0]
    assert payload["duration"] == "PT15M" and payload["subject"] == SCHEDULING_CALL_SUBJECT
    assert "please call requester" not in payload["subject"] + payload["description"]
    query = urlencode([tuple(kv) for kv in result["query"]])
    state = web.get("/new.json?" + query).get_json()
    assert not [w for w in state["warnings"] if "Under 1 hour" in w or "who calls whom" in w], state["warnings"]
    # with no length given at all it is still 15 minutes, not the hour
    no_length = {k: v for k, v in CALL_REQUEST.items() if k != "duration"}
    assert paste_and_read(web, no_length)["payloads"][0]["duration"] == "PT15M"


def test_any_other_short_booking_still_gets_the_hour():
    other = {**CALL_REQUEST, "subject": "Telephonic for a call to arrange a home visit | Reminder Call Needed"}
    import intake
    assert intake.minimum_hour("10:00", None, "00:15")[1] == "01:00"
    issues = checks.check_booking(start=datetime(2030, 1, 10, 10, 0), end=datetime(2030, 1, 10, 10, 15), translation_type_id=ids.PHONE,
                                  subject=other["subject"], account="Example Account")
    assert any(i["code"] == "short" for i in issues)
    issues = checks.check_booking(start=datetime(2030, 1, 10, 10, 0), end=datetime(2030, 1, 10, 10, 15), translation_type_id=ids.PHONE,
                                  subject=SCHEDULING_CALL_SUBJECT, account="Example Account")
    assert not any(i["code"] == "short" for i in issues)


# --- the billing -------------------------------------------------------------------------------------

def rate(**changes) -> dict:
    """A rate as the Invoice tab has it: per hour, an hour minimum, rounded to 30 minutes. Made up."""
    return {"id": 1, "rateAmount": 45.0, "rateTimeUnitId": ids.RATE_PER_HOUR, "rateRoundingRuleId": ids.ROUND_30_MIN,
            "rateRoundingDirectionId": 1, "minimum": 1.0, "rateInvoiceSpecialRates": [], **changes}


def answer_invoice(boostlingo, appointment_id: int, interpreter: dict | None = None) -> None:
    """Boostlingo's invoice for the appointment, showing whatever rate was last posted for each party."""
    def reply(q, body):
        def now(path, start):
            posted = [p["rateInvoice"] for w_path, p in boostlingo.writes if w_path == path]
            return posted[-1] if posted else start
        client = now(f"/api/web/appointment/invoice/{appointment_id}?q=null", rate())
        interpreters = []
        if interpreter:
            interpreters.append({"appointmentInterpreterId": 77, "requiredName": "Sam Sample",
                                 "rate": now(f"/api/web/appointment/invoice/{appointment_id}/77?q=null", interpreter)})
        return {"clientInvoice": {"rate": client}, "interpreterInvoices": interpreters,
                "expenseSettings": {"scheduledCallClientPaymentOption": 1, "scheduledCallInterpreterPaymentOption": 1}}
    boostlingo.answer("GET", f"/api/web/appointment/invoice/{appointment_id}", reply)


def test_saving_a_scheduling_call_sets_the_accounts_billing_to_15_minutes(web, boostlingo):
    query = urlencode([tuple(kv) for kv in paste_and_read(web, CALL_REQUEST)["query"]])
    answer_invoice(boostlingo, 800001)          # the id the fake gives the first appointment created

    result, = web.post("/new/save", json={"query": query, "acknowledge": True}).get_json()["results"]

    assert result["ok"] and result["billing"]["ok"], result
    assert result["billing"]["changed"] == ["account"] and result["billing"]["waiting"]
    assert "once someone accepts" in result["billing"]["said"]
    (save_path, _), (path, posted) = boostlingo.writes
    assert path == "/api/web/appointment/invoice/800001?q=null"
    assert posted["rateInvoice"] == rate(minimum=0.25, rateRoundingRuleId=ids.ROUND_15_MIN), "only the minimum and rounding change"
    assert (posted["scheduledCallClientPaymentOption"], posted["scheduledCallInterpreterPaymentOption"]) == (1, 1)


def test_saving_anything_else_leaves_the_billing_alone(web, boostlingo):
    from test_new_appointment import REQUESTS
    query = urlencode([tuple(kv) for kv in paste_and_read(web, REQUESTS["onsite_single"])["query"]])
    result, = web.post("/new/save", json={"query": query, "acknowledge": True}).get_json()["results"]
    assert result["ok"] and "billing" not in result and len(boostlingo.writes) == 1


@pytest.fixture
def call_on_record(boostlingo):
    """An existing scheduling call in Boostlingo, with an interpreter on it whose pay is per minute."""
    boostlingo.answer("GET", "/api/web/appointment/appointment", {"id": 900010, "accountUniqueId": 1000000000010, "subject": SCHEDULING_CALL_SUBJECT})
    answer_invoice(boostlingo, 900010, interpreter=rate(rateTimeUnitId=ids.RATE_PER_MINUTE, minimum=60, rateRoundingRuleId=ids.ROUND_15_MIN))
    return 900010


def test_the_details_page_asks_before_setting_the_billing(web, boostlingo, call_on_record):
    asked = web.post("/lookup/billing", json={"id": call_on_record}).get_json()
    assert asked["needs_confirm"] and "1000000000010" in asked["text"] and boostlingo.writes == []

    done = web.post("/lookup/billing", json={"id": call_on_record, "confirm": True}).get_json()

    assert done["ok"] and done["changed"] == ["account", "Sam Sample"] and not done["waiting"]
    by_path = dict(boostlingo.writes)
    assert by_path["/api/web/appointment/invoice/900010?q=null"]["rateInvoice"]["minimum"] == 0.25
    interpreter = by_path["/api/web/appointment/invoice/900010/77?q=null"]["rateInvoice"]
    assert (interpreter["minimum"], interpreter["rateRoundingRuleId"]) == (15, ids.ROUND_15_MIN), "minutes for a per-minute rate"
    # asked again, there is nothing left to change
    again = web.post("/lookup/billing", json={"id": call_on_record, "confirm": True}).get_json()
    assert again["ok"] and again["changed"] == [] and len(boostlingo.writes) == 2


def test_the_details_page_leaves_other_appointments_alone(web, boostlingo):
    boostlingo.answer("GET", "/api/web/appointment/appointment", {"id": 900011, "subject": "Telephonic for a call | Reminder Call Needed"})
    answer = web.post("/lookup/billing", json={"id": 900011, "confirm": True})
    assert answer.status_code == 400 and answer.get_json()["code"] == "not_scheduling_call" and boostlingo.writes == []


def test_a_change_boostlingo_does_not_keep_is_reported(web, boostlingo, call_on_record):
    boostlingo.answer("GET", "/api/web/appointment/invoice/900010",   # the invoice never changes, whatever is posted
                      {"clientInvoice": {"rate": rate()}, "interpreterInvoices": [], "expenseSettings": {}})
    done = web.post("/lookup/billing", json={"id": call_on_record, "confirm": True})
    assert done.status_code == 502 and "still shows minimum 1.0" in done.get_json()["error"]
