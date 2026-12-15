"""Write what every page answers, with the fake clients and made-up data, into a folder.

    .venv/Scripts/python.exe tests/page_snapshot.py <folder>

For restructuring: take a snapshot before the change and another after, then compare the two folders
(`diff -r before after`). Identical folders mean no page changed, down to the last character. Take both on the
same day: a few lines depend on today's date ("starts in 3 days", tomorrow's default broadcast time).

Everything in it is made up. It is a tool, not a test: pytest does not collect it.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401  (sets the environment: temporary data folder, no timers, dry run, blank logins)
import fakes  # noqa: E402

DAY = "2030-01-07"
NUMBER = 1000000000001


def interpreter(i: int, name: str, status: str) -> dict:
    return {"id": i, "roleId": 4, "adminRole": None, "name": name, "automaticallyAssigned": False, "automaticallyScheduled": False,
            "status": {"id": 1, "name": status}, "isTrainer": False}


def day_rows() -> list[dict]:
    row = fakes.list_row
    return [
        row(800001, NUMBER, f"{DAY}T17:00:00Z", f"{DAY}T18:00:00Z", state=2, timeInAppointmentState="P3DT2H"),
        row(800002, NUMBER + 1, f"{DAY}T17:00:00Z", f"{DAY}T18:00:00Z", state=5, interpreters=[interpreter(1, "Alex Example", "Confirmed")],
            title="In person at Example Program Office for a meeting | Requested: Sam Sample"),
        row(800003, NUMBER + 2, f"{DAY}T17:30:00Z", f"{DAY}T18:00:00Z", state=3, translationTypeId=9, languageToId=32,
            title="Virtual session", location="", interpreters=[interpreter(2, "Sam Sample", "Invited")]),
        row(800004, NUMBER + 3, f"{DAY}T19:00:00Z", f"{DAY}T21:30:00Z", state=5, translationTypeId=4, languageToId=41,
            title="In person Simultaneous at Example Hall for a workshop", interpreters=[interpreter(1, "Alex Example", "Confirmed")]),
        row(800005, NUMBER + 4, f"{DAY}T22:00:00Z", f"{DAY}T23:00:00Z", state=8, translationTypeId=3, languageToId=149,
            title="Telephonic for a check-in", location="", appointmentStateUpdatedDate=f"{DAY}T20:00:00Z"),
        row(800006, NUMBER + 5, "2030-01-08T06:30:00Z", "2030-01-08T07:30:00Z", state=7, languageToId=35,
            consumer={"consumerTypeId": 2, "firstName": "Alex", "lastName": "Example", "phone": None, "fileId": None}),
    ]


RECORD = {
    "id": 800001, "accountUniqueId": NUMBER, "duration": "PT1H", "timezone": "America/Los_Angeles", "appointmentStateId": 2,
    "appointmentStateName": "New", "appointmentStateUpdatedDate": "2030-01-04T15:00:00Z", "timeInAppointmentState": "P3DT2H",
    "companyAccountName": "IRCO Example", "clientCompanyId": fakes.ACCOUNT_ID, "clientCompanyName": fakes.ACCOUNT_NAME,
    "clientCompanyNotes": "", "clientRequiredName": "Requester One", "clientEmail": "requester1@example.org",
    "clientPhoneNumber": "503-555-0101", "clientAccountId": fakes.REQUESTER["id"],
    "interpreters": [interpreter(1, "Alex Example", "Invited"), {**interpreter(2, "", "Invited")}],
    "startTime": f"{DAY}T17:00:00Z", "endTime": f"{DAY}T18:00:00Z", "appointmentTypeId": 1, "languageFromId": 9, "languageToId": 35,
    "serviceTypeId": 20, "serviceSubTypeId": None, "translationTypeId": 1, "genderPreferenceId": 5, "numberOfInterpreters": 1,
    "priorityId": 1, "interpreterPriorityId": 1, "subject": "In person at Example Program Office for a meeting | No Reminder Call Needed",
    "description": "Requester: Requester One 503-555-0101", "notes": "A note for the project manager.", "recordId": None,
    "consumer": {"id": 600001, "consumerTypeId": 2, "consumerType": {"id": 2, "name": "Person"}, "firstName": "Alex", "lastName": "Example",
                 "name": "Alex Example", "phone": "+15035550142", "birthDate": "2015-03-04T00:00:00Z", "mrn": "000123", "canContact": True},
    "location": {"companyAccountLocationName": "Example Program Office", "companyAccountLocationId": fakes.SAVED_LOCATION_ID, "suite": "Room 12",
                 "displayName": "100 Example St, Portland, OR 97201, USA", "name": "100 Example St, Portland, OR 97201, USA",
                 "addressLine1": "100 Example St", "addressLine2": None, "city": "Portland", "state": "OR", "zipCode": "97201",
                 "streetAddress": "100 Example St, Portland, OR 97201, USA", "countryId": 185},
    "customForm": {"fieldPolicyId": 1, "fields": [{"fieldId": 1307, "label": "Requester Tel #", "value": "503-555-0101", "fieldFormatTypeId": 3},
                                                  {"fieldId": 3300, "label": "Will this meeting be recorded?", "value": [6444], "fieldFormatTypeId": 3,
                                                   "options": [{"id": 6444, "name": "No this meeting is not recorded"}]}]},
    "callJoiningLink": "", "phoneNumbers": [], "isRecurring": False, "edited": True, "recurrenceSettings": None,
}
HISTORY = {"history": [
    {"dateOccured": "2030-01-04T15:00:00Z", "comment": "", "parameters": None, "eventId": 1, "userAccountId": 1, "userFullName": "Requester One"},
    {"dateOccured": "2030-01-04T16:00:00Z", "comment": "", "parameters": None, "eventId": 12, "userAccountId": 2, "userFullName": "Sam Sample"},
]}

SAVED = [
    {"saved_at": "2030-01-02T18:00:00+00:00", "id": 800001, "number": str(NUMBER), "account": fakes.ACCOUNT_NAME, "start": f"{DAY}T17:00:00Z",
     "end": f"{DAY}T18:00:00Z", "timezone": "America/Los_Angeles", "subject": "In person at Example Program Office for a meeting",
     "language": "Spanish", "boostlingo_url": f"https://boostlingo.invalid/ng/#/app/interpreter/viewer/appointment/{NUMBER}",
     "broadcast": 12, "broadcast_error": ""},
    {"saved_at": "2030-01-02T18:05:00+00:00", "id": 800002, "number": str(NUMBER + 1), "account": fakes.ACCOUNT_NAME, "start": f"{DAY}T19:00:00Z",
     "end": f"{DAY}T20:30:00Z", "timezone": "America/Los_Angeles", "subject": "Zoom for a parent meeting | Requested: Sam Sample", "language": "Russian",
     "boostlingo_url": f"https://boostlingo.invalid/ng/#/app/interpreter/viewer/appointment/{NUMBER + 1}", "broadcast": 0,
     "broadcast_error": "Requested interpreter: Sam Sample isn't in Boostlingo's eligible list for this appointment; nobody was invited."},
    {"saved_at": "2030-01-03T01:00:00+00:00", "id": 800003, "number": str(NUMBER + 2), "account": "Example Clinic", "start": "2030-01-09T23:00:00Z",
     "end": "2030-01-10T00:00:00Z", "timezone": "America/Denver", "subject": "Telephonic for a check-in", "language": "Somali", "boostlingo_url": "",
     "broadcast": 0, "broadcast_error": "", "broadcast_scheduled": "2030-01-08T16:00:00Z"},
    {"saved_at": "2030-01-03T02:00:00+00:00", "id": 800004, "number": "", "account": "Example Clinic", "start": "2030-01-10T17:00:00Z",
     "end": "2030-01-10T18:00:00Z", "timezone": "America/Los_Angeles", "subject": "", "language": "", "boostlingo_url": ""},
]
QUEUE = [
    {"id": "800003-1", "appointment_id": 800003, "number": str(NUMBER + 2), "label": "Thu Jan 9 · Somali", "account": "Example Clinic",
     "due": "2030-01-08T16:00:00Z", "requested": "", "created_at": "2030-01-03T01:00:00+00:00", "status": "pending"},
    {"id": "800002-1", "appointment_id": 800002, "number": str(NUMBER + 1), "label": "Mon Jan 7 · Russian", "account": fakes.ACCOUNT_NAME,
     "due": "2030-01-05T16:00:00Z", "requested": "Sam Sample", "created_at": "2030-01-02T18:05:00+00:00", "status": "sent",
     "done_at": "2030-01-05T16:00:20+00:00", "result": {"ok": True, "sent": 1, "banned": 0, "conflicts": 0, "broadcast_only": False,
                                                        "names": ["Sam Sample"], "requested": "Sam Sample", "unmatched": [], "banned_names": []}},
    {"id": "800001-1", "appointment_id": 800001, "number": str(NUMBER), "label": "Mon Jan 7 · Spanish", "account": fakes.ACCOUNT_NAME,
     "due": "2030-01-04T16:00:00Z", "requested": "", "created_at": "2030-01-02T18:00:00+00:00", "status": "skipped",
     "done_at": "2030-01-04T16:00:10+00:00", "result": {"ok": False, "error": "Not sent: the appointment is Scheduled."}},
    {"id": "800004-1", "appointment_id": 800004, "number": "", "label": "Fri Jan 10", "account": "Example Clinic", "due": "2030-01-09T16:00:00Z",
     "requested": "", "created_at": "2030-01-03T02:00:00+00:00", "status": "canceled", "done_at": "2030-01-03T03:00:00+00:00"},
]
GROUPS = [
    {"id": "800001-1", "label": "Example family", "created_at": "2030-01-02T18:00:00+00:00", "status": "waiting", "until": "2030-01-04T16:10:00+00:00",
     "interpreter": None, "first": {"id": 800001, "number": str(NUMBER), "label": "Mon 01/07/2030 9:00 AM · Example Clinic · Spanish"},
     "rest": [{"id": 800002, "number": str(NUMBER + 1), "label": "Mon 01/07/2030 10:00 AM · Example Clinic · Spanish", "status": "held"}]},
]


def pages(query: str) -> list[str]:
    return ["/", "/?n=123", "/email", "/lookup?n=" + str(NUMBER), "/lookup?n=1000000000099", "/lookup?n=", "/find?from=requester1@example.org&name=Requester+One",
            "/find?q=Example", "/find", "/address?q=100+Example+St", "/address", f"/day?date={DAY}", f"/day?date={DAY}&show=all",
            f"/day?date={DAY}&show=all&lang=Spanish&q=example", "/new", "/new?q=Example", f"/new?account={fakes.ACCOUNT_ID}", "/new?" + query,
            "/new.json?" + query, "/new/duplicates.json?" + query, f"/new/requesters.json?account={fakes.ACCOUNT_ID}",
            f"/new/places.json?q=100+Example&account={fakes.ACCOUNT_ID}&onsite=1", "/save", "/saved", "/broadcasts", "/table", "/ohp",
            "/ohp/status?job=nothing", "/mchd", "/intake", "/static/site.css"]


def clean(data: bytes, home: Path) -> bytes:
    """The answer with this run's temporary data folder named the same way every time."""
    return data.replace(str(home).encode(), b"<data folder>").replace(json.dumps(str(home))[1:-1].encode(), b"<data folder>")


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    import app
    import newform
    from test_new_appointment import REQUESTS

    newform.after_hours = lambda now=None: False   # the same snapshot by day and by night: a broadcast starts out as "right after saving"
    client = fakes.FakeBoostlingo()
    client.day = day_rows()
    client.answer("GET", "/api/web/appointment/appointment", RECORD)
    client.answer("GET", f"/api/web/appointment/history/{RECORD['id']}", HISTORY)
    client.answer("GET", "/api/web/clients/client", {"items": [{"id": fakes.ACCOUNT_ID, "name": fakes.ACCOUNT_NAME}], "totalPages": 1, "totalItems": 1})
    client.answer("GET", "/api/web/clients/users-list", {"items": [{"id": fakes.REQUESTER["id"], "requiredName": "Requester One",
                                                                    "email": "requester1@example.org", "contact": "503-555-0101"}]})
    flask_app = app.create_app(client, fakes.FakePlaces(), fakes.FakeHealthTrio())
    home = conftest.SESSION_HOME
    home.mkdir(parents=True, exist_ok=True)
    (home / "saved.jsonl").write_text("".join(json.dumps(e) + "\n" for e in SAVED), encoding="utf-8")
    (home / "broadcasts.json").write_text(json.dumps(QUEUE), encoding="utf-8")
    (home / "groups.json").write_text(json.dumps(GROUPS), encoding="utf-8")

    web = flask_app.test_client()
    answer = web.post("/new/paste", data={"payload": json.dumps(REQUESTS["several_dates_and_rows"])})
    query = answer.headers["Location"].split("?", 1)[1]
    for n, path in enumerate(pages(query), start=1):
        got = web.get(path)
        name = f"{n:02d}" + re.sub(r"[^A-Za-z0-9]+", "_", path.split("?")[0]).rstrip("_") + ("_q" if "?" in path else "") + ".txt"
        (out / name).write_bytes(f"{path[:150]}\n{got.status_code} {got.content_type}\n\n".encode() + clean(got.data, home))
    posts = [("/new/paste", {"payload": "not json"}), ("/save", {"payload": json.dumps({"startTime": f"{DAY}T17:00:00Z", "clientCompanyId": fakes.ACCOUNT_ID})})]
    for n, (path, data) in enumerate(posts, start=1):
        got = web.post(path, data=data)
        (out / f"post{n:02d}{path.replace('/', '_')}.txt").write_bytes(f"{path}\n{got.status_code} {got.content_type}\n\n".encode() + clean(got.data, home))
    (out / "log.txt").write_text(re.sub(r"(?m)^\S+", "<time>", (home / "lookups.log").read_text(encoding="utf-8")), encoding="utf-8")
    assert client.writes == [], "a snapshot must not write"
    print(f"{len(list(out.iterdir()))} files in {out}")


if __name__ == "__main__":
    main()
