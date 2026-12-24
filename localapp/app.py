"""IRCO lookup: a scheduler's helper that runs on this computer only. This module builds the app.

The README describes every page. Where the code is:

    pages/<name>.py     one page each: its routes, and shaping what its template shows
    appointments/       what the app knows and does about appointments, apart from any page
    core/, settings.py  helpers and settings every part shares
    services.py         the clients (Boostlingo, the address search, HealthTrio), set here by create_app

What it writes to Boostlingo. It creates appointments (New appointment, /save, MCHD batch), invites
interpreters to them (a broadcast: right after a save, later from the queue, or from a page's Broadcast
button) and edits an existing appointment's details (the subject, from the Saved page). Each is started by
a button, or by a queued broadcast's time coming while the app runs. All of it goes through
appointments/writes.py and is sent by Boostlingo._write, nowhere else; with IRCO_TOOLS_DRY_RUN set that
sends nothing, and the header says "Dry run".

What it keeps on this computer, in %USERPROFILE%\\.irco-tools (IRCO_TOOLS_HOME moves it): a log of what was
looked up and done (lookups.log), the appointments created from here (saved.jsonl), broadcasts waiting for
their time (broadcasts.json), the MCHD batch's groups (groups.json), OHP check jobs (ohp-check) and the
HealthTrio window's browser profile (healthtrio-chrome). Some of these hold names and appointment details.
Lookups themselves are not kept: each asks Boostlingo, shows the answer and forgets it.

Only requests from this computer, addressed to 127.0.0.1 or localhost, are answered. Start it with run.py
(or "Start IRCO tools.bat"). Importing this module starts nothing: run.py calls create_app() and start_jobs().
"""

import importlib
import importlib.util

from flask import Flask, abort, request

import healthtrio
import services
import settings
from boostlingo import Boostlingo
from core import jinja
from core.web import same_origin_only
from places import Places

LOOPBACK = {"127.0.0.1", "::1"}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data:; form-action 'self'; "
       "frame-ancestors 'none'; base-uri 'none'")
JSON_READS = {"/ohp/status"}   # GET addresses that answer with data for a page's script, besides those ending in .json

# The pages, in pages/<name>.py. One that is not there (a copy of the app without it) is left out, with its link.
PAGES = ["lookup", "day", "new", "save", "saved", "broadcasts", "table", "mchd", "walkin", "walkin_claude", "ohp", "email", "intake_todo", "missing_units", "watches"]


def _page(label: str, endpoint: str, *also: str) -> tuple:
    """A link in the header: what it says, the page it opens, and the pages that mark it as the current one."""
    return label, endpoint, (endpoint, *also), ()


def _menu(label: str, *pages: tuple) -> tuple:
    """A menu in the header holding links; it is marked when one of its pages is the current one."""
    return label, None, tuple(e for p in pages for e in p[2]), pages


# The header's navigation, in order. Each entry is (label, endpoint, the endpoints that mark it, a menu's links).
# An endpoint is "<page's blueprint>.<route>". An entry whose page this copy doesn't have is not shown.
NAV = [
    _page("Look up", "lookup.index", "lookup.lookup", "lookup.find", "lookup.address"),
    _page("Day view", "day.view"),
    _page("New appointment", "new.page", "save.page"),
    _page("Intake", "intake.page"),
    _page("Watches", "watches.page"),
    _menu("Batch", _page("Table from image", "table.page"), _page("MCHD batch", "mchd.page"), _page("Walk-in forms", "walkin.page"), _page("OHP check", "ohp.page")),
    _menu("History", _page("Saved", "saved.page"), _page("Broadcasts", "broadcasts.page"), _page("Missing units", "units.page")),
]


def only_this_computer():
    """Before every request: answer this computer only. A request that changes something (anything but a GET),
    or that reads data for a page's script, is taken only from this app's own pages."""
    host = request.host.rsplit(":", 1)[0].strip("[]")
    if request.remote_addr not in LOOPBACK or host not in {"127.0.0.1", "localhost", "::1"}:
        abort(403)
    if request.method not in ("GET", "HEAD") or request.path.endswith(".json") or request.path in JSON_READS:
        same_origin_only()


def headers(resp):
    """After every request: the browser may not frame, sniff or cache what it got, and runs only this app's own scripts."""
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = CSP
    if request.endpoint != "static":
        resp.headers["Cache-Control"] = "no-store"  # don't keep appointment pages in the browser cache
    return resp


def forbidden(_):
    return "IRCO lookup only answers on this computer.", 403


def _navigation(app: Flask) -> list:
    """NAV without the links to pages this copy doesn't have (and without a menu left empty)."""
    out = []
    for label, endpoint, lit, pages in NAV:
        if pages:
            pages = tuple(p for p in pages if p[1] in app.view_functions)
            if pages:
                out.append((label, None, tuple(e for p in pages for e in p[2]), pages))
        elif endpoint in app.view_functions:
            out.append((label, endpoint, lit, ()))
    return out


def create_app(client=None, places=None, healthtrio_client=None) -> Flask:
    """Build the app. Without arguments it gets the real clients, made from the settings; a test passes fakes.
    Making a client connects to nothing: Boostlingo is signed in to at the first request that needs it."""
    services.client = client or Boostlingo(settings.BASE_URL, settings.BOOSTLINGO_EMAIL, settings.BOOSTLINGO_PASSWORD, dry_log=settings.DRY_RUN_FILE)
    services.places = places or Places(settings.GOOGLE_MAPS_API_KEY, bias=settings.places_bias(), bias_city=settings.PLACES_CITY)
    services.healthtrio = healthtrio_client or healthtrio.HealthTrio()

    app = Flask(__name__)   # templates/ and static/ beside this file
    services.app = app
    jinja.register(app)
    app.before_request(only_this_computer)
    app.after_request(headers)
    app.register_error_handler(403, forbidden)
    for name in PAGES:
        if importlib.util.find_spec(f"pages.{name}") is None:
            continue   # this copy doesn't have the page
        app.register_blueprint(importlib.import_module(f"pages.{name}").bp)
    nav = _navigation(app)

    @app.context_processor
    def page_globals():
        """What every template can read: the header's links, and whether this copy is a dry run (the header says so)."""
        return {"nav": nav, "dry_run": services.client.dry_run}

    return app


def start_jobs() -> None:
    """Start the timers: queued broadcasts and groups, the HealthTrio keep-alive, and a page's own (the Intake
    mail check). run.py calls this once after create_app(); a development copy and the tests don't
    (IRCO_TOOLS_NO_SCHEDULER), because two copies with timers would both act."""
    if settings.NO_SCHEDULER:
        return
    from appointments import jobs
    jobs.start()
    for name in PAGES:
        if importlib.util.find_spec(f"pages.{name}") is None:
            continue
        start = getattr(importlib.import_module(f"pages.{name}"), "start_jobs", None)
        if start:
            start()
