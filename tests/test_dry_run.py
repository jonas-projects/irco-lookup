"""The dry-run switch on the one place writes to Boostlingo are sent from (Boostlingo._write).

With the switch on, nothing may be sent, not even a sign-in. With it off, the request must be the one the app
has always sent.
"""

import json

import pytest

import boostlingo as bl
import fakes
from boostlingo import Boostlingo, BoostlingoError

BASE = "https://boostlingo.invalid"
CREATE = {"clientCompanyId": 4424, "startTime": "2030-01-07T17:00:00Z", "subject": "A made-up booking"}
EDIT = {"id": 123456, "subject": "A changed subject"}


class Answer:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body
        self.content = b"" if body is None else json.dumps(body).encode()
        self.text = "" if body is None else json.dumps(body)

    def json(self):
        return self._body


class Wire:
    """Stands in for the requests module inside boostlingo.py and keeps every call."""
    RequestException = bl.requests.RequestException

    def __init__(self, write_answers=None):
        self.calls = []
        self.write_answers = list(write_answers or [])

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        if url.endswith("/api/web/account/signin"):
            return Answer(200, {"token": f"token-{sum(1 for c in self.calls if c[1].endswith('/signin'))}", "expiresAt": "2099-01-01T00:00:00Z"})
        return self.write_answers.pop(0) if self.write_answers else Answer(200, {"accountUniqueId": 1000000000001})

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return Answer(200, {})


@pytest.fixture
def wire(monkeypatch):
    w = Wire()
    monkeypatch.setattr(bl, "requests", w)
    return w


def test_dry_run_sends_nothing(wire, tmp_path):
    log = tmp_path / "data" / "dry-run.jsonl"
    client = Boostlingo(BASE, "someone@example.org", "not-a-real-password", dry_run=True, dry_log=log)

    assert client.save_appointment(CREATE) == (200, {"id": -1, "accountUniqueId": "DRY-1", "dryRun": True})
    assert client.save_appointment(CREATE) == (200, {"id": -2, "accountUniqueId": "DRY-2", "dryRun": True})
    assert client.update_appointment(EDIT) == (200, {"dryRun": True})
    assert client.broadcast(123456, [7, 8]) == (200, {"dryRun": True})

    assert wire.calls == [], "a dry run must not send anything, not even a sign-in"
    assert [w["path"] for w in client.dry_writes] == [Boostlingo.SAVE_PATH] * 3 + ["/api/web/appointment/action"]
    assert client.dry_writes[-1]["payload"] == {"appointmentId": 123456, "action": 2, "actionInterpreterIds": [7, 8]}
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [line["payload"] for line in lines] == [CREATE, CREATE, EDIT, client.dry_writes[-1]["payload"]]


def test_dry_run_numbers_carry_on_from_the_file(wire, tmp_path):
    log = tmp_path / "dry-run.jsonl"
    Boostlingo(BASE, "", "", dry_run=True, dry_log=log).save_appointment(CREATE)
    again = Boostlingo(BASE, "", "", dry_run=True, dry_log=log)
    assert again.save_appointment(CREATE)[1]["id"] == -2, "a made-up id must not be given twice in one data folder"


def test_dry_run_refuses_to_ask_about_a_made_up_appointment(wire):
    client = Boostlingo(BASE, "", "", dry_run=True)
    made_up = client.save_appointment(CREATE)[1]["id"]
    with pytest.raises(BoostlingoError, match="only in this dry run"):
        client.eligible_interpreters(made_up)
    with pytest.raises(BoostlingoError, match="only in this dry run"):
        client.edit_model(made_up)
    assert wire.calls == []


def test_without_dry_run_the_write_is_the_request_the_app_always_sent(wire):
    client = Boostlingo(BASE, "someone@example.org", "not-a-real-password", dry_run=False)

    assert client.save_appointment(CREATE) == (200, {"accountUniqueId": 1000000000001})

    signin, write = wire.calls
    assert signin[:2] == ("POST", f"{BASE}/api/web/account/signin")
    assert write == ("POST", f"{BASE}/api/web/appointment/appointment-edit",
                     {"json": CREATE, "headers": {"Authorization": "Bearer token-1"}, "timeout": 60})
    assert not client.dry_writes


def test_without_dry_run_each_writer_posts_to_its_own_address(wire):
    client = Boostlingo(BASE, "someone@example.org", "not-a-real-password", dry_run=False)
    client.update_appointment(EDIT)
    client.broadcast(123456, [7])
    sent = [(url, kwargs["json"]) for method, url, kwargs in wire.calls if not url.endswith("/signin")]
    assert sent == [(f"{BASE}/api/web/appointment/appointment-edit", EDIT),
                    (f"{BASE}/api/web/appointment/action", {"appointmentId": 123456, "action": 2, "actionInterpreterIds": [7]})]


# --- the writes for a visit entered afterwards: Completed, its tags, the signed sheet -----------------

