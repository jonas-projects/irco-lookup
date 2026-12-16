"""Unfilled risk: how likely an open, broadcast booking is to end with no interpreter.

A logistic regression fitted on past bookings by scripts/fill_model.py and kept in the repository as
localapp/fill-model.json (settings.FILL_MODEL_FILE), so every copy of the app, the coworkers' included, scores alike.
It holds weights and how often each language and account went unfilled; no names, numbers or people's account ids. Each
past booking was looked at as it stood at several moments before its start (two weeks, a week, ... two hours), using
only what its history said by then, and the model learnt which of those went unfilled. Here the same features are
read from a booking's history as it stands now, and the model gives the chance. No model file: no scores.

Reads only (the booking's history; its full record too when the model uses it). Nothing is stored.
"""

from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from core.ids import (ACCEPTED_ON_BEHALF, APPOINTMENT_CHANGED, CREATED, CREATED_AS_CLONE, DECLINED, DROPPED_EVENTS,
                      FILLED_EVENTS, INVITED, NEEDS_ATTENTION, ONSITE_TYPES, OPPORTUNITY_LOST, PHONE_TYPES, THIRD_PARTY,
                      TRIED_TO_CANCEL, VIDEO_TYPES, FEMALE_ONLY, FEMALE_PREFERRED, MALE_ONLY, MALE_PREFERRED)
from core.timefmt import parse_utc, zone
import services
import settings

WAVE_GAP_S = 120          # invites further apart than this are a new broadcast wave
PORTLAND = (45.52, -122.68)
HIGH, MEDIUM = 0.7, 0.4   # a chance at or above HIGH is shown as high, at or above MEDIUM as medium

# The features, in the order the model's weights follow. Changing them means fitting the model again.
LOG_FEATURES = ["hours_left", "hours_open", "lead_created_h", "n_invited", "n_declined", "n_waves", "n_changes", "n_drops",
                "n_opp_lost", "duration_h", "n_tags"]
PLAIN_FEATURES = ["decline_share", "clone", "recurring", "child", "has_details"]
HISTORY_FEATURES = ["lang", "company", "service", "city"]          # each as the log-odds its past bookings went unfilled
CATEGORIES = {"type": None, "gender": None, "priority": 4}   # one-hot; a number keeps only the most common

REASONS = {   # what a feature that raises the chance is called on the page
    "lang history": "language often goes unfilled", "log hours_left x lang history": "language often goes unfilled",
    "log hours_open": "open a long time", "log n_invited": "few interpreters invited",
    "log hours_left x log invited": "few interpreters invited", "log hours_open x log invited": "open a long time",
    "log n_declined": "declined by those invited", "decline_share": "declined by those invited",
    "log hours_left": "starts soon", "log n_waves": "broadcast in several waves", "log duration_h": "long booking",
    "company history": "this account's bookings often go unfilled", "city history": "this city's bookings often go unfilled",
    "service history": "this service often goes unfilled", "starts 4 pm or later": "starts late in the day",
    "starts before 8 am": "starts early", "weekend": "on a weekend", "interpreter tried to cancel": "an interpreter tried to cancel",
    "log km from Portland": "far from Portland", "log n_drops": "an interpreter dropped out", "log lead_created_h": "booked at short notice",
    "gender=only": "one gender only", "gender=preferred": "gender preferred",
}


# --- What a booking's history says at a moment ---------------------------------------------------

def events(history: list[dict]) -> list[tuple[int, datetime, object]]:
    """(event id, when, user account id) for each history entry, oldest first."""
    out = [(h.get("eventId"), parse_utc(h.get("dateOccured")), h.get("userAccountId")) for h in history or [] if isinstance(h, dict)]
    return sorted([e for e in out if e[1]], key=lambda e: e[1])


def covered_at(evs, at: datetime) -> bool:
    """Whether an interpreter is on the booking at that moment: the last take-or-drop event by then is a take."""
    last = None
    for eid, when, _ in evs:
        if when > at:
            break
        if eid in FILLED_EVENTS:
            last = True
        elif eid in DROPPED_EVENTS:
            last = False
    return bool(last)


