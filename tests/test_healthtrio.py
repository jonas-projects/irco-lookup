"""HealthTrio's window: which tab a lookup runs in, and what a CareOregon paste says when HealthTrio isn't ready.
Nothing here opens a window or reaches HealthTrio: the window's tabs are stand-ins."""

from types import SimpleNamespace

import pytest

import careoregon
import healthtrio
import services
import settings

HOME = "https://www.healthtrioconnect.com/app/index.page"


class Tab:
    def __init__(self, url: str, title: str):
        self.url, self._title = url, title

    def title(self) -> str:
        return self._title


class Window:
    def __init__(self, tabs: list[Tab]):
        self.contexts = [SimpleNamespace(pages=tabs)]

    def is_connected(self) -> bool:
        return True


def window_with(monkeypatch, tabs: list[Tab]) -> healthtrio.HealthTrio:
    ht = healthtrio.HealthTrio()
    monkeypatch.setattr(ht, "_port", lambda: 9)
    ht._browser, ht._browser_port = Window(tabs), 9
    return ht


def reconnects_to(ht: healthtrio.HealthTrio, tabs: list[Tab]) -> list[str]:
    """Connecting again finds these tabs. Returns the addresses connected to, as they come."""
    asked: list[str] = []

    def connect_over_cdp(address: str) -> Window:
        asked.append(address)
        return Window(tabs)
    ht._pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=connect_over_cdp))
    return asked


def test_a_lookup_uses_the_signed_in_tab_when_a_login_tab_comes_first(monkeypatch):
    """A second "Sign in to HealthTrio" leaves a tab on the Login page; the header said signed in (another tab
    was) while the lookup used the Login tab and reported HealthTrio as not signed in."""
    login, signed = Tab(HOME, "Health Portals - Health Portals Login"), Tab(HOME, "Health Portals - Home")
    assert window_with(monkeypatch, [login, signed])._tab() is signed


def test_with_no_signed_in_tab_the_lookup_still_tries_the_first(monkeypatch):
    login = Tab(HOME, "Health Portals - Health Portals Login")
    assert window_with(monkeypatch, [login])._tab() is login


def test_a_reopened_window_is_connected_to_again(monkeypatch):
    """The window was closed and opened again (another port) while the old connection still said connected, with its
    old tab: the header stayed on "sign in" however often you signed in."""
    old, new = Tab(HOME, "Health Portals - Home"), Tab(HOME, "Health Portals - Home")
    ht = window_with(monkeypatch, [old])
    monkeypatch.setattr(ht, "_port", lambda: 10)
    ht._token = "of-the-old-session"
    asked = reconnects_to(ht, [new])
    assert ht._tab() is new
    assert ht._token == ""
    assert ht._tab() is new
    assert asked == ["http://127.0.0.1:10"]   # once: the second lookup uses the same connection


def test_a_list_of_tabs_without_healthtrio_is_read_again(monkeypatch):
    """The same window, but the tabs last seen hold no HealthTrio page: it may have been opened since."""
    signed = Tab(HOME, "Health Portals - Home")
    ht = window_with(monkeypatch, [Tab("about:blank", "")])
    reconnects_to(ht, [signed])
    assert ht._tab() is signed


def test_a_window_without_a_healthtrio_tab_still_says_so(monkeypatch):
    ht = window_with(monkeypatch, [])
    reconnects_to(ht, [Tab("about:blank", "")])
    with pytest.raises(healthtrio.NotSignedIn, match="no HealthTrio tab open"):
        ht._tab()


def test_a_failed_check_is_logged_once_with_its_reason(home, monkeypatch):
    """The header checks every few seconds while signing in; the log gets the reason once, and never a browser
    error's own text, which can hold an address with the session in it."""
    ht = healthtrio.HealthTrio()
    monkeypatch.setattr(ht, "status", lambda: {"open": True, "signed_in": True, "session_ended": False})
    answers = [healthtrio.NotSignedIn("Sign in again."), healthtrio.NotSignedIn("Sign in again."),
               RuntimeError("https://www.healthtrioconnect.com/?xsesschk=secret"), None, RuntimeError("again")]

    def run(fn, *args):
        answer = answers.pop(0)
        if answer:
            raise answer
    monkeypatch.setattr(ht, "_run", run)
    assert [ht.ping() for _ in range(5)] == [False, False, False, True, False]
    logged = [line.split("\t")[1:] for line in settings.LOG_FILE.read_text(encoding="utf-8").splitlines()]
    assert logged == [["healthtrio", "check failed: Sign in again."], ["healthtrio", "check failed: RuntimeError"],
                      ["healthtrio", "check failed: RuntimeError"]]


def test_which_tabs_count_as_signed_in():
    assert healthtrio.tab_signed_in("Health Portals - Home", HOME)
    assert not healthtrio.tab_signed_in("Health Portals - Health Portals Login", HOME)
    assert not healthtrio.tab_signed_in("Just a moment...", HOME)
    assert not healthtrio.tab_signed_in("", HOME)
    assert not healthtrio.tab_signed_in("Example", "https://example.org/")


