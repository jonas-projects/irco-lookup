"""Which Boostlingo language entry a request is booked under (localapp/languages.py).

Latin American Spanish is always booked as Spanish: Boostlingo's Latin American Spanish entries have no
interpreters, and IRCO's Spanish interpreters are all under Spanish.
"""

import json
from urllib.parse import parse_qsl, urlsplit

import pytest

import fakes
import languages

SPANISH = languages.preferred_id("Spanish")


@pytest.mark.parametrize("name", ["Latin American Spanish", "Spanish Latin American", "Spanish (Latin American)",
                                  "Spanish (Latin America)", "latin-american spanish", "Spanish Latino", "LatAm Spanish"])
def test_latin_american_spanish_is_booked_as_spanish(name):
    assert languages.booked_as(name) == "spanish"
    assert languages.preferred_id(name) == SPANISH


@pytest.mark.parametrize("name", ["Spanish", "Iberian Spanish", "Spanish European", "Spanish Sign Language (LSE)", "Latin", "Somali"])
def test_other_languages_keep_their_own_entry(name):
    assert languages.booked_as(name) == languages.norm(name)


def test_a_booking_under_latin_american_spanish_gets_spanish_proposed():
    """The Intake page's review of a requester-created appointment proposes the language from this check."""
    for entry in ("Latin American Spanish", "Spanish Latin American"):
        booked = next(l for l in languages.load()["languages"] if l["name"] == entry)
        check = languages.language_check(booked["id"])
        assert check and check["preferred_id"] == SPANISH and check["preferred"] == "Spanish"
    assert languages.language_check(SPANISH) is None


def _lang_ids(web, request: dict) -> tuple[str, list[str]]:
    answer = web.post("/new/paste", data={"payload": json.dumps(request)})
    assert answer.status_code == 303, answer.get_data(as_text=True)[:300]
    query = parse_qsl(urlsplit(answer.headers["Location"]).query, keep_blank_values=True)
    return dict(query).get("lang_to", ""), [v for k, v in query if k == "b_lang_to"]


def test_a_pasted_latin_american_spanish_request_is_booked_as_spanish(web, boostlingo):
    base = {"account": fakes.ACCOUNT_NAME, "requester": fakes.REQUESTER["email"], "interpreters": 1, "mode": "telephonic",
            "dates": ["2030-01-07"], "start": "9:30 AM", "end": "10:30 AM"}
    spanish, _ = _lang_ids(web, {**base, "language_to": "Spanish"})
    assert spanish
    latin, rows = _lang_ids(web, {**base, "language_to": "Latin American Spanish",
                                  "bookings": [{"dates": ["2030-01-08"], "start": "1:00 PM", "end": "2:00 PM",
                                                "language_to": "Spanish (Latin American)"}]})
    assert latin == spanish
    assert rows == [spanish]
    assert boostlingo.writes == []
