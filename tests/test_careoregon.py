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


class Recording:
    """HealthTrio as a stand-in: records who was looked up and finds only the member ZZ123A4B."""

    def __init__(self):
        self.asked: list[str] = []

    def lookup(self, member, asof, last, dob, dental=False, first_name=""):
        self.asked.append(member)
        if member == "ZZ123A4B":
            return {"status": "active", "how": "member ID", "member_id": "ZZ123A4B_BRG", "plan": "Example Plan",
                    "first": "Client", "last": "One"}
        return {"status": "not found", "how": "birth date with the last name"}


CLINIC_FORM = """Insurance Billing: Care Oregon
Billing Code: 4840
Patient name: Client One
Patient DOB: 01/31/1990
Meeting passcode: QQ987B6C
Join: https://example.org/j/AB123C4D
Comments: {comments}
"""


def careoregon_request() -> dict:
    return {"account": "Example Family Medicine", "dates": ["2030-12-15"],
            "consumer": {"first": "Client", "last": "One", "dob": "1990-01-31"},
            "fields": {"Billing Code": "4840"}, "notes": ""}


def test_an_ohp_id_outside_the_ohp_field_is_used_for_the_lookup(home, monkeypatch):
    """A clinic's form put the client's OHP id alone in its Comments box: the reader left it in the notes as
    "meaning unclear" and the lookup searched by name and birth date only, which missed the member."""
    ht = Recording()
    monkeypatch.setattr(services, "healthtrio", ht)
    req = careoregon_request()
    flags = ["Comments field says only 'ZZ123A4B'; meaning unclear."]
    result = careoregon.careoregon_coverage(CLINIC_FORM.format(comments="ZZ123A4B"), req, flags)
    assert ht.asked == ["ZZ123A4B"]
    assert result["status"] == "active"
    assert req["fields"]["OHP/Billing Code"] == "ZZ123A4B_BRG"
    assert not any("meaning unclear" in f for f in flags)
    assert any("found in the email outside an OHP field" in f for f in flags)


def test_a_passcode_or_link_shaped_like_an_ohp_id_is_not_used(home, monkeypatch):
    ht = Recording()
    monkeypatch.setattr(services, "healthtrio", ht)
    result = careoregon.careoregon_coverage(CLINIC_FORM.format(comments="none"), careoregon_request(), [])
    assert ht.asked == [""]
    assert result["status"] == "not found"


def test_two_ohp_shaped_ids_are_left_for_the_scheduler(home, monkeypatch):
    ht = Recording()
    monkeypatch.setattr(services, "healthtrio", ht)
    flags: list[str] = []
    careoregon.careoregon_coverage(CLINIC_FORM.format(comments="ZZ123A4B or ZZ123A4C"), careoregon_request(), flags)
    assert ht.asked == [""]
    assert any("several ids shaped like an OHP id" in f for f in flags)


def test_ohp_ids_in_text():
    assert careoregon.ohp_ids_in("Member ID: ZZ123A4B.", "ZZ123A4B_BRG; zz123a4b", "CV12985A") == ["ZZ123A4B", "CV12985A"]
    assert careoregon.ohp_ids_in("Passcode ZZ123A4B", "mail me at ZZ123A4B@example.org", "XZZ123A4B") == []


def test_a_sibling_found_by_last_name_and_birth_date_gives_no_ohp_id(home, monkeypatch):
    """A search by last name and birth date finds everyone who shares them. The answer's first name must be the
    client's, or its OHP id and plan would go on another person's booking."""
    class ByName:
        def __init__(self, first):
            self.first, self.asked = first, []

        def lookup(self, member, asof, last, dob, dental=False, first_name=""):
            self.asked.append(first_name)
            return {"status": "active", "how": "last name and birth date", "first": self.first, "last": "One",
                    "member_id": "YY123A4B_BRG", "plan": "Example Plan"}

    sibling = ByName("Other")
    monkeypatch.setattr(services, "healthtrio", sibling)
    req, flags = careoregon_request(), []
    result = careoregon.careoregon_coverage(CLINIC_FORM.format(comments="none"), req, flags)
    assert sibling.asked == ["Client"]
    assert result["status"] == "not checked"
    assert "YY123A4B_BRG" not in req["fields"].values() and "Example Plan" not in req["fields"].values()
    assert flags[0].startswith("CareOregon request, coverage NOT verified: HealthTrio found Other One by the last name and birth date, "
                               "not Client; its OHP id and plan were not taken.")

    monkeypatch.setattr(services, "healthtrio", ByName("CLIENT"))               # the client, as HealthTrio writes the name
    req, flags = careoregon_request(), []
    assert careoregon.careoregon_coverage(CLINIC_FORM.format(comments="none"), req, flags)["status"] == "active"
    assert req["fields"]["OHP/Billing Code"] == "YY123A4B_BRG"
