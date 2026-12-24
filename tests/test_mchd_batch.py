"""The MCHD batch: what a row of the county's report becomes once the New appointment form has built it.

The clinic is the county's own, from mchd.CLINICS. Every person, birth date, MRN, member ID and phone number is made up.
"""

from __future__ import annotations

import copy
from datetime import date

import pytest
from werkzeug.datastructures import MultiDict

import fakes
import mchd
import newform
from core.text import text

# The two accounts' own questions as their forms ask them (label, required, field type; read from Boostlingo on
# 2026-12-21), and the service types each account may use. The option ids are made up.
COA_QUESTIONS = [(116, "CareOregon Requesting Department or Networks Agency Name", True, 2, None), (1307, "Requester Tel #", True, 1, None),
                 (1310, "Clients First Name", True, 1, None), (8568, "Clients Last Name", True, 1, None), (165, "OHP/Billing Code", True, 1, None),
                 (8822, "Benefit Plan", False, 1, None), (2714, "Clients Date of Birth (MM/DD/YYYY)", True, 1, None),
                 (2713, "Type of Care", True, 3, {"Physical": 9001, "Dental": 9002}), (2712, "Care Setting", True, 3, {"Office Outpatient": 9011}),
                 (8868, "Scheduler's Initial", False, 1, None)]
MCHD_QUESTIONS = [(179, "CSN", True, 1, None), (178, "MRN", True, 1, None), (180, "Cost code", True, 1, None),
                  (181, "Apt Loc/Type", True, 3, {"Medical": 9021, "Dental": 9022}), (8868, "Scheduler's Initial", False, 1, None)]
ALLOWED = {mchd.COA_ACCOUNT: [2, 25, 230, 231, 530], mchd.MCHD_ACCOUNT: [2, 4, 8, 11, 13, 19, 20, 21, 22, 25, 27, 36, 52, 230, 231, 552]}

TODAY = date(2026, 12, 21)               # a Monday; the row below is for the day after
ROW = {"dept": "ECCPC", "date": "12/22/2026", "time": "4:30 PM", "duration": "45", "patient": "EXAMPLE, ALEX", "mrn": "1234567",
       "dob": "01/02/1990", "language": "Spanish", "phone": "503-555-0142"}
NOT_COVERED = {"status": "not found", "how": "member ID"}                                   # booked on Multco Health Division
COVERED = {"status": "active", "how": "member ID", "first": "Alex", "last": "Example", "dob": "01/02/1990", "member_id": "AB123C4D_XYZ",
           "plan": "Example Plan", "product": "Example Medical"}                              # booked on CareOregon Networks


@pytest.fixture
def county(web, boostlingo):
    """The fake Boostlingo taught the two county accounts: the fixture account's settings and built-in form fields,
    with each account's own questions, default service type and allowed service types. Returns the client."""
    company = boostlingo._request("GET", f"/api/web/appointment/client-company/{fakes.ACCOUNT_ID}")
    fields = boostlingo._request("GET", f"/api/web/forms/form/appointment/{fakes.ACCOUNT_ID}")
    builtin = [f for f in fields["fields"] if f.get("fieldFormatTypeId") != newform.CUSTOM_FORMAT]
    template = next(f for f in fields["fields"] if f.get("fieldId") == 1307)
    policy = boostlingo._request("GET", "/api/web/list-policy/company-policy/1")
    for account, name, default, questions in ((mchd.COA_ACCOUNT, "CareOregon Networks", mchd.SERVICE_COA, COA_QUESTIONS),
                                              (mchd.MCHD_ACCOUNT, "Multco Health Division", mchd.SERVICE_MCHD, MCHD_QUESTIONS)):
        own = [{**copy.deepcopy(template), "fieldId": i, "label": label, "required": required, "fieldTypeId": kind,
                "options": [{"id": o, "key": None, "name": n, "order": k, "isDeleted": False} for k, (n, o) in enumerate((options or {}).items())]}
               for i, label, required, kind, options in questions]
        boostlingo.answer("GET", f"/api/web/appointment/client-company/{account}", {**company, "id": account, "name": name, "defaultServiceTypeId": default})
        boostlingo.answer("GET", f"/api/web/forms/form/appointment/{account}", {**fields, "fields": builtin + own})
        boostlingo.answer("GET", f"/api/web/company-account/notes/{account}", {"notes": ""})
        policy["policies"].append({"companyAccountId": account, "listPolicyItemIds": ALLOWED[account]})
    boostlingo.answer("GET", "/api/web/list-policy/company-policy/1", policy, exact=True)   # in place of the recorded one
    requester = boostlingo._request("GET", "/api/web/appointment/clients", q={"pageIndex": 1, "pageSize": 100, "id": fakes.ACCOUNT_ID})
    clinic = {**requester["items"][0], "id": mchd.CLINICS["ECCPC"].requester}          # the clinic's requester, under a made-up name
    boostlingo.answer("GET", "/api/web/appointment/clients", {**requester, "items": [clinic], "totalItems": 1})
    return boostlingo


def built(client, places, booking: dict) -> dict:
    """The New appointment form's build of a planned booking, the names swapped for ids as the MCHD batch's page does it."""
    languages = {i["id"]: text(i.get("name")) for i in client.dictionaries().get("languages") or [] if i.get("id")}
    options = {f["fieldId"]: {text(o.get("name")): o["id"] for o in f.get("options") or []}
               for f in client.account_form(booking["query"]["account"]).get("fields") or []
               if f.get("fieldFormatTypeId") == newform.CUSTOM_FORMAT and f.get("options")}
    query, problems = mchd.resolve_ids(booking["query"], languages, fakes.PLACE_KEY, options)
    assert problems == []
    return newform.build(client, places, MultiDict(list(query.items())))


