"""The intake skill's CareOregon coverage check: `intake.py --coverage` asks the running app, which reads the
HealthTrio window you are signed in to. It never opens the window or signs in, and the client's details travel
in the request body. Made-up people and codes only."""

from datetime import date

import fakes
import intake
import services


class SignedIn(fakes.FakeHealthTrio):
    """A signed-in HealthTrio window that knows one made-up member."""

    def __init__(self, answer=None):
        self.asked = []
        self.answer = answer or {"status": "active", "how": "member ID", "first": "Client", "last": "One",
                                 "dob": "01/31/2015", "member_id": "DM901T2V_BRG", "plan": "Example Plan",
                                 "product": "Example Product", "start": "01/01/2026", "end": ""}

    def status(self) -> dict:
        return {"open": True, "signed_in": True, "signing_in": False, "error": ""}

    def lookup(self, member_id, asof, last_name="", dob=None, dental=False) -> dict:
        self.asked.append((member_id, asof, last_name, dob, dental))
        return dict(self.answer)


def ask_through(web):
    """intake.py's way of asking the app, pointed at the test client."""
    def ask(path, body):
        answer = web.post(path, json=body)
        return answer.status_code, answer.get_json() or {}
    return ask


def test_coverage_is_read_by_ohp_id(web, monkeypatch):
    ht = SignedIn()
    monkeypatch.setattr(services, "healthtrio", ht)
    answer = web.post("/new/coverage", json={"member": "dm901t2v", "date": "2030-12-16"})
    assert answer.status_code == 200
    cov = answer.get_json()["coverage"]
    assert cov["status"] == "active" and cov["plan"] == "Example Plan" and cov["asof"] == "2030-12-16"
    assert ht.asked == [("DM901T2V", date(2030, 12, 16), "", None, False)]


def test_coverage_is_read_by_last_name_and_birth_date(web, monkeypatch):
    ht = SignedIn()
    monkeypatch.setattr(services, "healthtrio", ht)
    answer = web.post("/new/coverage", json={"last": "One", "dob": "01/31/2015", "date": "2030-12-16", "dental": True})
    assert answer.status_code == 200
    assert ht.asked == [("", date(2030, 12, 16), "One", date(2015, 1, 31), True)]


def test_without_a_sign_in_nothing_is_looked_up_or_opened(web):
    # The web fixture's HealthTrio has no window, and fails the test if anything opens one or looks anyone up.
    answer = web.post("/new/coverage", json={"member": "DM901T2V", "date": "2030-12-16"})
    assert answer.status_code == 409
    assert answer.get_json()["code"] == "sign_in"


def test_details_that_cant_be_searched_are_refused(web, monkeypatch):
    ht = SignedIn()
    monkeypatch.setattr(services, "healthtrio", ht)
    for body in ({"last": "One"}, {"member": "90846"}, {"last": "One", "dob": "someday"}, {"member": "DM901T2V", "date": "12/16"}):
        answer = web.post("/new/coverage", json=body)
        assert answer.status_code == 400, body
        assert answer.get_json()["code"] == "details"
    assert ht.asked == []


def test_the_command_prints_the_plan(web, monkeypatch, capsys):
    monkeypatch.setattr(services, "healthtrio", SignedIn())
    code = intake.coverage_info({"member": "DM901T2V", "last": "", "dob": "", "date": "2030-12-16", "dental": False}, ask_through(web))
    out = capsys.readouterr().out
    assert code == 0
    assert "CareOregon coverage on 12/16/2030" in out
    assert "Status: active, found by member ID" in out
    assert "Benefit plan: Example Plan (Example Product)" in out
    assert "OHP/Billing Code: DM901T2V" in out


def test_the_command_says_when_nobody_is_found(web, monkeypatch, capsys):
    monkeypatch.setattr(services, "healthtrio", SignedIn({"status": "not found", "how": "member ID"}))
    code = intake.coverage_info({"member": "DM901T2V", "date": "2030-12-16"}, ask_through(web))
    out = capsys.readouterr().out
    assert code == 0 and "Status: not found" in out and "with the requester" in out


def test_the_command_says_when_healthtrio_isnt_signed_in(web, capsys):
    code = intake.coverage_info({"member": "DM901T2V", "date": "2030-12-16"}, ask_through(web))
    out = capsys.readouterr().out
    assert code == 2 and "not checked" in out and "isn't signed in" in out


def test_the_command_says_when_the_app_isnt_running(capsys):
    code = intake.coverage_info({"member": "DM901T2V"}, lambda path, body: (0, {}))
    out = capsys.readouterr().out
    assert code == 2 and "isn't running" in out
