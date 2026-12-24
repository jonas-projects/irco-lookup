"""Where IRCO lookup keeps its files, and every setting it reads from the environment.

Settings come from the project's .env file and from the environment; a value already in the environment wins
over .env. Other modules import the names below and do not read os.environ themselves. (The Intake page's own
settings are still read where it uses them.)

The switches for a development copy:

    IRCO_TOOLS_HOME           the data folder (default %USERPROFILE%\\.irco-tools)
    IRCO_TOOLS_PORT           the port (default 8765)
    IRCO_TOOLS_NO_SCHEDULER   any value: no timers (queued broadcasts, groups, HealthTrio keep-alive, mail check)
    IRCO_TOOLS_DRY_RUN        any value but 0/no/false/off: nothing is sent to Boostlingo (read in boostlingo.py,
                              so that no client can be made without it)
    IRCO_TOOLS_NO_BROWSER     any value: run.py does not open the browser
"""

import os
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE.parent / ".env")

# --- files ---------------------------------------------------------------------------------------
HOME = Path(os.environ.get("IRCO_TOOLS_HOME") or Path.home() / ".irco-tools")
LOG_FILE = HOME / "lookups.log"           # one line per lookup or action
SAVED_FILE = HOME / "saved.jsonl"         # one line per appointment created in Boostlingo from here
BROADCAST_FILE = HOME / "broadcasts.json"  # broadcasts waiting for their time, and what became of them
GROUP_FILE = HOME / "groups.json"         # MCHD batch groups being followed
WATCH_FILE = HOME / "watches.json"        # appointments watched for an event (an interpreter confirms, ...), and what happened
WALKIN_DIR = HOME / "walk-ins"            # walk-in sheets being entered: each one's file and boxes, until its appointment is finished
DRY_RUN_FILE = HOME / "dry-run.jsonl"     # in a dry run: what would have been sent to Boostlingo
OHP_FOLDER = HOME / "ohp-check"           # OHP check jobs and their workbooks
HEALTHTRIO_PROFILE = HOME / "healthtrio-chrome"   # the HealthTrio window's browser profile
FILL_MODEL_FILE = Path(__file__).with_name("fill-model.json")   # the unfilled-risk model the Day view scores with: in the repository, written by scripts/fill_model.py fit
FILL_DATA = HOME / "fill-data"              # what scripts/fill_model.py pulled to fit it: past bookings, no names

# --- this copy -------------------------------------------------------------------------------------
PORT = int(os.environ.get("IRCO_TOOLS_PORT", "8765"))
NO_SCHEDULER = bool(os.environ.get("IRCO_TOOLS_NO_SCHEDULER"))
# How often the timer reads Boostlingo for the watched appointments (the Watches page), in minutes; 0 turns it off.
WATCH_CHECK_MINUTES = float(os.environ.get("IRCO_TOOLS_WATCH_MINUTES") or 5)

# --- Boostlingo ------------------------------------------------------------------------------------
BASE_URL = os.environ.get("BOOSTLINGO_BASE_URL") or "https://irco.interpretmanager.com"
BOOSTLINGO_EMAIL = os.environ.get("BOOSTLINGO_EMAIL", "")
BOOSTLINGO_PASSWORD = os.environ.get("BOOSTLINGO_PASSWORD", "")
APP_ROLE = os.environ.get("BOOSTLINGO_APP_ROLE") or "interpreter"   # the segment after /ng/#/app/ in Boostlingo's links
SCHEDULER_INITIALS = os.environ.get("BOOSTLINGO_SCHEDULER_INITIALS", "JB")   # prefills "Scheduler's Initial"
BROADCAST_HOUR = int(os.environ.get("BOOSTLINGO_BROADCAST_HOUR") or 8)      # "later" broadcasts default to this hour next morning
# From this hour in the evening until BROADCAST_HOUR in the morning (Pacific), a new appointment's broadcast is set for
# later by default instead of right after saving, so nobody is invited at night.
BROADCAST_EVENING_HOUR = int(os.environ.get("BOOSTLINGO_BROADCAST_EVENING_HOUR") or 18)
# A broadcast with a requested interpreter goes to them first, and to everyone else some hours later: the further
# ahead the appointment is, the longer they have it to themselves. "days:hours" steps, by calendar days from the first
# broadcast to the appointment's day in its own zone: "0:1" is 1 hour for a same-day appointment, "1:3" 3 hours for
# the next day, "7:24" a full day for a week or more ahead. A step holds until the next one's days ...
def _steps(raw: str) -> list[tuple[int, float]]:
    steps = []
    for part in raw.split(","):
        days, _, hours = part.partition(":")
        try:
            steps.append((int(days), float(hours)))
        except ValueError:
            continue
    return sorted(steps) or [(0, 2.0)]


REQUESTED_FIRST_STEPS = _steps(os.environ.get("BOOSTLINGO_REQUESTED_FIRST_STEPS") or "0:1, 1:3, 2:6, 4:12, 7:24")
# ... except for these languages, where it goes to the requested interpreter only (names as Boostlingo lists them,
# comma-separated, e.g. "Spanish, Russian"; the part before " - " is enough). Empty: every language is "first".
REQUESTED_ONLY_LANGUAGES = [n.strip().lower() for n in (os.environ.get("BOOSTLINGO_REQUESTED_ONLY_LANGUAGES") or "").split(",") if n.strip()]

# --- address search --------------------------------------------------------------------------------
GOOGLE_MAPS_API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "")
PLACES_CITY = os.environ.get("BOOSTLINGO_PLACES_CITY") or "Portland, OR"


def places_bias() -> tuple[float, float]:
    """Where address suggestions are centred (lat, lng): BOOSTLINGO_PLACES_BIAS, default Portland, OR."""
    try:
        lat, lng = (float(x) for x in (os.environ.get("BOOSTLINGO_PLACES_BIAS") or "45.5231,-122.6765").split(","))
        return lat, lng
    except ValueError:
        return 45.5231, -122.6765


# --- timers ----------------------------------------------------------------------------------------
GROUP_LEAD_MINUTES = int(os.environ.get("IRCO_GROUP_LEAD_MINUTES") or 10)     # for someone to take a group's first appointment
GROUP_OFFER_MINUTES = int(os.environ.get("IRCO_GROUP_OFFER_MINUTES") or 10)   # for them to take the rest
HEALTHTRIO_KEEPALIVE_MINUTES = int(os.environ.get("HEALTHTRIO_KEEPALIVE_MINUTES") or 10)   # 0 turns it off


def appointment_url(number) -> str:
    """The appointment's page in Boostlingo, or "" without a number."""
    return f"{BASE_URL}/ng/#/app/{APP_ROLE}/viewer/appointment/{number}" if number else ""
