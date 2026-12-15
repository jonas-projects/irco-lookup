"""HealthTrio's window: which tab a lookup runs in, and what a CareOregon paste says when HealthTrio isn't ready.
Nothing here opens a window or reaches HealthTrio: the window's tabs are stand-ins."""

from types import SimpleNamespace

import careoregon
import healthtrio
import services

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
    ht._browser = Window(tabs)
    return ht


def test_a_lookup_uses_the_signed_in_tab_when_a_login_tab_comes_first(monkeypatch):
    """A second "Sign in to HealthTrio" leaves a tab on the Login page; the header said signed in (another tab
    was) while the lookup used the Login tab and reported HealthTrio as not signed in."""
    login, signed = Tab(HOME, "Health Portals - Health Portals Login"), Tab(HOME, "Health Portals - Home")
    assert window_with(monkeypatch, [login, signed])._tab() is signed


def test_with_no_signed_in_tab_the_lookup_still_tries_the_first(monkeypatch):
    login = Tab(HOME, "Health Portals - Health Portals Login")
    assert window_with(monkeypatch, [login])._tab() is login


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
