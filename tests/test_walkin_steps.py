"""Walk-in forms: the five steps in Boostlingo (appointments/walkins.py and the step functions of appointments/writes.py).

The fake below behaves as Boostlingo did when one sheet was processed by hand on 2026-12-22: an appointment created
for a time gone by is filed as Archived, adding an interpreter confirms them at once, action 38 completes it, a file
of type 2 is its signature, and the tags are the list last sent. Every person and number is made up.
"""

from __future__ import annotations

import copy
import json

import pytest

import fakes
from appointments import walkins, writes
from boostlingo import BoostlingoError
from core.ids import ARCHIVED, COMPLETED, CONFIRMED_ON_IT, SCHEDULED

STATE_NAMES = {ARCHIVED: "Archived", COMPLETED: "Completed", SCHEDULED: "Scheduled"}
TAGS = {725: "Verified Signature", 9: "Another tag"}
SAM = 77                     # the interpreter the sheet names
ACCOUNT = 34673
SHEET = b"%PDF-1.4 a made-up sheet"
PAYLOAD = {"clientCompanyId": ACCOUNT, "clientCompanyName": "CareOregon Networks", "startTime": "2026-12-16T00:30:00Z",
           "endTime": "2026-12-16T01:45:00Z", "timezone": "America/Los_Angeles", "subject": "417500 | East County Medical | Walk-in",
           "languageToId": 35, "translationTypeId": 1}


class Past(fakes.FakeBoostlingo):
    """The fake, with one walk-in's worth of behaviour. `listed`: who Boostlingo offers for the appointment;
    `filed_as`: the state a create lands in; `confirm_as`: the status an added interpreter gets; `lost`: writes that are
    answered with a success and then not applied ("create", "add", "complete", "file", "tags")."""

    def __init__(self):
        super().__init__()
        self.book: dict[int, dict] = {}
        self.files_of: dict[int, list[dict]] = {}
        self.listed, self.banned, self.lost = {SAM}, set(), set()
        self.filed_as, self.confirm_as = ARCHIVED, CONFIRMED_ON_IT
        self.answer("GET", "/api/web/appointment/appointment", lambda q, body: self.book[q["appointmentId"]])
        self.answer("GET", "/api/web/appointment/interpreters", lambda q, body: {
            "items": [{"id": i, "requiredName": f"Interpreter {i}", "blacklisted": i in self.banned} for i in sorted(self.listed)]})
        self.answer("GET", "/api/web/appointment/tags", {"items": [{"id": i, "name": n, "companyAccountIds": []} for i, n in TAGS.items()]})

    def _write(self, path, payload, file=None):
        status, body = super()._write(path, payload, file)
        if status != 200:
            return status, body
        if path == self.SAVE_PATH and not payload.get("id"):
            if "create" in self.lost:
                self.day.pop()
            else:
                row = self.day[-1]
                self.book[row["id"]] = {"id": row["id"], "accountUniqueId": row["accountUniqueId"], "appointmentStateId": self.filed_as,
                                        "appointmentStateName": STATE_NAMES[self.filed_as], "interpreters": [], "tags": [], "signed": False}
                self.files_of[row["id"]] = []
                self.answer("GET", f"/api/web/appointment/files/{row['id']}", lambda q, b, i=row["id"]: {"files": self.files_of[i]})
            return status, body
        record = self.book[payload["appointmentId"]]
        if path.endswith("/appointment/action") and payload["action"] == 2 and "add" not in self.lost:
            record["interpreters"] += [{"id": i, "name": f"Interpreter {i}", "status": {"id": self.confirm_as, "name": "Confirmed" if self.confirm_as == 5 else "Invited"}}
                                       for i in payload["actionInterpreterIds"]]
        elif path.endswith("/appointment/action") and payload["action"] == 38 and "complete" not in self.lost:
            record.update(appointmentStateId=COMPLETED, appointmentStateName="Completed")
        elif path.endswith("/appointment/tags") and "tags" not in self.lost:
            record["tags"] = [{"id": i, "name": TAGS[i]} for i in payload["appointmentTagIds"]]     # the list sent is the list it has
        elif path.endswith("/appointment/file") and "file" not in self.lost:
            self.files_of[record["id"]].append({"id": 600000 + len(self.writes), "appointmentId": record["id"], "name": "Signature",
                                                "filename": file[0], "fileType": payload["fileType"]})
            record["signed"] = True
        return status, body

    def sent(self) -> list[str]:
        """Each write, by what it does."""
        names = {2: "add", 38: "complete"}
        return ["create" if path == self.SAVE_PATH else names[payload["action"]] if path.endswith("/action") else path.rsplit("/", 1)[-1]
                for path, payload in self.writes]

    def one(self) -> dict:
        record, = self.book.values()
        return record