SHEET = b"%PDF-1.4 a made-up sheet, not a real one"


def test_dry_run_sends_none_of_the_walk_in_writes(wire, tmp_path):
    log = tmp_path / "dry-run.jsonl"
    client = Boostlingo(BASE, "someone@example.org", "not-a-real-password", dry_run=True, dry_log=log)

    assert client.complete(123456) == (200, {"dryRun": True})
    assert client.set_tags(123456, [725]) == (200, {"dryRun": True})
    assert client.upload_signature(123456, "CON_12.15.2026_16.30&1000000000001.pdf", SHEET, "application/pdf") == (200, {"dryRun": True})

    assert wire.calls == [], "a dry run must not send anything, not even a sign-in"
    done, tagged, uploaded = client.dry_writes
    assert (done["path"], done["payload"]) == ("/api/web/appointment/action", {"appointmentId": 123456, "action": 38, "actionInterpreterIds": None})
    assert (tagged["path"], tagged["payload"]) == ("/api/web/appointment/tags", {"appointmentId": 123456, "appointmentTagIds": [725], "isTraining": False})
    assert (uploaded["path"], uploaded["payload"]) == ("/api/web/appointment/file", {"appointmentId": 123456, "fileType": 2})
    assert uploaded["file"] == {"name": "CON_12.15.2026_16.30&1000000000001.pdf", "size": len(SHEET), "type": "application/pdf"}
    kept = log.read_text(encoding="utf-8")
    assert "CON_12.15.2026_16.30&1000000000001.pdf" in kept and "made-up sheet" not in kept, "a file's contents are never kept"


def test_without_dry_run_the_walk_in_writes_are_the_requests_boostlingos_pages_send(wire):
    client = Boostlingo(BASE, "someone@example.org", "not-a-real-password", dry_run=False)
    client.complete(123456)
    client.set_tags(123456, [725, 9])
    client.upload_signature(123456, "MCHD_12.15.2026_16.30&1000000000001.jpeg", SHEET, "image/jpeg")
    done, tagged, uploaded = [(url, kwargs) for method, url, kwargs in wire.calls if not url.endswith("/signin")]
    head = {"Authorization": "Bearer token-1"}
    assert done == (f"{BASE}/api/web/appointment/action",
                    {"json": {"appointmentId": 123456, "action": 38, "actionInterpreterIds": None}, "headers": head, "timeout": 60})
    assert tagged == (f"{BASE}/api/web/appointment/tags",
                      {"json": {"appointmentId": 123456, "appointmentTagIds": [725, 9], "isTraining": False}, "headers": head, "timeout": 60})
    # the sheet goes as a browser sends an upload: a form with the file beside the two values, no JSON
    assert uploaded == (f"{BASE}/api/web/appointment/file",
                        {"data": {"appointmentId": "123456", "fileType": "2"},
                         "files": {"file": ("MCHD_12.15.2026_16.30&1000000000001.jpeg", SHEET, "image/jpeg")}, "headers": head, "timeout": 180})


def test_the_fake_keeps_an_upload_without_its_contents(boostlingo):
    boostlingo.upload_signature(800001, "CON_12.15.2026_16.30&1000000000001.pdf", SHEET, "application/pdf")
    assert boostlingo.writes == [("/api/web/appointment/file", {"appointmentId": 800001, "fileType": 2})]
    assert boostlingo.uploads == [{"path": "/api/web/appointment/file", "name": "CON_12.15.2026_16.30&1000000000001.pdf",
                                   "size": len(SHEET), "type": "application/pdf"}]


def test_the_tags_and_files_of_an_appointment_are_read(boostlingo):
    boostlingo.answer("GET", "/api/web/appointment/tags", {"items": [{"id": 725, "name": "Verified Signature", "companyAccountIds": []}, {"name": "no id"}]})
    boostlingo.answer("GET", "/api/web/appointment/files/800001", {"files": [{"id": 1, "name": "Signature", "filename": "x.pdf", "fileType": 2}]})
    assert boostlingo.tags(4424) == [{"id": 725, "name": "Verified Signature", "companyAccountIds": []}]
    assert boostlingo.asked[-1] == ("GET", "/api/web/appointment/tags", {"companyAccountId": 4424, "includeDeleted": False, "isTraining": False}, None)
    assert boostlingo.files(800001) == [{"id": 1, "name": "Signature", "filename": "x.pdf", "fileType": 2}]


def test_a_refusal_comes_back_as_status_and_body(wire):
    wire.write_answers = [Answer(400, {"global": ["Start time is in the past."]})]
    client = Boostlingo(BASE, "someone@example.org", "not-a-real-password", dry_run=False)
    assert client.save_appointment(CREATE) == (400, {"global": ["Start time is in the past."]})


