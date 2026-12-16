"""Test setup. No test reaches the network or the real data folder (%USERPROFILE%\\.irco-tools):

- the environment is set before anything of the app is imported: a temporary data folder, no timers, a dry run,
  and blank logins (intake.py loads .env when it is imported, and a value already set wins over .env)
- any connection that isn't to this computer fails the test
- the app is built once, by app.create_app() with the fake Boostlingo, address search and HealthTrio
- `web` hands out its test client with fresh fakes in services.py and the app's files in the test's own folder
"""

from __future__ import annotations

import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
SESSION_HOME = Path(tempfile.mkdtemp(prefix="irco-tests-"))

os.environ.update({
    "IRCO_TOOLS_HOME": str(SESSION_HOME), "IRCO_TOOLS_NO_SCHEDULER": "1", "IRCO_TOOLS_NO_BROWSER": "1", "IRCO_TOOLS_DRY_RUN": "1",
    "BOOSTLINGO_EMAIL": "", "BOOSTLINGO_PASSWORD": "", "BOOSTLINGO_BASE_URL": "https://boostlingo.invalid",
    "BOOSTLINGO_APP_ROLE": "interpreter", "BOOSTLINGO_SCHEDULER_INITIALS": "XX", "BOOSTLINGO_BROADCAST_HOUR": "8",
    "BOOSTLINGO_PLACES_BIAS": "", "BOOSTLINGO_PLACES_CITY": "", "GOOGLE_MAPS_API_KEY": "", "ANTHROPIC_API_KEY": "",
    "INTAKE_SHEET_ID": "", "INTAKE_CHECK_MINUTES": "5", "HEALTHTRIO_KEEPALIVE_MINUTES": "0",
})
sys.path.insert(0, str(ROOT / "localapp"))
sys.path.insert(0, str(TESTS))

import fakes  # noqa: E402

LOCAL = {"127.0.0.1", "::1", "localhost"}


@pytest.fixture(autouse=True, scope="session")
def no_network():
    """Fail any test that connects to another computer."""
    connect, connect_ex = socket.socket.connect, socket.socket.connect_ex

    def guarded(real):
        def call(self, address, *args, **kwargs):
            host = address[0] if isinstance(address, tuple) else address
            if host not in LOCAL:
                raise AssertionError(f"a test tried to reach the network: {address!r}")
            return real(self, address, *args, **kwargs)
        return call
    socket.socket.connect, socket.socket.connect_ex = guarded(connect), guarded(connect_ex)
    yield
    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    shutil.rmtree(SESSION_HOME, ignore_errors=True)


@pytest.fixture(scope="session")
def app_module():
    """The app, built once with fakes: .app is the Flask app, .NAV the header's navigation as app.py lists it."""
    import types

    import app
    import settings
    assert settings.HOME == SESSION_HOME, "the app must not use the real data folder in tests"
    flask_app = app.create_app(fakes.FakeBoostlingo(), fakes.FakePlaces(), fakes.FakeHealthTrio())
    return types.SimpleNamespace(app=flask_app, NAV=app.NAV, create_app=app.create_app)


@pytest.fixture
def boostlingo():
    return fakes.FakeBoostlingo()


@pytest.fixture
def places():
    return fakes.FakePlaces()


@pytest.fixture
def home(app_module, tmp_path, monkeypatch):
    """The app's data folder for this test: every file the app's modules keep under it is pointed here."""
    ours = [m for m in list(sys.modules.values()) if str(getattr(m, "__file__", None) or "").startswith(str(ROOT / "localapp"))]
    for module in ours:
        for attr, value in list(vars(module).items()):
            if isinstance(value, Path) and (value == SESSION_HOME or SESSION_HOME in value.parents):
                monkeypatch.setattr(module, attr, tmp_path / value.relative_to(SESSION_HOME))
    import settings   # the risk model is kept in the repository: a test gets none unless it writes one here
    monkeypatch.setattr(settings, "FILL_MODEL_FILE", tmp_path / "fill-model.json")
    return tmp_path


@pytest.fixture
def web(app_module, boostlingo, places, home, monkeypatch):
    """The app's test client, talking to the fakes."""
    import services
    monkeypatch.setattr(services, "client", boostlingo)
    monkeypatch.setattr(services, "places", places)
    monkeypatch.setattr(services, "healthtrio", fakes.FakeHealthTrio())
    return app_module.app.test_client()
