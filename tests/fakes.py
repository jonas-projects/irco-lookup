"""Stand-ins for the services IRCO lookup talks to, so no test reaches Boostlingo, Google or HealthTrio.

FakeBoostlingo is the real client with the HTTP taken out: every read is answered from recorded answers
(tests/fixtures/boostlingo/replies.json, captured and scrubbed by tests/capture_fixtures.py) or from the made-up
ones below, and every write is kept in `writes` instead of being sent. A read nobody recorded fails the test and
names the request, so a change in what the app asks Boostlingo shows up at once.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from boostlingo import Boostlingo, BoostlingoError
from places import Places

FIXTURES = Path(__file__).resolve().parent / "fixtures"
_recorded = json.loads((FIXTURES / "boostlingo" / "replies.json").read_text(encoding="utf-8"))
ACCOUNT_ID: int = _recorded["account_id"]           # the one client account the fixtures know
ACCOUNT_NAME: str = _recorded["account_name"]
REQUESTER = {"id": next(p["id"] for e in _recorded["entries"] if e["path"] == "/api/web/appointment/clients" for p in e["reply"]["items"]),
             "email": "requester1@example.org", "name": "Requester One"}

SAVED_LOCATION_ID = 900001
OTHER_ACCOUNT_LOCATION_ID = 900002
PLACE_KEY = "google:fake-place-1"
COUNTRY = {"id": 185, "name": "United States", "code": "US", "hasBpinProtocol": False, "hasTheBeforeName": True}


def _address(name: str, street: str, city: str, zipcode: str, lat: float, lng: float) -> dict:
    """An address the way Boostlingo's saved locations carry it. Every value is made up."""
    display = f"{street}, {city}, OR {zipcode}, USA"
    return {"name": name, "placeId": f"fake-{zipcode}-{street.split()[0]}", "latitude": lat, "longitude": lng,
            "obfuscatedLatitude": lat, "obfuscatedLongitude": lng, "addressLine1": street, "addressLine2": None,
            "city": city, "state": "OR", "zipCode": zipcode, "countryId": 185, "country": dict(COUNTRY),
            "streetAddress": display, "displayName": display, "obfuscatedCirclePolylineEncoded": ""}


SAVED_LOCATIONS = [
    {"id": SAVED_LOCATION_ID, "companyAccountId": ACCOUNT_ID, "companyAccountName": ACCOUNT_NAME, "name": "Example Program Office", "zoneId": 1,
     "location": _address("Example Program Office", "100 Example St", "Portland", "97201", 45.51, -122.68)},
    {"id": OTHER_ACCOUNT_LOCATION_ID, "companyAccountId": ACCOUNT_ID + 1, "companyAccountName": "Another Example Account", "name": "Another Office",
     "zoneId": 1, "location": _address("Another Office", "100 Example St", "Portland", "97201", 45.51, -122.68)},
]


def list_row(appointment_id: int, number: int, start: str, end: str, **changes) -> dict:
    """One row of Boostlingo's appointment list (POST appointment/appointments). Every value is made up."""
    row = {"id": appointment_id, "accountUniqueId": number, "companyAccountId": 3320, "timezone": "America/Los_Angeles",
           "startTime": start, "endTime": end, "title": "In person at Example Program Office for a meeting | No Reminder Call Needed",
           "state": 2, "appointmentStateUpdatedDate": start, "timeInAppointmentState": "PT3H", "companyName": ACCOUNT_NAME,
           "companyId": ACCOUNT_ID, "clientName": REQUESTER["name"], "clientId": REQUESTER["id"], "languageFromId": 9, "languageToId": 35,
           "location": "100 Example St, Portland, OR 97201, USA", "companyLocationName": None, "autoBroadcastingEnabled": False,
           "autoConfirmEnabled": True, "edited": False, "parentAccountUniqueId": None, "signatureRequired": False, "signed": False,
           "scheduledStartTime": None, "scheduledEndTime": None, "isRevised": False, "revisedByAdmin": None,
           "consumer": {"consumerTypeId": 2, "firstName": "Group meeting", "lastName": None, "phone": None, "fileId": None},
           "invitees": [], "translationTypeId": 1, "appointmentTypeId": 1, "numberOfInterpreters": None, "laneInterpreterStatus": None,
           "interpreters": [], "hiddenPrivacyProperties": None, "isTraining": False, "source": 1}
    row.update(changes)
    return row


