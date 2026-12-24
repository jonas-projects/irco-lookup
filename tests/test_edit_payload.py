"""The body IRCO lookup posts to change an existing appointment (Boostlingo.edit_payload).

Boostlingo's Update Appointment form loads a model and posts a trimmed copy of it back; posting the loaded model
as it is gets a bare HTTP 500. These tests pin the trimmed shape: which keys go back, the "not recorded" default
the form requires, and the timestamps written with milliseconds. The model below has the real one's keys with
made-up values.
"""

import copy

import pytest

import fakes
from boostlingo import Boostlingo

COUNTRY = dict(fakes.COUNTRY)
MODEL = {
    "duration": "PT1H", "endTime": "2030-01-07T18:30:00Z", "timezone": "America/Los_Angeles", "appointmentStateId": 2,
    "appointmentStateName": "New", "recordId": None,
    "editableProperties": [{"name": "Subject", "attribute": "None"}],
    "rateSettings": {"id": 70001, "clientRateInvoiceTypeId": 1, "clientOverrideRateInvoice": None, "interpreterRateInvoiceTypeId": 1,
                     "interpreterOverrideRateInvoice": None, "scheduledCallClientPaymentOption": None,
                     "scheduledCallInterpreterPaymentOption": None},
    "scheduledCallClientPaymentOptionSystemSetting": None, "scheduledCallInterpreterPaymentOptionSystemSetting": None,
    "fieldData": [{"fieldId": 1307, "value": "503-555-0101"}, {"fieldId": 8868, "value": "XX"}],
    "recalculateInterpreterRates": False, "keepConflictedInterpretersScheduled": False, "overrideWorkflow": True,
    "invitees": None, "qualificationRequirements": None, "changedProperties": None, "changedCustomFieldIds": None,
    "id": 800001, "parentAppointmentId": None, "startTime": "2030-01-07T17:30:00Z", "appointmentTypeId": 1, "clientAccountId": None,
    "clientCompanyId": fakes.ACCOUNT_ID, "clientCompanyName": fakes.ACCOUNT_NAME, "clientCompanyNotes": "", "clientRequiredName": None,
    "isClientCompanyDeleted": False, "recurrenceSettings": None, "languageFromId": 9, "languageToId": 35, "serviceTypeId": 20,
    "serviceSubTypeId": None, "otherServiceSubType": None,
    "consumer": {"id": 600001, "companyAccountId": fakes.ACCOUNT_ID, "isPublic": False, "companyAccount": {"id": fakes.ACCOUNT_ID, "name": fakes.ACCOUNT_NAME},
                 "fileId": None, "isDeleted": False, "consumerTypeId": 2, "consumerType": {"id": 2, "name": "Person"}, "firstName": "Alex",
                 "lastName": "Example", "name": "Alex Example", "phone": "+15035550142", "birthDate": "2015-03-04T00:00:00Z", "genderId": None,
                 "gender": None, "mobilePhone": None, "mrn": "000123", "pmi": None, "employer": None, "canContact": True, "incidentDate": None,
                 "isIncidentDateAllowed": False, "legalGuardian": None, "isLegalGuardianAllowed": False, "contactPhone": None,
                 "isContactPhoneAllowed": False, "location": None, "description": None, "email": None, "fullName": "Alex Example"},
    "subject": "In person at Example Program Office for a meeting", "description": "Requester: Requester One 503-555-0101", "notes": None,
    "priorityId": 1, "specialPriority": None, "interpreterPriorityId": 1, "interpreterSpecialPriority": "", "suggestedClientPriorityId": 1,
    "suggestedInterpreterPriorityId": 1, "translationTypeId": 1,
    "location": {"companyAccountLocationName": None, "companyAccountLocationId": None, "zoneId": None, "suite": None, "isUsa": True,
                 "displayName": "100 Example St, Portland, OR 97201, USA", "name": "100 Example St", "placeId": "fake-97201-100",
                 "latitude": 45.51, "longitude": -122.68, "obfuscatedLatitude": 45.51, "obfuscatedLongitude": -122.68,
                 "addressLine1": "100 Example St", "addressLine2": None, "city": "Portland", "state": "OR", "zipCode": "97201", "countryId": 185,
                 "country": COUNTRY, "streetAddress": "100 Example St, Portland, OR 97201, USA", "obfuscatedCirclePolylineEncoded": ""},
    "numberOfInterpreters": 1, "genderPreferenceId": 5, "autoBroadcastingEnabled": None, "autoConfirmEnabled": None,
    "autoConfirmConflictedEnabled": None, "invoiceBillablePartyId": None, "trainingFieldPolicyId": None, "numberOfTrainers": 0,
    "bookingChannel": None, "isOnsiteOrThirdPartyInterpretation": True, "isOPIInterpretation": False, "isVRIInterpretation": False,
}


@pytest.fixture
def model():
    return copy.deepcopy(MODEL)


def fields(body: dict) -> dict:
    return {f["fieldId"]: f["value"] for f in body["fieldData"]}


def test_only_the_forms_keys_go_back(boostlingo, model):
    body = boostlingo.edit_payload(model)
    assert list(body) == Boostlingo.EDIT_TOP
    assert set(body["location"]) == set(Boostlingo.EDIT_LOCATION)
    assert set(body["consumer"]) == set(Boostlingo.EDIT_CONSUMER)
    assert set(body["rateSettings"]) == set(Boostlingo.EDIT_RATES)
    for dropped in ("editableProperties", "appointmentStateName", "clientCompanyName", "endTime", "isOPIInterpretation"):
        assert dropped not in body
    assert "country" not in body["location"] and "fullName" not in body["consumer"] and "companyAccount" not in body["consumer"]