@pytest.fixture
def county(app_module, home, monkeypatch):
    client = Past()
    import services
    monkeypatch.setattr(services, "client", client)
    return client


def job(**changes) -> dict:
    return {**walkins.new_job(copy.deepcopy(PAYLOAD), "Tue, Dec 15, 4:30 PM, East County Medical", "COA", "2026-12-15T16:30:00", SAM, "Sam Sample",
                              original="scan 12.pdf", service_name="Medical", fallback_name="Medical (non-certified)"), **changes}


def run(j: dict, sheet=SHEET) -> dict:
    return walkins.run(j, sheet, "application/pdf")


# --- All five, in order ------------------------------------------------------------------------------------

def test_a_sheet_goes_through_its_five_steps_in_order(county):
    saves = []
    j = walkins.run(job(), SHEET, "application/pdf", save=lambda state: saves.append(list(state["done"])))

    assert j["done"] == ["create", "interpreter", "completed", "upload", "tag"] and "stopped" not in j and j["finished"]
    assert county.sent() == ["create", "add", "complete", "file", "tags"]                       # the sheet goes up before the tag
    record = county.one()
    number = str(record["accountUniqueId"])
    assert (j["id"], j["number"], j["date"]) == (record["id"], number, "12/15/2026")
    assert (record["appointmentStateName"], record["signed"], record["tags"]) == ("Completed", True, [{"id": 725, "name": "Verified Signature"}])
    assert [(i["id"], i["status"]["name"]) for i in record["interpreters"]] == [(SAM, "Confirmed")]
    # what was sent, step by step
    (_, created), (_, added), (_, completed), (_, filed), (_, tagged) = county.writes
    assert created == PAYLOAD
    assert added == {"appointmentId": record["id"], "action": 2, "actionInterpreterIds": [SAM]}
    assert completed == {"appointmentId": record["id"], "action": 38, "actionInterpreterIds": None}
    assert filed == {"appointmentId": record["id"], "fileType": 2}
    assert tagged == {"appointmentId": record["id"], "appointmentTagIds": [725], "isTraining": False}
    # the sheet is named for the account, the day and start of the visit, and the appointment's number
    assert county.uploads == [{"path": "/api/web/appointment/file", "name": f"CON_12.15.2026_16.30&{number}.pdf", "size": len(SHEET), "type": "application/pdf"}]
    assert j["file"] == f"CON_12.15.2026_16.30&{number}.pdf"
    assert saves[:5] == [["create"], ["create", "interpreter"], ["create", "interpreter", "completed"],
                         ["create", "interpreter", "completed", "upload"], ["create", "interpreter", "completed", "upload", "tag"]]
    assert j["said"]["create"] == f"Created as {number}. Boostlingo filed it as Archived."


def test_a_finished_sheet_done_again_changes_nothing(county):
    j = run(job())
    before = list(county.writes)
    again = run(j)
    assert again["done"] == list(walkins.STEPS) and county.writes == before


