"""Travel time from the IRCO main office, the IRCO way, with the Google Routes API.

IRCO's method (see .claude/skills/interpreter-request-intake, field 17): drive from
10301 NE Glisan Street at 5:00 am on the assignment date, take the biggest time Google
gives for the top route, double it for the round trip, then 1 hr minimum and round up
to the next quarter hour.

The Routes API gives one time per route, not the "typically X - Y min" range the Maps
app shows. With trafficModel PESSIMISTIC that time is the high end of the range, which
is the number the method wants. Seconds are rounded up to whole minutes.

Needs GOOGLE_MAPS_API_KEY in .env with "Routes API" enabled on the key's project.
Only the origin and destination addresses and the departure time are sent to Google.
"""

import math
from datetime import date, datetime, time, timedelta
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import requests

ORIGIN = "10301 NE Glisan Street, Portland, OR 97220"
ROUTES = "https://routes.googleapis.com/directions/v2:computeRoutes"
TZ = ZoneInfo("America/Los_Angeles")
DEPART = time(5, 0)
TIMEOUT = 20
METERS_PER_MILE = 1609.344


class TravelError(Exception):
    pass


def directions_link(address: str) -> str:
    return ("https://www.google.com/maps/dir/?api=1&origin=" + quote_plus(ORIGIN)
            + "&destination=" + quote_plus(address) + "&travelmode=driving")


def travel_hours(one_way_min: int) -> float:
    """Round trip, 1 hr minimum, rounded up to the next quarter hour."""
    return max(60, math.ceil(one_way_min * 2 / 15) * 15) / 60


def hours_text(hours: float, unit: bool = False) -> str:
    """1 -> "1", 1.25 -> "1.25"; with unit, "1 hr" or "1.25 hrs"."""
    text = f"{hours:g}"
    return text + (" hr" if hours == 1 else " hrs") if unit else text


def departure(on: date, now: datetime | None = None) -> tuple[datetime, bool]:
    """5:00 am Pacific on the date. Google only takes future times, so a date whose 5:00 am
    has passed moves to the same weekday next week (and says so with the second value)."""
    now = now or datetime.now(TZ)
    when = datetime.combine(on, DEPART, TZ)
    moved = False
    while when <= now:
        when += timedelta(days=7)
        moved = True
    return when, moved


def drive(address: str, on: date, key: str) -> dict:
    """Routes from IRCO Main to the address, departing 5:00 am on the date, top route first."""
    key = (key or "").strip()
    if not key:
        raise TravelError("GOOGLE_MAPS_API_KEY isn't set in .env.")
    when, moved = departure(on)
    body = {
        "origin": {"address": ORIGIN},
        "destination": {"address": address},
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE_OPTIMAL",
        "trafficModel": "PESSIMISTIC",
        "departureTime": when.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "computeAlternativeRoutes": True,
        "units": "IMPERIAL",
    }
    headers = {"X-Goog-Api-Key": key, "X-Goog-FieldMask": "routes.duration,routes.distanceMeters,routes.description"}
    try:
        resp = requests.post(ROUTES, json=body, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise TravelError(f"Couldn't reach the Google Routes API ({type(exc).__name__}).")
    if resp.status_code != 200:
        detail = ""
        try:
            detail = resp.json().get("error", {}).get("message", "")
        except ValueError:
            pass
        detail = detail.replace(key, "<key>")
        hint = " Turn on \"Routes API\" for the key's project in Google Cloud Console." if resp.status_code == 403 else ""
        raise TravelError(f"Google Routes API answered HTTP {resp.status_code}. {detail}{hint}".strip())
    routes = []
    for r in resp.json().get("routes") or []:
        seconds = int(str(r.get("duration") or "0s").rstrip("s") or 0)
        minutes = max(1, math.ceil(seconds / 60))
        routes.append({"via": r.get("description") or "", "minutes": minutes,
                       "miles": round((r.get("distanceMeters") or 0) / METERS_PER_MILE, 1),
                       "hours": travel_hours(minutes)})
    if not routes:
        raise TravelError("Google found no driving route to that address. Check the address.")
    return {"address": address, "depart": when, "moved": moved, "on": on, "routes": routes,
            "link": directions_link(address)}


def report(result: dict) -> str:
    """The Travel lines for the intake summary."""
    top, others = result["routes"][0], result["routes"][1:]
    when = result["depart"]
    day = f"{when:%a}, {when:%b} {when.day}, {when.year}"
    lines = [f"Directions from IRCO Main: {result['link']}"]
    if result["moved"]:
        asked = result["on"]
        lines.append(f"5:00 am on {asked:%a}, {asked:%b} {asked.day}, {asked.year} has passed, so this uses the same weekday next week.")
    lines.append(f"Google Routes API, Depart at 5:00 am on {day}, pessimistic traffic: via {top['via']} (top route), "
                 f"{top['minutes']} min, {top['miles']:g} miles.")
    lines.append(f"{top['minutes']} min x 2 = {top['minutes'] * 2} min. Travel total: {hours_text(top['hours'], True)} "
                 "(1 hr minimum, rounded up to the next quarter hour)")
    for r in others:
        bigger = " (bigger than the top route)" if r["minutes"] > top["minutes"] else ""
        lines.append(f"Other route: via {r['via']}, {r['minutes']} min, {r['miles']:g} miles, "
                     f"would give {hours_text(r['hours'], True)}{bigger}.")
    lines.append(f"Subject prefix if travel applies: +${hours_text(top['hours'])}hr Travel Pay")
    return "\n".join(lines)
