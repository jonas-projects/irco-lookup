"""No personal data in what the tests keep on disk: the recorded Boostlingo answers and the golden files.

Everything in them is made up or scrubbed (tests/capture_fixtures.py). These checks catch a real email address
or phone number slipping in when the fixtures are captured again or a golden file is regenerated. They cannot
recognise a name: read a changed fixture before committing it.
"""

import json
import re
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
FILES = sorted([*(TESTS / "fixtures").rglob("*.json"), *(TESTS / "golden").glob("*.json")])
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\d.])(?:\+?1[-. ]?)?\(?\d{3}\)?[-. ]?\d{3}[-. ]?\d{4}(?!\d)")
LINK = re.compile(r"https?://\S+")
MADE_UP_PHONE = re.compile(r"^(?:\+?1)?503555\d{4}$")          # 555 numbers are never assigned
PEOPLE = {"Requester One", "Requester Two", "Requester Three", "Requester Four", "Requester Five", "Requester Six",
          "Alex", "Example", "Alex Example", "Sam Sample", "Alex Example and Sam Example", "Group meeting"}
PERSON_KEYS = {"firstName", "lastName", "clientRequiredName", "clientName", "userFullName", "requiredName", "fullName"}


def strings(value, key=""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from strings(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v, key)
    elif isinstance(value, str) and value:
        yield key, value


def test_there_are_files_to_check():
    assert FILES


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_real_email_phone_or_person(path):
    found = list(strings(json.loads(path.read_text(encoding="utf-8"))))
    for key, text in found:
        for email in EMAIL.findall(text):
            assert email.endswith("@example.org"), f"{path.name}: {key} holds an email address that isn't made up"
        if key not in ("startTime", "endTime", "birthDate", "recurrenceUntil", "incidentDate", "duration", "placeId", "obfuscatedCirclePolylineEncoded"):
            for phone in PHONE.findall(LINK.sub(" ", text)):                      # a meeting link's id is not a phone number
                assert MADE_UP_PHONE.match(re.sub(r"\D", "", phone)), f"{path.name}: {key} holds a phone number that isn't a 555 one"
        if key in PERSON_KEYS:
            assert text in PEOPLE, f"{path.name}: {key} names someone the tests don't know"


def test_the_recorded_account_is_renamed():
    recorded = json.loads((TESTS / "fixtures" / "boostlingo" / "replies.json").read_text(encoding="utf-8"))
    names = {text for e in recorded["entries"] if "client-compan" in e["path"] for key, text in strings(e["reply"]) if key == "name"}
    assert names == {recorded["account_name"]}
    notes = [e["reply"] for e in recorded["entries"] if "/notes/" in e["path"]]
    assert notes == [{"notes": "Bill to the program office. Minimum booking 1 hour."}]