def test_nothing_changes_unless_asked(boostlingo, model):
    body = boostlingo.edit_payload(model)
    for key in ("id", "subject", "description", "notes", "languageFromId", "languageToId", "serviceTypeId", "translationTypeId",
                "clientCompanyId", "numberOfInterpreters", "genderPreferenceId", "timezone", "duration", "appointmentStateId"):
        assert body[key] == MODEL[key], key
    assert body["consumer"]["firstName"] == "Alex" and body["consumer"]["id"] == 600001
    assert body["location"]["addressLine1"] == "100 Example St"
    assert model == MODEL, "the model handed in is left as it was"


def test_changes_and_custom_fields_are_applied(boostlingo, model):
    body = boostlingo.edit_payload(model, fields={8868: "YY", "9230": "https://zoom.us/j/0000000000"}, subject="A new subject", description="New text")
    assert (body["subject"], body["description"]) == ("A new subject", "New text")
    assert fields(body)[8868] == "YY" and fields(body)[9230] == "https://zoom.us/j/0000000000"
    assert fields(body)[1307] == "503-555-0101", "a field that wasn't named keeps its value"


def test_the_form_always_lists_its_fields_and_defaults_to_not_recorded(boostlingo, model):
    listed = fields(boostlingo.edit_payload(model))
    assert set(Boostlingo.EDIT_FIELDS) <= set(listed)
    assert listed[Boostlingo.RECORDED_FIELD] == Boostlingo.NOT_RECORDED == 6444 and Boostlingo.RECORDED_FIELD == 3300
    assert listed[1309] is None and listed[9230] is None, "a question nobody answered is sent as null, as the form does"
    assert [f["fieldId"] for f in boostlingo.edit_payload(model)["fieldData"]] == sorted(listed)


def test_an_answer_about_recording_is_kept(boostlingo, model):
    model["fieldData"].append({"fieldId": 3300, "value": [6443]})
    assert fields(boostlingo.edit_payload(model))[3300] == [6443]


def test_times_are_written_with_milliseconds(boostlingo, model):
    body = boostlingo.edit_payload(model)
    assert body["startTime"] == "2030-01-07T17:30:00.000Z"
    assert body["assignmentDate"] == "2030-01-07T17:30:00Z", "the form sends this one as loaded"
    assert body["consumer"]["birthDate"] == "2015-03-04T00:00:00.000Z"


def test_the_fixed_parts_of_the_forms_body(boostlingo, model):
    body = boostlingo.edit_payload(model)
    assert body["overrideWorkflow"] is False and body["invitees"] == []
    assert body["clientPriorityChangedManually"] is False and body["interpreterPriorityChangedManually"] is False
    assert body["invoiceBillablePartyId"] == 0, "null is sent as 0"
    assert body["location"]["saveCompanyLocation"] is False and body["location"]["companyAccountLocationName"] == ""
    assert body["recurrenceSettings"] == {"recurrenceId": 5, "recurrenceInterval": None, "recurrenceUntil": None, "recurrenceAppointmentsNumber": 1,
                                          "daysOfWeek": None, "dayOfMonth": None, "weekOfMonth": None}
    assert body["changedProperties"] is None and body["changedCustomFieldIds"] is None


def test_the_suggested_priorities_are_asked_for_once_and_nothing_is_written(boostlingo, model):
    boostlingo.answer("POST", "/api/web/appointment/matching-priority", {"item1": 2, "item2": 3})
    body = boostlingo.edit_payload(model)
    assert (body["suggestedClientPriorityId"], body["suggestedInterpreterPriorityId"]) == (2, 3)
    (method, path, q, asked), = boostlingo.asked
    assert (method, path, q) == ("POST", "/api/web/appointment/matching-priority", None)
    assert asked == {"appointmentId": 800001, "companyAccountLocationId": None, "clientCompanyId": fakes.ACCOUNT_ID, "serviceTypeId": 20,
                     "translationTypeId": 1, "fromLanguageId": 9, "toLanguageId": 35, "timezone": "America/Los_Angeles",
                     "startTime": "2030-01-07T17:30:00.000Z"}
    assert boostlingo.writes == []


def test_an_appointment_without_a_place_or_a_person(boostlingo, model):
    model.update(location=None, consumer=None, rateSettings=None)
    body = boostlingo.edit_payload(model)
    assert body["location"] is None and body["consumer"] is None and body["rateSettings"] is None


def test_update_appointment_posts_the_body_to_the_forms_address(boostlingo, model):
    body = boostlingo.edit_payload(model, subject="A new subject")
    boostlingo.update_appointment(body)
    assert boostlingo.writes == [(Boostlingo.SAVE_PATH, body)]


def test_the_invite_list_goes_back_as_it_stands(boostlingo, model):
    """Posting an empty list empties it (seen on a test booking, 2026-12-17); the form sends each invitee back."""
    model["invitees"] = [{"id": 9001, "name": "Test Invitee", "email": None, "phone": "+15035550102", "attended": False,
                          "invitedDate": "2030-01-01T00:00:00Z"}]
    assert boostlingo.edit_payload(model, subject="New")["invitees"] == [
        {"id": 9001, "name": "Test Invitee", "email": "", "phone": "+15035550102", "invitedDate": None, "attended": False}]


def test_a_new_start_keeps_the_assignment_date_it_was_loaded_with(boostlingo, model):
    body = boostlingo.edit_payload(model, startTime="2030-01-07T19:00:00Z")
    assert body["startTime"] == "2030-01-07T19:00:00.000Z" and body["assignmentDate"] == "2030-01-07T17:30:00Z"
