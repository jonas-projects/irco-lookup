"""Which requests are CareOregon's: a county request form asks "If CareOregon, ..." of every request, and an
N/A there keeps the booking on the requester's own account. Made-up people and codes only."""

import pytest

import careoregon
import services

COUNTY_FORM = """Please indicate who needs to be filled for the service:  Russian interpreter

If CareOregon, then please provide your client's DOB & OHP #:   {answer}

Date:   12/15/2030
Start Time:  1:00
End Time:   1:45
Language: Russian
If on-site what is the Address: 100 Example St Rm 7 Gresham
Main contact Name: Requester One billing code 22-01-01
Telephone # 503-555-0101
Your client's name (LEP): Client One
"""


class NoHealthTrio:
    def lookup(self, *args, **kwargs):
        raise AssertionError("HealthTrio was asked about a request that isn't CareOregon's")


@pytest.mark.parametrize("answer", ["N/A", "n/a", "NA", "None", "No", "-", ""])
def test_a_county_forms_careoregon_question_answered_na_is_not_careoregon(answer):
    assert not careoregon.names_careoregon(COUNTY_FORM.format(answer=answer))


def test_the_same_form_quoted_in_a_reply_is_read_the_same_way():
    quoted = "\n".join(">> " + line for line in COUNTY_FORM.format(answer="N/A").splitlines())
    assert not careoregon.names_careoregon("Any news on this one?\n\n" + quoted)


def test_a_wrapped_question_answered_na_on_the_next_line_is_not_careoregon():
    text = "If CareOregon, then please provide your client's\nDOB & OHP #:   N/A\nDate: 12/15/2030"
    assert not careoregon.names_careoregon(text)


@pytest.mark.parametrize("text", [
    COUNTY_FORM.format(answer="01/02/2020, DM901T2V"),
    "Account name: Care Oregon\nClinic name: Example Clinic",
    "The client is covered by CareOregon.",
    "Is the client a CareOregon member? Yes",
])
def test_careoregon_named_or_answered_is_careoregon(text):
    assert careoregon.names_careoregon(text)


def test_a_county_request_stays_on_its_own_account(home, monkeypatch):
    monkeypatch.setattr(services, "healthtrio", NoHealthTrio())
    req = {"account": "Multco Developmental Disabilities (IDD)", "dates": ["2030-12-15"],
           "consumer": {"first": "Client", "last": "One"},
           "fields": {"Requester Tel #": "503-555-0101", "Access Code": "22-01-01",
                      "CareOregon Requesting Department or Networks Agency Name": "Multco Developmental Disabilities (IDD)",
                      "Clients First Name": "Client", "Clients Last Name": "One",
                      "Type of Care": "Physical", "Care Setting": "Office Outpatient"}}
    flags: list[str] = []
    assert careoregon.careoregon_coverage(COUNTY_FORM.format(answer="N/A"), req, flags) is None
    assert req["account"] == "Multco Developmental Disabilities (IDD)"
    assert req["fields"] == {"Requester Tel #": "503-555-0101", "Access Code": "22-01-01"}
    assert flags == []