def booked(coverage: dict, **cells) -> dict:
    """The row above as the batch plans it for the scheduler whose initials are XX, with these cells changed."""
    booking = mchd.plan_booking({**ROW, "coverage": coverage, **cells}, "XX", TODAY)
    assert booking["problems"] == []
    return booking


@pytest.mark.parametrize("coverage, account", [(NOT_COVERED, mchd.MCHD_ACCOUNT), (COVERED, mchd.COA_ACCOUNT)])
def test_the_family_can_be_contacted_on_the_number_the_report_lists(county, places, coverage, account):
    """The interpreter makes the reminder call, so the report's number goes on the consumer with "Can Contact?" on.
    The batch says nothing about the box itself: the form has it on unless somebody unticks it."""
    booking = booked(coverage)
    assert "c_can_contact" not in booking["query"]
    ctx = built(county, places, booking)
    assert ctx["missing"] == []
    payload, = ctx["payloads"]
    assert payload["clientCompanyId"] == account
    assert (payload["consumer"]["phone"], payload["consumer"]["canContact"]) == ("+15035550142", True)
    assert "Reminder Call Needed" in payload["subject"] and payload["description"] == "Family Contact: 503-555-0142"


# --- HealthTrio found someone else of that last name and birth date -------------------------------------------
# A search by last name and birth date finds siblings born the same day. The answer's first name is compared with
# the row's each time the row is planned; a member ID names one person and is not doubted.

BY_NAME = {**COVERED, "how": "last name and birth date"}


def planned(coverage: dict, **cells) -> dict:
    return mchd.plan_booking({**ROW, "coverage": coverage, **cells}, "XX", TODAY)


def test_another_first_name_holds_the_row_and_nothing_is_taken_from_the_answer():
    b = planned({**BY_NAME, "first": "Alexa", "member_id": "ZZ999Z9Z_XYZ"})
    assert b["problems"] == ["HealthTrio found Alexa Example by the last name and birth date, not ALEX: for the same person, write the first "
                             "name as HealthTrio has it; for someone else, choose the account yourself"]
    assert (b["query"]["c_first"], b["query"]["c_last"]) == ("ALEX", "EXAMPLE")
    assert "ZZ999Z9Z_XYZ" not in b["query"].values() and "Example Plan" not in b["query"].values()


def test_the_same_person_under_another_spelling_is_settled_by_writing_the_name_as_healthtrio_has_it():
    b = planned({**BY_NAME, "first": "Alexa", "member_id": "ZZ999Z9Z_XYZ"}, patient="EXAMPLE, ALEXA")      # no new lookup needed
    assert b["problems"] == [] and b["query"]["c_first"] == "Alexa" and "ZZ999Z9Z_XYZ" in b["query"].values()


@pytest.mark.parametrize("coverage, cells", [
    (BY_NAME, {}),                                                              # the same first name
    (BY_NAME, {"patient": "EXAMPLE, ALEX JAMIE"}),                              # Epic adds the middle name
    ({**BY_NAME, "first": "Alex J"}, {"patient": "EXAMPLE, ALEX JAMIE"}),       # HealthTrio has only its initial
    ({**COVERED, "first": "Alexa"}, {}),                                        # found by member ID: one person, whatever the spelling
    ({**BY_NAME, "status": "expired", "first": "Alexa"}, {}),                   # no coverage: nothing of the answer is used anyway
])
def test_what_is_not_doubted(coverage, cells):
    assert planned(coverage, **cells)["problems"] == []


def test_the_scheduler_can_set_such_an_answer_aside_by_choosing_the_account():
    other = {**BY_NAME, "first": "Alexa", "member_id": "ZZ999Z9Z_XYZ"}
    multco = planned(other, coverage_override="MCHD")
    assert multco["problems"] == [] and multco["query"]["account"] == mchd.MCHD_ACCOUNT
    careoregon = planned(other, coverage_override="COA", medicaid="AB123C4D")
    assert careoregon["problems"] == [] and careoregon["query"]["account"] == mchd.COA_ACCOUNT
    assert careoregon["query"]["c_first"] == "ALEX" and "ZZ999Z9Z_XYZ" not in careoregon["query"].values()   # the row's own name and ID


def test_a_first_name_that_fits_two_people_found_is_asked_about():
    b = planned({**BY_NAME, "first": "Alex Jamie", "others": [{"first": "Alex Robin", "last": "Example"}]})
    assert b["problems"] == ["HealthTrio has more than one person ALEX could be (Alex Jamie Example, Alex Robin Example): "
                             "write the first name in full, as HealthTrio has it"]
    assert planned({**BY_NAME, "first": "Alex", "others": [{"first": "Alexa", "last": "Example"}]})["problems"] == []    # letter for letter: taken


def test_the_coverage_check_gives_healthtrio_the_first_name(web, county, monkeypatch):
    import services
    asked: list[tuple] = []

    class Signed:
        def lookup(self, member_id, asof, last_name="", dob=None, dental=False, first_name=""):
            asked.append((last_name, first_name, dental))
            return dict(NOT_COVERED)
    monkeypatch.setattr(services, "healthtrio", Signed())
    got = web.post("/mchd/coverage", json={"rows": [ROW]})
    assert got.status_code == 200 and asked == [("EXAMPLE", "ALEX", False)]
    assert got.get_json()["rows"][0]["booking"]["kind"] == "MCHD"