def test_an_expired_token_signs_in_again_once(wire):
    wire.write_answers = [Answer(401), Answer(200, {"accountUniqueId": 5})]
    client = Boostlingo(BASE, "someone@example.org", "not-a-real-password", dry_run=False)
    assert client.save_appointment(CREATE) == (200, {"accountUniqueId": 5})
    assert [url.rsplit("/", 1)[-1] for _, url, _ in wire.calls] == ["signin", "appointment-edit", "signin", "appointment-edit"]
    assert wire.calls[-1][2]["headers"] == {"Authorization": "Bearer token-2"}


@pytest.mark.parametrize("value, dry", [(None, False), ("", False), ("0", False), ("no", False), ("false", False), ("off", False),
                                        ("1", True), ("yes", True), ("true", True), ("anything", True)])
def test_the_environment_decides_when_nothing_is_said(monkeypatch, value, dry):
    if value is None:
        monkeypatch.delenv("IRCO_TOOLS_DRY_RUN", raising=False)
    else:
        monkeypatch.setenv("IRCO_TOOLS_DRY_RUN", value)
    assert Boostlingo(BASE, "", "").dry_run is dry
    assert Boostlingo(BASE, "", "", dry_run=True).dry_run is True
    assert Boostlingo(BASE, "", "", dry_run=False).dry_run is False


def test_the_header_says_dry_run(web, boostlingo):
    assert b">This computer<" in web.get("/").data
    boostlingo.dry_run = True
    page = web.get("/").data
    assert b">Dry run<" in page and b">This computer<" not in page


def test_the_app_makes_its_own_client_dry(app_module, monkeypatch):
    """conftest sets IRCO_TOOLS_DRY_RUN, as the preview entry does; the client create_app() makes for itself must obey."""
    import services
    for name in ("client", "places", "healthtrio", "app"):
        monkeypatch.setattr(services, name, getattr(services, name))     # put back after the test
    app_module.create_app()
    assert type(services.client) is Boostlingo and services.client.dry_run is True


# --- a save through the page, in a dry run ---------------------------------------------------------

def form_query(web, request: dict) -> str:
    """The form's query string for a pasted request, as the page would send it with Save."""
    answer = web.post("/new/paste", data={"payload": json.dumps(request)})
    return answer.headers["Location"].split("?", 1)[1]


@pytest.fixture
def dry_web(app_module, web, home, monkeypatch, wire):
    """The app on a client whose reads are the fake's and whose writes take the real, dry path."""
    client = fakes.DryRunBoostlingo(dry_log=home / "dry-run.jsonl")
    import services
    monkeypatch.setattr(services, "client", client)
    return web, client, wire


def test_saving_in_a_dry_run_goes_through_the_whole_page_and_sends_nothing(dry_web, app_module, home):
    from test_new_appointment import REQUESTS
    web, client, wire = dry_web
    query = form_query(web, REQUESTS["onsite_single"])

    answer = web.post("/new/save", json={"query": query})

    assert answer.status_code == 200, answer.get_data(as_text=True)[:300]
    result, = answer.get_json()["results"]
    assert (result["ok"], result["id"], result["number"], result["date"]) == (True, -1, "DRY-1", "01/07/2030")
    assert wire.calls == [], "nothing may leave for Boostlingo in a dry run"
    kept, = [json.loads(line) for line in (home / "dry-run.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kept["path"] == Boostlingo.SAVE_PATH and kept["payload"]["subject"] == REQUESTS["onsite_single"]["subject"]
    import settings
    saved, = [json.loads(line) for line in settings.SAVED_FILE.read_text(encoding="utf-8").splitlines()]
    assert (saved["id"], saved["number"]) == (-1, "DRY-1")
    page = web.get("/saved").get_data(as_text=True)
    assert "DRY-1" in page and ">Dry run<" in page


def test_a_broadcast_after_a_dry_save_says_the_appointment_is_not_real(dry_web):
    from test_new_appointment import REQUESTS
    web, client, wire = dry_web
    query = form_query(web, REQUESTS["third_party_link"])       # asks for a broadcast to a requested interpreter

    result, = web.post("/new/save", json={"query": query}).get_json()["results"]

    assert result["ok"] and result["number"] == "DRY-1"
    assert result["broadcast"]["ok"] is False and "only in this dry run" in result["broadcast"]["error"]
    assert wire.calls == [] and len(client.dry_writes) == 1
    assert not [path for path in client.paths_asked() if path.endswith("/appointment/interpreters")], "Boostlingo was not asked about a made-up id"


def test_an_edit_and_a_broadcast_of_a_real_appointment_in_a_dry_run(dry_web):
    """Editing or broadcasting an appointment that exists reads it for real and stops at the write."""
    web, client, wire = dry_web
    assert client.update_appointment({"id": 800001, "subject": "A changed subject"}) == (200, {"dryRun": True})
    assert client.broadcast(800001, [7, 8]) == (200, {"dryRun": True})
    assert wire.calls == [] and [w["path"].rsplit("/", 1)[-1] for w in client.dry_writes] == ["appointment-edit", "action"]