def test_the_created_appointment_is_in_the_saved_list(county):
    import settings
    j = run(job())
    saved, = [json.loads(line) for line in settings.SAVED_FILE.read_text(encoding="utf-8").splitlines()]
    assert (saved["id"], saved["number"], saved["subject"], saved["account"]) == (j["id"], j["number"], PAYLOAD["subject"], "CareOregon Networks")


def test_what_stays_of_a_finished_sheet_names_no_patient(county):
    j = run(job())
    assert walkins.kept_line(j) == {"number": j["number"], "date": "12/15/2026", "account": ACCOUNT, "kind": "COA",
                                    "file": j["file"], "finished": j["finished"]}


# --- A step that fails stops the sheet; carrying on starts at that step ------------------------------------------

def test_an_appointment_boostlingo_did_not_file_as_archived_is_left_alone(county):
    county.filed_as = SCHEDULED
    j = run(job())
    assert j["done"] == [] and j["stopped"]["step"] == "create"
    assert j["stopped"]["error"] == "Boostlingo filed it as Scheduled, not Archived, so nothing more was done to it. Look at it in Boostlingo."
    assert j["id"] == county.one()["id"] and j["number"], "the appointment's id and number are kept, so it is never created twice"
    assert county.sent() == ["create"]

    county.one().update(appointmentStateId=ARCHIVED, appointmentStateName="Archived")          # put right in Boostlingo by hand
    j = run(j)
    assert j["done"] == list(walkins.STEPS) and county.sent() == ["create", "add", "complete", "file", "tags"]


def test_an_interpreter_not_on_boostlingos_list_is_not_put_on(county):
    county.listed = {5, 6}
    j = run(job())
    assert j["done"] == ["create"] and j["stopped"] == {
        "step": "interpreter", "not_listed": True,
        "error": "Sam Sample is not listed under Medical for this appointment. Change its service type to Medical (non-certified) in Boostlingo, "
                 "then continue: the list is read again."}
    assert county.sent() == ["create"] and county.one()["interpreters"] == [], "nobody else is ever put on it"

    county.listed.add(SAM)                                                                      # the type was changed in Boostlingo
    j = run(j)
    assert j["done"] == list(walkins.STEPS) and county.sent().count("create") == 1


def test_an_interpreter_not_listed_with_no_other_type_to_try(county):
    county.listed = set()
    j = run(job(service_name="Multco Priority", fallback_name=""))
    assert j["stopped"]["error"] == "Sam Sample is not listed under Multco Priority for this appointment, so nobody was put on it. Look at it in Boostlingo."


def test_an_interpreter_the_account_does_not_use_is_not_put_on(county):
    county.banned = {SAM}
    j = run(job())
    assert j["stopped"]["step"] == "interpreter" and "not to be used for this account" in j["stopped"]["error"] and county.sent() == ["create"]


def test_an_interpreter_boostlingo_only_invited_stops_the_sheet(county):
    county.confirm_as = 1
    j = run(job())
    assert j["done"] == ["create"] and j["stopped"]["error"] == "Sam Sample is on it as Invited, not Confirmed. Confirm them in Boostlingo, then continue."
    assert "complete" not in county.sent()

    county.one()["interpreters"][0]["status"] = {"id": CONFIRMED_ON_IT, "name": "Confirmed"}    # confirmed in Boostlingo by hand
    j = run(j)
    assert j["done"] == list(walkins.STEPS) and county.sent().count("add") == 1, "they are not added a second time"


def test_someone_else_already_on_it_stops_the_sheet(county):
    j = run(job())                                                                              # all five, to have an appointment
    again = {**job(), "id": j["id"], "number": j["number"], "done": ["create"], "interpreter_id": 5, "interpreter": "Pat Example"}
    again = run(again)
    assert again["stopped"] == {"step": "interpreter", "error": "Someone else is already on it (1 interpreter). Look at it in Boostlingo."}