def details_of(record: dict) -> dict:
    """The parts of the full appointment record the model can use (no names, contacts, notes or street)."""
    record = record or {}
    loc = record.get("location") if isinstance(record.get("location"), dict) else {}
    lat, lng = loc.get("latitude"), loc.get("longitude")
    return {
        "gender": record.get("genderPreferenceId"), "recurring": bool(record.get("isRecurring")),
        "child": record.get("parentAppointmentId") is not None, "service": record.get("serviceTypeId"),
        "priority": record.get("priorityId"), "city": str(loc.get("city") or "").strip().title(),
        "lat": round(lat, 2) if isinstance(lat, (int, float)) else None,
        "lng": round(lng, 2) if isinstance(lng, (int, float)) else None,
        "tags": [t.get("name") if isinstance(t, dict) else str(t) for t in record.get("tags") or []][:10],
    }


def _km(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def _type(translation_type) -> str:
    if translation_type in ONSITE_TYPES:
        return "onsite"
    if translation_type in VIDEO_TYPES:
        return "video"
    if translation_type in PHONE_TYPES:
        return "phone"
    return "third_party" if translation_type == THIRD_PARTY else "other"


def features(row: dict, history: list[dict], details: dict | None, at: datetime) -> dict | None:
    """The booking as it stood at `at` (a list row, its history, details_of its record or None).
    None when it had not been broadcast yet, had an interpreter, or had started."""
    start, end = parse_utc(row.get("startTime") or row.get("scheduledStartTime")), parse_utc(row.get("endTime"))
    evs = events(history)
    past = [e for e in evs if e[1] <= at]
    invites = [when for eid, when, _ in past if eid == INVITED]
    if not start or at >= start or not invites or covered_at(evs, at):
        return None
    waves, last = 0, None
    for when in invites:
        if last is None or (when - last).total_seconds() > WAVE_GAP_S:
            waves += 1
        last = when
    created = next((e for e in evs if e[0] in (CREATED, CREATED_AS_CLONE)), None)
    created_at = created[1] if created else invites[0]
    local = start.astimezone(zone(row.get("timezone")))
    count = lambda ids: sum(1 for eid, _, _ in past if eid in ids)   # noqa: E731
    n_declined = count({DECLINED})
    d = details or {}
    lat, lng = d.get("lat"), d.get("lng")
    gender = d.get("gender")
    return {
        "hours_left": (start - at).total_seconds() / 3600, "hours_open": (at - invites[0]).total_seconds() / 3600,
        "lead_created_h": max(0.0, (start - created_at).total_seconds() / 3600),
        "n_invited": len(invites), "n_declined": n_declined, "decline_share": n_declined / len(invites), "n_waves": waves,
        "n_changes": count({APPOINTMENT_CHANGED}), "n_drops": count(DROPPED_EVENTS), "n_opp_lost": count({OPPORTUNITY_LOST}),
        "tried_cancel": count({TRIED_TO_CANCEL}) > 0, "on_behalf": count({ACCEPTED_ON_BEHALF}),
        "clone": bool(created and created[0] == CREATED_AS_CLONE),
        "type": _type(row.get("translationTypeId")), "weekend": local.weekday() >= 5, "hour": local.hour + local.minute / 60,
        "duration_h": max(0.0, (end - start).total_seconds() / 3600) if end else 0.0,
        "lang": str(row.get("languageToId")), "company": str(row.get("companyAccountId")),
        "gender": "only" if gender in (MALE_ONLY, FEMALE_ONLY) else "preferred" if gender in (MALE_PREFERRED, FEMALE_PREFERRED) else "none",
        "recurring": bool(d.get("recurring")), "child": bool(d.get("child")), "service": str(d.get("service")),
        "priority": str(d.get("priority")), "city": d.get("city") or "", "n_tags": len(d.get("tags") or []),
        "km_portland": _km((lat, lng), PORTLAND) if lat is not None and lng is not None else None,
        "has_details": bool(details),
    }


def vector(f: dict, enc: dict, history_override: dict | None = None) -> tuple[list[float], list[str]]:
    """The model's inputs for one booking's features, and their names. `enc` comes from the model file;
    history_override replaces the per-category history values (the fitting script uses it to keep a booking's own
    outcome out of its encoding)."""
    v, names = [], []

    def add(name, value):
        names.append(name); v.append(float(value))

    for k in LOG_FEATURES:
        add(f"log {k}", math.log1p(max(0.0, f[k])))
    for k in PLAIN_FEATURES:
        add(k, f[k])
    add("interpreter tried to cancel", f["tried_cancel"])
    km = f["km_portland"]
    add("log km from Portland", math.log1p(km if km is not None else enc["km_median"]))
    add("no location", km is None)
    for k in HISTORY_FEATURES:
        table = enc["history"][k]
        given = (history_override or {}).get(k)
        add(f"{k} history", given if given is not None else table.get(f[k], table["_prior"]))
    for k, kept in enc["categories"].items():
        for c in kept[1:]:   # the first is the baseline
            add(f"{k}={c}", f[k] == c)
    add("weekend", f["weekend"])
    add("starts before 8 am", f["hour"] < 8)
    add("starts 4 pm or later", f["hour"] >= 16)
    lh, li, lo = math.log1p(f["hours_left"]), math.log1p(f["n_invited"]), math.log1p(f["hours_open"])
    lang = v[names.index("lang history")]
    add("log hours_left x lang history", lh * lang)
    add("log hours_left x log invited", lh * li)
    add("log hours_open x log invited", lo * li)
    return v, names


# --- The model --------------------------------------------------------------------------------------

_cache: dict = {}


def model() -> dict | None:
    """The fitted model from settings.FILL_MODEL_FILE, re-read when the file changes; None when there is none."""
    path = settings.FILL_MODEL_FILE
    try:
        stamp = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return None
    if _cache.get("stamp") != stamp:
        try:
            _cache.update(stamp=stamp, model=json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            _cache.update(stamp=stamp, model=None)
    return _cache["model"]


def risk(m: dict, f: dict) -> dict:
    """{"chance": 0..1, "level": "high" | "medium" | "low", "reasons": [what raises it most]} for one booking's features."""
    v, names = vector(f, m["enc"])
    w = m["w"]
    parts = [(x - mu) / (sd or 1) * wi for x, mu, sd, wi in zip(v, m["mu"], m["sd"], w[1:])]
    chance = 1 / (1 + math.exp(-(w[0] + sum(parts))))
    top = sorted(range(len(parts)), key=lambda j: -parts[j])
    reasons = list(dict.fromkeys(REASONS.get(names[j], names[j]) for j in top[:4] if parts[j] > 0.15))[:3]
    level = "high" if chance >= HIGH else "medium" if chance >= MEDIUM else "low"
    return {"chance": chance, "percent": round(chance * 100), "level": level, "reasons": reasons}


def score_open(rows: list[dict], now: datetime | None = None) -> dict:
    """Appointment id -> risk(...) for each row that is open (no interpreter), broadcast and not started yet.
    Reads each one's history (and full record, when the model uses it) a few at a time. No model: {}."""
    m = model()
    if not m:
        return {}
    now = now or datetime.now(timezone.utc)
    todo = [r for r in rows if r.get("state") in NEEDS_ATTENTION and r.get("id")
            and (parse_utc(r.get("startTime")) or now) > now]
    if not todo:
        return {}
    client = services.client

    def one(row):
        try:
            history = client.history(row["id"])
            details = details_of(client.appointment(row["id"])) if m.get("uses_details") else None
        except Exception:   # noqa: BLE001 - a score is a hint; the page shows the booking without one
            return row["id"], None
        f = features(row, history, details, now)
        return row["id"], (risk(m, f) if f else None)

    with ThreadPoolExecutor(max_workers=6) as pool:
        return {i: r for i, r in pool.map(one, todo) if r}
