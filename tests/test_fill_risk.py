"""Unfilled risk: the features read from a booking's history, the Day view's pill, and how fill_model.py sorts outcomes."""

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import fakes

ROOT = Path(__file__).resolve().parents[1]
START, END = "2030-01-07T17:00:00Z", "2030-01-07T18:00:00Z"


def entry(event_id, when, user=7):
    return {"eventId": event_id, "dateOccured": when, "userAccountId": user, "comment": "", "userFullName": None}


def broadcast_history(*more, year=2029):
    """Created and broadcast to three interpreters on Dec 20, one of whom declined; then whatever follows.
    The Day view scores as of the real clock, so a page test passes a year already past."""
    return [entry(1, f"{year}-12-20T16:00:00Z"), entry(11, f"{year}-12-20T16:00:01Z"), entry(11, f"{year}-12-20T16:00:01Z"),
            entry(11, f"{year}-12-20T16:00:02Z"), entry(17, f"{year}-12-21T09:00:00Z"), *more]


def at(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def write_model(path, intercept):
    """A model that gives every booking the same chance: weights zero but the intercept."""
    import fillrisk
    enc = {"history": {k: {"_prior": 0.0} for k in fillrisk.HISTORY_FEATURES},
           "categories": {"type": ["onsite"], "gender": ["none"], "priority": ["1"]}, "km_median": 10.0}
    f = fillrisk.features(fakes.list_row(1, 1, START, END, state=3), broadcast_history(), None, at("2030-01-05T17:00:00Z"))
    _, names = fillrisk.vector(f, enc)
    path.write_text(json.dumps({"names": names, "mu": [0.0] * len(names), "sd": [1.0] * len(names),
                                "w": [intercept] + [0.0] * len(names), "enc": enc, "uses_details": False}), encoding="utf-8")


def test_features_count_invites_declines_and_waves_up_to_the_moment():
    import fillrisk
    row = fakes.list_row(1, 1, START, END, state=3)
    history = broadcast_history(entry(11, "2029-12-28T10:00:00Z"), entry(17, "2030-01-06T10:00:00Z"))
    f = fillrisk.features(row, history, None, at("2030-01-05T17:00:00Z"))
    assert (f["n_invited"], f["n_declined"], f["n_waves"]) == (4, 1, 2)   # the later decline isn't known yet
    assert f["hours_left"] == 48 and round(f["hours_open"]) == 16 * 24 + 1
    assert f["type"] == "onsite" and f["lang"] == "35" and f["has_details"] is False


def test_no_features_before_a_broadcast_with_an_interpreter_or_after_the_start():
    import fillrisk
    row = fakes.list_row(1, 1, START, END, state=3)
    assert fillrisk.features(row, [entry(1, "2029-12-20T16:00:00Z")], None, at("2030-01-05T00:00:00Z")) is None
    taken = broadcast_history(entry(3, "2029-12-22T09:00:00Z"))
    assert fillrisk.features(row, taken, None, at("2030-01-05T00:00:00Z")) is None
    assert fillrisk.features(row, broadcast_history(), None, at("2030-01-07T17:00:00Z")) is None


def test_an_interpreter_who_dropped_out_leaves_the_booking_open_again():
    import fillrisk
    evs = fillrisk.events(broadcast_history(entry(3, "2029-12-22T09:00:00Z"), entry(16, "2029-12-23T09:00:00Z")))
    assert fillrisk.covered_at(evs, at("2029-12-22T12:00:00Z")) and not fillrisk.covered_at(evs, at("2029-12-24T00:00:00Z"))


def test_the_day_view_shows_the_risk_of_an_open_broadcast_booking(web, boostlingo):
    import settings
    write_model(settings.FILL_MODEL_FILE, intercept=2.0)   # about 88%
    boostlingo.day = [fakes.list_row(800001, 1000000000001, START, END, state=3),
                      fakes.list_row(800002, 1000000000002, START, END, state=2)]   # not broadcast: no score
    boostlingo.answer("GET", "/api/web/appointment/history/800001", {"history": broadcast_history(year=2025)})
    boostlingo.answer("GET", "/api/web/appointment/history/800002", {"history": [entry(1, "2025-12-20T16:00:00Z")]})
    page = web.get("/day?date=2030-01-07").get_data(as_text=True)
    assert page.count("High risk of going unfilled · 88%") == 1   # in the booking's panel
    assert page.count(">High risk · 88%<") == 1                     # at the end of its line
    assert "1 likely to go unfilled." in page
    assert boostlingo.writes == []


def test_without_a_model_the_day_view_reads_no_histories(web, boostlingo):
    boostlingo.day = [fakes.list_row(800001, 1000000000001, START, END, state=3)]
    page = web.get("/day?date=2030-01-07").get_data(as_text=True)
    assert "risk of going unfilled" not in page
    assert not [p for p in boostlingo.paths_asked() if "/history/" in p]


def test_a_past_day_is_not_scored(web, boostlingo):
    import settings
    write_model(settings.FILL_MODEL_FILE, intercept=2.0)
    boostlingo.day = [fakes.list_row(800001, 1000000000001, "2020-01-07T17:00:00Z", "2020-01-07T18:00:00Z", state=3)]
    page = web.get("/day?date=2020-01-07").get_data(as_text=True)
    assert "risk of going unfilled" not in page
    assert not [p for p in boostlingo.paths_asked() if "/history/" in p]


def fill_model():
    spec = importlib.util.spec_from_file_location("fill_model", ROOT / "scripts" / "fill_model.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compact(event_id, when, why=None):
    return {"e": event_id, "t": when, "u": 7, **({"why": why} if why is not None else {})}


def test_fill_model_sorts_outcomes_the_way_boostlingo_records_them():
    fm = fill_model()
    row = lambda state: {"state": state, "startTime": START}   # noqa: E731
    invited = [compact(1, "2029-12-20T16:00:00Z"), compact(11, "2029-12-20T16:00:01Z")]
    took = [compact(3, "2029-12-22T09:00:00Z")]
    assert fm.outcome(row(7), invited + took) == "covered"
    assert fm.outcome(row(9), invited + [compact(10, "2030-01-06T09:00:00Z", "Declined, Unable to Cover.")]) == "unfilled"
    assert fm.outcome(row(9), invited + [compact(66, "2030-01-06T09:00:00Z", "Added:Unfilled")]) == "unfilled"
    # an interpreter took it, then dropped out, and nobody else came
    assert fm.outcome(row(9), invited + took + [compact(16, "2030-01-02T09:00:00Z"),
                                                compact(10, "2030-01-06T09:00:00Z", "Declined, Unable to Cover: 24 hour giveback")]) == "unfilled"
    client = compact(10, "2030-01-03T09:00:00Z", "Not necessary now: No pay & no charge")
    assert fm.outcome(row(9), invited + [client]) is None             # canceled before anyone took it: says nothing
    assert fm.outcome(row(9), invited + took + [client]) == "covered"  # it had an interpreter when canceled
    assert fm.outcome(row(9), invited + [compact(36, "2030-01-08T09:00:00Z")]) == "unfilled"   # archived after its time, nobody on it
    assert fm.outcome(row(3), invited) is None                         # still open