@pytest.mark.parametrize("lost, step, error, resent", [
    ("add", "interpreter", "Boostlingo took the request, but Sam Sample is not on the appointment. Look at it in Boostlingo.", "add"),
    ("complete", "completed", "Boostlingo took the request, but the appointment is still Archived.", "complete"),
    ("file", "upload", "Boostlingo took the upload, but CON_12.15.2026_16.30&{number}.pdf is not among the appointment's files.", "file"),
    ("tags", "tag", "Boostlingo took the request, but the appointment does not carry the Verified Signature tag.", "tags"),
])
def test_a_step_boostlingo_answers_but_does_not_apply_does_not_count(county, lost, step, error, resent):
    county.lost = {lost}
    j = run(job())
    assert j["stopped"] == {"step": step, "error": error.format(number=j["number"])}
    assert j["done"] == list(walkins.STEPS[:walkins.STEPS.index(step)])

    county.lost = set()
    j = run(j)
    assert j["done"] == list(walkins.STEPS) and county.sent().count("create") == 1 and county.sent().count(resent) == 2


def test_a_refusal_is_said_in_boostlingos_words_and_the_create_can_be_tried_again(county):
    county.write_answers = [(400, {"global": ["The requestor is not active."]})]
    j = run(job())
    assert j["stopped"] == {"step": "create", "error": "Boostlingo answered HTTP 400. The requestor is not active."}
    assert "number" not in j and "unsure" not in j and county.book == {}

    j = run(j)                                                                                  # refused means not created: once more is safe
    assert j["done"] == list(walkins.STEPS) and len(county.book) == 1


# --- Never a second appointment -----------------------------------------------------------------------------

def test_a_create_nobody_can_be_sure_of_is_not_tried_again_by_itself(county, monkeypatch):
    line = {"down": True}
    really_save = county.save_appointment

    def save(payload):
        if line["down"]:
            raise BoostlingoError("Couldn't reach Boostlingo (ReadTimeout).")
        return really_save(payload)
    monkeypatch.setattr(county, "save_appointment", save)
    j = run(job())
    assert j["unsure"] is True and j["stopped"]["step"] == "create"
    assert j["stopped"]["error"] == ("Couldn't reach Boostlingo (ReadTimeout). It may or may not have been created: look for it in Boostlingo before trying again.")

    line["down"] = False                                                                        # the connection is back
    j = run(j)
    assert county.sent() == [] and j["stopped"]["error"].startswith("It is not known whether Boostlingo created this one.")

    j = run(walkins.not_there(j))                                                               # the scheduler looked: it is not there
    assert j["done"] == list(walkins.STEPS) and county.sent().count("create") == 1


def test_an_appointment_found_by_hand_is_carried_on_with(county):
    first = run(job())                                                                          # it was created after all
    record = county.one()
    record.update(appointmentStateId=ARCHIVED, appointmentStateName="Archived", interpreters=[], tags=[], signed=False)
    county.files_of[record["id"]].clear()
    county.writes.clear()

    j = run(walkins.found_it({**job(), "unsure": True}, first["number"]))
    assert j["done"] == list(walkins.STEPS) and j["id"] == record["id"]
    assert county.sent() == ["add", "complete", "file", "tags"], "no second appointment is created"


def test_a_number_boostlingo_does_not_know_stops_the_sheet(county):
    j = run(walkins.found_it(job(), "1000000009999"))
    assert j["stopped"] == {"step": "create", "error": "Boostlingo has no appointment 1000000009999 to read back."} and county.sent() == []


def test_a_create_that_never_shows_up_is_not_repeated(county):
    county.lost = {"create"}
    j = run(job())
    assert j["stopped"]["step"] == "create" and j["number"] and "id" not in j
    county.lost = set()
    j = run(j)                                                                                  # it carries on looking for that number
    assert county.sent() == ["create"] and j["stopped"]["error"].startswith("Boostlingo has no appointment")


# --- What is already on the appointment ------------------------------------------------------------------------