class NotReady:
    def lookup(self, *args, **kwargs):
        raise healthtrio.NotSignedIn("The HealthTrio window has no HealthTrio tab open; sign in there again.")


def test_a_careoregon_paste_says_why_healthtrio_could_not_check(home, monkeypatch):
    monkeypatch.setattr(services, "healthtrio", NotReady())
    req = {"account": "CareOregon Networks", "dates": ["2030-01-08"],
           "consumer": {"first": "Client", "last": "One", "dob": "2020-01-01"}}
    flags: list[str] = []
    result = careoregon.careoregon_coverage("", req, flags)
    assert result["status"] == "not checked"
    assert "no HealthTrio tab open" in flags[0]
    assert req["account"] == "CareOregon Networks"


# --- A search by last name and birth date finds everyone who shares them -------------------------------------

def row(name: str, plan: str, dates: str = "01 Jan 2026 -") -> dict:
    """A search row as healthtrio.results() gives it, for a made-up member."""
    return {"href": f"/elg/plan.cfm?who={name.replace(', ', '-')}&plan={plan}", "name": name, "cells": [name, dates, "02 Jan 2020", "ZZ123A4B", plan]}


TWINS = [row("EXAMPLE, PAM", "Dental"), row("EXAMPLE, PAM", "COA"), row("EXAMPLE, SAM", "Dental"), row("EXAMPLE, SAM", "COA")]


def test_the_first_name_says_whose_rows_are_meant():
    names = lambda rows: sorted({r["name"] for r in rows})
    assert names(healthtrio.person_rows(TWINS, "Sam")) == ["EXAMPLE, SAM"]
    assert names(healthtrio.person_rows(TWINS, "sam")) == ["EXAMPLE, SAM"]
    assert healthtrio.person_rows(TWINS, "") == TWINS                           # no first name given: as before
    assert healthtrio.person_rows(TWINS, "Tam") == TWINS                        # nobody of that name: left for the booking to hold
    middle = [row("EXAMPLE, ANA MARIA", "COA"), row("EXAMPLE, ANA ELENA", "COA")]
    assert names(healthtrio.person_rows(middle, "Ana Maria")) == ["EXAMPLE, ANA MARIA"]
    assert names(healthtrio.person_rows(middle, "Ana M")) == ["EXAMPLE, ANA MARIA"]     # fits one of them, loosely
    assert healthtrio.person_rows(middle, "Ana") == middle                               # fits both: not chosen here
    assert healthtrio.other_people(TWINS, TWINS[2]) == [{"first": "Pam", "last": "Example"}]


def looked_up(monkeypatch, rows: list[dict], *asked) -> tuple[dict, list[str]]:
    """A lookup against a stand-in for HealthTrio's search and plan pages: the answer, and the plan pages opened."""
    ht = healthtrio.HealthTrio()
    opened: list[str] = []

    def plan_page(tab, href, params=None):
        opened.append(href)
        return SimpleNamespace(text="", pairs=lambda table: {"memberInformationTable": {"Member ID": "ZZ123A4B_DN", "Birth Date": "02 Jan 2020"},
                                                             "benefitPlanInformationTable": {"Benefit Plan": "Example Dental"}}[table])
    monkeypatch.setattr(ht, "_tab", lambda: object())
    monkeypatch.setattr(ht, "_search", lambda tab, by_id, entry, asof, dob: [] if by_id else rows)
    monkeypatch.setattr(ht, "_get", plan_page)
    return ht._lookup(*asked), opened


def test_a_sibling_born_the_same_day_is_not_taken_for_the_patient(monkeypatch):
    """The search lists both; the dental plan of whoever came first used to be opened, whatever the first name."""
    from datetime import date
    asked = ("", date(2026, 12, 9), "Example", date(2020, 1, 2), True)
    cov, opened = looked_up(monkeypatch, TWINS, *asked, "Sam")
    assert opened == ["/elg/plan.cfm?who=EXAMPLE-SAM&plan=Dental"]
    assert (cov["status"], cov["first"], cov["last"], cov["others"]) == ("active", "Sam", "Example", [{"first": "Pam", "last": "Example"}])
    assert cov["how"] == "last name and birth date"

    # without a first name, and for a first name nobody found has, the first row is opened as before, and the
    # answer says who else was found: the booking's own check holds it (mchd.name_doubt)
    cov, opened = looked_up(monkeypatch, TWINS, *asked)
    assert opened == ["/elg/plan.cfm?who=EXAMPLE-PAM&plan=Dental"] and cov["others"] == [{"first": "Sam", "last": "Example"}]
    cov, _ = looked_up(monkeypatch, TWINS, *asked, "Tam")
    assert cov["first"] == "Pam"

    # the patient has no dental plan, the sibling has: not found, where the sibling's plan used to be taken
    cov, opened = looked_up(monkeypatch, [r for r in TWINS if r != TWINS[2]], *asked, "Sam")
    assert cov["status"] == "not found" and opened == []
    # one person found: nothing else is listed
    cov, _ = looked_up(monkeypatch, TWINS[2:], *asked, "Sam")
    assert "others" not in cov