class FakeBoostlingo(Boostlingo):
    def __init__(self):
        super().__init__("https://boostlingo.invalid", "", "", dry_run=False)
        self.asked: list[tuple[str, str, object, object]] = []    # every read: (method, path, q, body)
        self.writes: list[tuple[str, dict]] = []                  # every write: (path, payload)
        self.uploads: list[dict] = []                             # every file sent with a write: path, name, size, type
        self.write_answers: list[tuple[int, object]] = []         # answers for the next writes, in order; then a success
        self.day: list[dict] = []                                 # the rows the appointment list answers with
        self._entries: list[dict] = copy.deepcopy(_recorded["entries"])
        self.answer("GET", "/api/web/zones/locations", {"items": SAVED_LOCATIONS, "totalPages": 1, "totalItems": len(SAVED_LOCATIONS)})
        self.answer("GET", "/api/web/appointment/clients", self._requesters_matching)   # a search within the account's requesters
        self.answer("GET", "/api/web/consumers/consumer", {"items": [], "totalPages": 1, "totalItems": 0})
        self.answer("GET", "/api/web/clients/client", {"items": [], "totalPages": 1, "totalItems": 0})
        self.answer("GET", "/api/web/clients/users-list", {"items": [], "totalPages": 1, "totalItems": 0})
        self.answer("POST", "/api/web/appointment/matching-priority", {"item1": 1, "item2": 1})
        self.answer("POST", "/api/web/appointment/appointments", lambda q, body: {"appointments": list(self.day), "appointmentIds": []})

    def answer(self, method: str, path: str, reply, q=None, body=None, exact: bool = False) -> None:
        """Answer a read with this from now on. `reply` may be a function of (q, body). With exact, only a request
        with exactly this q and body gets it; otherwise every request to the path does, unless an exact one fits."""
        self._entries.insert(0, {"method": method, "path": path, "q": q, "body": body, "reply": reply, "any": not exact})

    def _requesters_matching(self, q, body) -> dict:
        everyone = next(e["reply"] for e in _recorded["entries"] if e["path"] == "/api/web/appointment/clients")
        term = str((q or {}).get("searchString") or "").lower()
        items = [p for p in everyone["items"] if term in f"{p.get('name')} {p.get('email')}".lower()]
        return {**everyone, "items": items, "totalItems": len(items)}

    def _token_now(self) -> str:
        raise AssertionError("a test tried to sign in to Boostlingo")

    def _request(self, method: str, path: str, q: dict | None = None, body: dict | None = None):
        if self.dry_run and self._dry_id(q, body):   # as the real client does, before anything is asked
            raise BoostlingoError("That appointment exists only in this dry run; nothing was sent to Boostlingo.")
        self.asked.append((method, path, copy.deepcopy(q), copy.deepcopy(body)))
        same = lambda a, b: json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)   # noqa: E731
        candidates = [e for e in self._entries if e["method"] == method and e["path"] == path]
        hit = next((e for e in candidates if not e.get("any") and same(e["q"], q) and same(e["body"], body)), None) \
            or next((e for e in candidates if e.get("any")), None)
        if hit is None:
            raise AssertionError(f"no recorded Boostlingo answer for {method} {path} q={q} body={body}")
        reply = hit["reply"](q, body) if callable(hit["reply"]) else hit["reply"]
        return copy.deepcopy(reply)

    def _write(self, path: str, payload: dict, file=None) -> tuple[int, object]:
        self.writes.append((path, copy.deepcopy(payload)))
        if file:
            self.uploads.append({"path": path, "name": file[0], "size": len(file[1]), "type": file[2]})
        if self.write_answers:
            return self.write_answers.pop(0)
        if path == self.SAVE_PATH and not (payload or {}).get("id"):
            # What Boostlingo answers a create with: a number and no id. The app then finds the id in the appointment
            # list, so the new appointment joins the rows that list answers with.
            number = 1000000000000 + len(self.writes)
            self.day.append(list_row(800000 + len(self.writes), number, payload.get("startTime"), payload.get("endTime"),
                                     title=payload.get("subject") or "", companyId=payload.get("clientCompanyId"),
                                     companyName=payload.get("clientCompanyName") or "", languageToId=payload.get("languageToId"),
                                     translationTypeId=payload.get("translationTypeId"), clientId=payload.get("clientAccountId")))
            return 200, {"accountUniqueId": number, "parentAppointmentId": None,
                         "qualificationRequirementsPersistence": None, "seriesReportId": None}
        return 200, None

    def paths_asked(self) -> list[str]:
        return [path for _, path, _, _ in self.asked]


class FakePlaces:
    """The address search: one made-up place, found for any text of three characters or more."""
    provider = "google"

    def __init__(self):
        self.searched: list[str] = []

    def suggest(self, text: str, limit: int = 6) -> list[dict]:
        self.searched.append(text)
        if len((text or "").strip()) < 3:
            return []
        return [{"key": PLACE_KEY, "label": "200 Example Ave", "detail": "Gresham, OR 97030, USA"}]

    def resolve(self, key: str) -> dict | None:
        if key != PLACE_KEY:
            return None
        return Places._location("200 Example Ave", "200 Example Ave, Gresham, OR 97030, USA", "200 Example Ave", "Gresham", "OR", "97030",
                                45.5, -122.43, "fake-place-1", True)


class FakeHealthTrio:
    """No HealthTrio window is open, and nothing may open one or look anyone up."""

    def status(self) -> dict:
        return {"open": False, "signed_in": False, "signing_in": False, "error": ""}

    def ping(self) -> bool:
        return False

    def open(self) -> dict:
        raise AssertionError("a test tried to open a HealthTrio window")

    def lookup(self, *args, **kwargs) -> dict:
        raise AssertionError("a test tried to look someone up in HealthTrio")


class DryRunBoostlingo(FakeBoostlingo):
    """The fake's reads with the real client's write path, switched to a dry run: what a development copy runs."""
    _write = Boostlingo._write

    def __init__(self, dry_log=None):
        super().__init__()
        self.dry_run = True
        self.dry_log = dry_log