def test_tags_the_appointment_already_has_are_sent_along(county):
    j = run(job(), sheet=None)                                                                  # stops at the upload: no file given
    assert j["stopped"] == {"step": "upload", "error": "The sheet's file is no longer here to upload."}
    county.one()["tags"] = [{"id": 9, "name": "Another tag"}]
    j = run(j)
    assert county.writes[-1][1]["appointmentTagIds"] == [9, 725]
    assert [t["name"] for t in county.one()["tags"]] == ["Another tag", "Verified Signature"]


def test_a_signature_already_there_is_not_uploaded_over(county):
    j = run(job(), sheet=None)
    record = county.one()
    county.files_of[record["id"]].append({"id": 1, "name": "Signature", "filename": "another sheet.pdf", "fileType": 2})
    j = run(j)
    assert j["stopped"]["error"] == (f"It already has a signature file (another sheet.pdf), so CON_12.15.2026_16.30&{j['number']}.pdf was not uploaded. "
                                     "Look at it in Boostlingo.")
    assert "file" not in county.sent()

    county.files_of[record["id"]][0]["filename"] = f"CON_12.15.2026_16.30&{j['number']}.pdf"    # the same sheet, uploaded earlier
    j = run(j)
    assert j["done"] == list(walkins.STEPS) and "file" not in county.sent()


def test_a_tag_boostlingo_does_not_have_is_said(county):
    county.answer("GET", "/api/web/appointment/tags", {"items": [{"id": 9, "name": "Another tag"}]})
    j = run(job())
    assert j["stopped"] == {"step": "tag", "error": "Boostlingo has no tag named Verified Signature for this account."}


def test_nothing_is_completed_without_a_confirmed_interpreter(county):
    j = run(job())
    record = county.one()
    record.update(appointmentStateId=ARCHIVED, appointmentStateName="Archived", interpreters=[])
    assert writes.mark_completed(record["id"]) == {"ok": False, "error": "No interpreter is confirmed on it yet, so it was not marked Completed."}
    record.update(appointmentStateId=SCHEDULED, appointmentStateName="Scheduled")
    assert writes.mark_completed(record["id"])["error"].startswith("It is Scheduled in Boostlingo, not Archived")


# --- The Multco file name, and a photo ------------------------------------------------------------------------

def test_a_multco_sheet_photographed(county):
    j = walkins.run(job(kind="MCHD", original="IMG_0042.JPEG"), b"\xff\xd8 a made-up photo", "image/jpeg")
    assert county.uploads[0]["name"] == f"MCHD_12.15.2026_16.30&{j['number']}.jpeg" and county.uploads[0]["type"] == "image/jpeg"


# --- In a dry run ---------------------------------------------------------------------------------------------

def test_in_a_dry_run_all_five_are_logged_and_nothing_is_asked_about_the_made_up_appointment(app_module, home, monkeypatch):
    client = fakes.DryRunBoostlingo(dry_log=home / "dry-run.jsonl")
    client.answer("GET", "/api/web/appointment/tags", {"items": [{"id": 725, "name": "Verified Signature"}]})
    import services
    monkeypatch.setattr(services, "client", client)

    j = run(job())

    assert j["done"] == list(walkins.STEPS) and j["dry"] is True and (j["id"], j["number"], j["date"]) == (-1, "DRY-1", "12/15/2026")
    assert [w["path"].rsplit("/", 1)[-1] for w in client.dry_writes] == ["appointment-edit", "action", "action", "file", "tags"]
    assert client.dry_writes[3]["file"] == {"name": "CON_12.15.2026_16.30&DRY-1.pdf", "size": len(SHEET), "type": "application/pdf"}
    assert client.paths_asked() == ["/api/web/appointment/tags"], "only the tag list is read: nothing about an appointment that does not exist"
    assert all("dry run" in said for said in j["said"].values())
    kept = (home / "dry-run.jsonl").read_text(encoding="utf-8")
    assert "made-up sheet" not in kept
