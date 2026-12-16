"""Fit the unfilled-risk model the Day view uses (localapp/fillrisk.py).

    python scripts/fill_model.py pull 2026-08-15 2026-12-14   # past bookings and their histories, reads only
    python scripts/fill_model.py fit                           # fit, test on the latest weeks, write the model

pull reads Boostlingo's appointment list day by day, then each booking's history (3 at a time, waiting when Boostlingo
says "too many requests"), with a client that cannot write. With --details it reads each full record as well (gender
preference, city, ...); on two months of bookings those did not make the model better, so it is off by default. It keeps only what the model uses: event ids and times, cancel reasons and labels, the
language, account, city and the like; no names, contacts or notes. It goes to settings.FILL_DATA and is skipped where
already there, so a later pull only adds new days.

fit sorts the finished bookings into covered and unfilled (see outcome()), looks at each open broadcast one as it
stood at several moments before its start, fits a logistic regression on the earlier bookings, reports how it does on
the latest weeks, then fits again on everything and writes localapp/fill-model.json (settings.FILL_MODEL_FILE). The Day
view picks it up on its next load. Commit and push that file, and build the shared copy, so every copy of the app
scores with it. The pulled bookings in settings.FILL_DATA stay on this computer. Needs numpy.

How Boostlingo records an unfilled booking: the cancel reason "Declined, Unable to Cover" (with ": 24 hour giveback"
or ": unfilled" at times) and/or the label "Unfilled", state Archived; some were only archived by the system after
their time with no interpreter. A client's cancellation is "Not necessary now" (label "Cancel no pay & no charge") or
"Same Day Cancellation" (label "PAY CANCELLATION"). Those tell nothing about filling unless an interpreter was on the
booking when it was canceled, so the others are left out.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("IRCO_TOOLS_DRY_RUN", "1")      # this script only reads; the client is dry all the same
os.environ.setdefault("IRCO_TOOLS_NO_SCHEDULER", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "localapp"))

import fillrisk  # noqa: E402
import settings  # noqa: E402
from boostlingo import Boostlingo  # noqa: E402
from core.ids import (ARCHIVED_BY_SYSTEM, AUTO_CANCELED, CANCELED_EVENT, COMPLETED, IN_PROGRESS, INVITED, LABEL_ADDED,  # noqa: E402
                      NEEDS_ATTENTION, OPPORTUNITY_LOST, SCHEDULED, STATUS_CHANGED)
from core.timefmt import parse_utc  # noqa: E402

ROW_KEYS = ["id", "accountUniqueId", "state", "translationTypeId", "languageFromId", "languageToId", "companyAccountId",
            "companyName", "startTime", "endTime", "scheduledStartTime", "timezone", "numberOfInterpreters", "isTraining"]
CHECK_HOURS_LEFT = [336, 240, 168, 120, 96, 72, 48, 36, 24, 16, 12, 8, 4, 2]   # moments a past booking is looked at
CHECK_HOURS_OPEN = [5 / 60, 0.5, 1, 3]                                          # ... and these after its first invite
READERS = 3                          # reads at a time: Boostlingo answers "too many requests" (HTTP 429) to more
THROTTLE_WAITS_S = [15, 60, 180]     # after a 429, wait this long and try again; after the last, stop the pull
CLIENT_CANCEL = ("not necessary now", "same day cancellation", "appointment made in error", "time changed", "no-show consumer")


# --- pull ------------------------------------------------------------------------------------------

def read_lines(path: Path) -> dict:
    """id -> record, from a file of one JSON object per line (a half-written last line is skipped)."""
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                o = json.loads(line)
            except ValueError:
                continue
            out[o["id"]] = o
    return out


def compact(entry: dict) -> dict:
    """One history entry without names: event, time, user account, and the cancel reason or label it states."""
    eid, text = entry.get("eventId"), entry.get("comment") or ""
    keep = {"e": eid, "t": entry.get("dateOccured"), "u": entry.get("userAccountId")}
    if eid == CANCELED_EVENT:
        m = re.search(r" with (.*)$", text)
        keep["why"] = m.group(1)[:80] if m else ""
    elif eid == LABEL_ADDED:
        m = re.search(r"Label (\w+): (.*?) by ", text)
        keep["why"] = f"{m.group(1)}:{m.group(2)}" if m else ""
    elif eid == STATUS_CHANGED:
        m = re.search(r"from (\w+) -> (\w+)", text, re.I)
        keep["why"] = f"{m.group(1)}->{m.group(2)}" if m else ""
    elif eid == OPPORTUNITY_LOST:
        m = re.search(r"for (\d+) interpreter", text)
        keep["n"] = int(m.group(1)) if m else None
    return keep


def pull(first: dt.date, last: dt.date, details: bool = False) -> None:
    client = Boostlingo(settings.BASE_URL, settings.BOOSTLINGO_EMAIL, settings.BOOSTLINGO_PASSWORD, dry_run=True)
    assert client.dry_run
    data = settings.FILL_DATA
    data.mkdir(parents=True, exist_ok=True)
    rows = read_lines(data / "rows.jsonl")
    with (data / "rows.jsonl").open("a", encoding="utf-8") as f:
        day = first
        while day <= last:
            for r in client.appointments_between(f"{day}T00:00:00Z", f"{day}T23:59:59Z"):
                if r.get("id") and r["id"] not in rows:
                    rows[r["id"]] = {k: r.get(k) for k in ROW_KEYS}
                    f.write(json.dumps(rows[r["id"]]) + "\n")
            print(day, len(rows), flush=True)
            day += dt.timedelta(days=1)
    jobs = [("history.jsonl", lambda i: {"id": i, "h": [compact(e) for e in client.history(i)]})]
    if details:
        jobs.append(("details.jsonl", lambda i: {"id": i, **fillrisk.details_of(client.appointment(i))}))
    stop = threading.Event()   # Boostlingo kept saying "too many requests": read nothing more this run
    for name, fetch in jobs:
        have = read_lines(data / name)
        todo = [i for i in rows if i not in have]
        print(f"{name}: {len(todo)} to read", flush=True)

        def safe(i, fetch=fetch):
            for wait in THROTTLE_WAITS_S + [None]:
                if stop.is_set():
                    return {"id": i, "error": "not read: Boostlingo was refusing requests"}
                try:
                    return fetch(i)
                except Exception as exc:   # noqa: BLE001 - one failed read is skipped; the next pull tries it again
                    if "HTTP 429" not in str(exc):
                        return {"id": i, "error": str(exc)[:200]}
                    if wait is None:
                        stop.set()
                        return {"id": i, "error": str(exc)[:200]}
                    time.sleep(wait)   # too many requests: wait, so the app on this login keeps working

        failed = collections.Counter()
        with (data / name).open("a", encoding="utf-8") as f, ThreadPoolExecutor(max_workers=READERS) as pool:
            for n, rec in enumerate(pool.map(safe, todo), 1):
                if "error" in rec:
                    failed[rec["error"]] += 1
                else:
                    f.write(json.dumps(rec) + "\n")
                if n % 500 == 0:
                    f.flush(); print(f"  {n} / {len(todo)}, {sum(failed.values())} failed", flush=True)
        if failed:
            print(f"  {sum(failed.values())} could not be read (run pull again to retry them):", flush=True)
            for text, count in failed.most_common(3):
                print(f"    {count} x {text}", flush=True)
        if stop.is_set():
            print("Stopped: Boostlingo kept answering 'too many requests'. Run pull again later; it carries on.", flush=True)
            return


# --- fit -------------------------------------------------------------------------------------------

def raw(history: list[dict]) -> list[dict]:
    """Compact history entries back in the shape fillrisk reads."""
    return [{"eventId": e["e"], "dateOccured": e["t"], "userAccountId": e.get("u")} for e in history]


def outcome(row: dict, history: list[dict]) -> str | None:
    """'covered', 'unfilled', or None when the booking says nothing about filling (canceled by the client before anyone
    took it, an interpreter no-show, not finished yet)."""
    if row["state"] in NEEDS_ATTENTION or row["state"] in (SCHEDULED, IN_PROGRESS):
        return None
    if row["state"] == COMPLETED:
        return "covered"
    reasons = " | ".join(e.get("why", "") for e in history if e["e"] == CANCELED_EVENT).lower()
    labels = " | ".join(e.get("why", "") for e in history if e["e"] == LABEL_ADDED).lower()
    evs = fillrisk.events(raw(history))
    canceled = min((parse_utc(e["t"]) for e in history if e["e"] == CANCELED_EVENT), default=None)
    covered_then = bool(canceled and fillrisk.covered_at(evs, canceled))
    if "unable to cover" in reasons or "unfilled" in labels:
        return "unfilled"
    if "no-show interpreter" in reasons:
        return None
    if any(k in reasons for k in CLIENT_CANCEL) or "pay cancellation" in labels or "cancel no pay" in labels:
        return "covered" if covered_then else None
    if any(e["e"] == AUTO_CANCELED for e in history):
        return "covered" if covered_then else "unfilled"
    if any(e["e"] == ARCHIVED_BY_SYSTEM for e in history) and not reasons:
        start = parse_utc(row.get("startTime"))
        return "covered" if start and fillrisk.covered_at(evs, start) else "unfilled"
    return None


def snapshots(row: dict, history: list[dict], details: dict | None) -> list[dict]:
    """The booking's features at each moment it was looked at while open and broadcast."""
    evs = fillrisk.events(raw(history))
    start = parse_utc(row.get("startTime"))
    invites = [when for eid, when, _ in evs if eid == INVITED]
    if not start or not invites:
        return []
    canceled = min((parse_utc(e["t"]) for e in history if e["e"] == CANCELED_EVENT), default=None)
    moments = {start - dt.timedelta(hours=h) for h in CHECK_HOURS_LEFT} | {invites[0] + dt.timedelta(hours=h) for h in CHECK_HOURS_OPEN}
    out = []
    for at in sorted(moments):
        if at < invites[0] or (canceled and at >= canceled):
            continue
        f = fillrisk.features(row, raw(history), details, at)
        if f:
            out.append(f)
    return out


def history_table(group: list[dict], key: str, m: float = 10) -> dict:
    """Log-odds that a category's bookings went unfilled, pulled toward the overall rate when it has few; '_prior' for unseen."""
    prior = (sum(b["y"] for b in group) + 1) / (len(group) + 2)
    n, pos = collections.Counter(), collections.Counter()
    for b in group:
        n[b["snaps"][0][key]] += 1; pos[b["snaps"][0][key]] += b["y"]
    logit = lambda p: math.log(p / (1 - p))   # noqa: E731
    return {k: logit((pos[k] + m * prior) / (n[k] + m)) for k in n} | {"_prior": logit(prior)}


def encoders(group: list[dict]) -> dict:
    cats = {}
    for k, top in fillrisk.CATEGORIES.items():
        c = collections.Counter(b["snaps"][0][k] for b in group)
        cats[k] = [v for v, _ in (c.most_common(top) if top else c.most_common())]
    kms = sorted(b["snaps"][0]["km_portland"] for b in group if b["snaps"][0]["km_portland"] is not None)
    return {"history": {k: history_table(group, k) for k in fillrisk.HISTORY_FEATURES}, "categories": cats,
            "km_median": kms[len(kms) // 2] if kms else 10.0}


def out_of_fold(group: list[dict], k: int = 5) -> dict:
    """Each booking's category history from the other bookings only, so its own outcome is not an input."""
    res = {}
    for fold in range(k):
        rest = [b for b in group if b["id"] % k != fold]
        tables = {key: history_table(rest, key) for key in fillrisk.HISTORY_FEATURES}
        for b in group:
            if b["id"] % k == fold:
                s = b["snaps"][0]
                res[b["id"]] = {key: tables[key].get(s[key], tables[key]["_prior"]) for key in fillrisk.HISTORY_FEATURES}
    return res


def design(group, enc, override=None):
    import numpy as np
    X, y, hours_left = [], [], []
    names = None
    for b in group:
        for s in b["snaps"]:
            v, names = fillrisk.vector(s, enc, (override or {}).get(b["id"]))
            X.append(v); y.append(b["y"]); hours_left.append(s["hours_left"])
    return np.array(X), np.array(y), np.array(hours_left), names


def fit_logistic(X, y, lam: float = 1.0) -> dict:
    """L2-regularised logistic regression on standardised inputs, by Newton's method."""
    import numpy as np
    mu, sd = X.mean(0), X.std(0)
    sd[sd == 0] = 1
    Z = np.hstack([np.ones((len(X), 1)), (X - mu) / sd])
    w = np.zeros(Z.shape[1])
    reg = lam * np.eye(Z.shape[1]); reg[0, 0] = 0
    for _ in range(50):
        p = 1 / (1 + np.exp(-Z @ w))
        step = np.linalg.solve((Z * (p * (1 - p))[:, None]).T @ Z + reg, Z.T @ (p - y) + reg @ w)
        w -= step
        if np.abs(step).max() < 1e-6:
            break
    return {"mu": mu.tolist(), "sd": sd.tolist(), "w": w.tolist()}


def predict(m, X):
    import numpy as np
    Z = np.hstack([np.ones((len(X), 1)), (X - np.array(m["mu"])) / np.array(m["sd"])])
    return 1 / (1 + np.exp(-Z @ np.array(m["w"])))


def auc(y, p) -> float:
    import numpy as np
    order = np.argsort(p)
    ranks = np.empty(len(p)); ranks[order] = np.arange(1, len(p) + 1)
    n1, n0 = y.sum(), len(y) - y.sum()
    return float((ranks[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)) if n1 and n0 else float("nan")


def fit(test_from: dt.datetime, use_details: bool) -> None:
    import numpy as np
    data = settings.FILL_DATA
    rows, hists = read_lines(data / "rows.jsonl"), read_lines(data / "history.jsonl")
    dets = read_lines(data / "details.jsonl") if use_details else {}
    bookings, kinds = [], collections.Counter()
    for i, r in rows.items():
        h = hists.get(i)
        if not h or r.get("isTraining"):
            continue
        o = outcome(r, h["h"])
        kinds[o] += 1
        if o is None:
            continue
        snaps = snapshots(r, h["h"], dets.get(i))
        if snaps:
            bookings.append({"id": i, "y": int(o == "unfilled"), "start": parse_utc(r["startTime"]), "snaps": snaps})
    print(f"{len(rows)} bookings read: {dict(kinds)}")
    print(f"{len(bookings)} were open after being broadcast ({sum(b['y'] for b in bookings)} of them went unfilled), "
          f"{sum(len(b['snaps']) for b in bookings)} moments")

    train = [b for b in bookings if b["start"] < test_from]
    test = [b for b in bookings if b["start"] >= test_from]
    enc = encoders(train)
    Xtr, ytr, _, names = design(train, enc, out_of_fold(train))
    Xte, yte, hl, _ = design(test, enc)
    m = fit_logistic(Xtr, ytr)
    p = predict(m, Xte)
    base = [names.index(n) for n in ("lang history", "log hours_left", "log hours_open")]
    mb = fit_logistic(Xtr[:, base], ytr)
    pb = predict(mb, Xte[:, base])
    print(f"\nTest: {len(test)} bookings starting {test_from.date()} or later, {len(yte)} moments, {yte.mean():.0%} unfilled")
    print(f"  AUC {auc(yte, p):.3f} (language + time alone: {auc(yte, pb):.3f})")
    for lo, hi, label in ((72, 1e9, "72 h or more before"), (24, 72, "24-72 h before"), (0, 24, "under 24 h before")):
        k = (hl >= lo) & (hl < hi)
        print(f"  {label:>20}: AUC {auc(yte[k], p[k]):.3f} (language + time {auc(yte[k], pb[k]):.3f}), n={k.sum()}")
    print("  chance given -> share that went unfilled")
    edges = np.quantile(p, np.linspace(0, 1, 6))
    for a, b in zip(edges[:-1], edges[1:]):
        k = (p >= a) & (p <= b)
        print(f"    {p[k].mean():5.0%} -> {yte[k].mean():5.0%} (n={k.sum()})")
    for hours in (72, 24):
        k = np.isclose(hl, hours, atol=0.01)
        f = k & (p >= fillrisk.HIGH)
        if f.sum():
            print(f"  {hours} h before the start, 'high': {f.sum()} flagged, {yte[f].mean():.0%} went unfilled, "
                  f"{yte[f].sum()} of {yte[k].sum()} unfilled ones caught")

    enc_all = encoders(bookings)
    X, y, _, names = design(bookings, enc_all, out_of_fold(bookings))
    final = fit_logistic(X, y)
    order = sorted(range(len(names)), key=lambda j: -abs(final["w"][j + 1]))
    print("\nStrongest factors (+ raises the chance of going unfilled):")
    for j in order[:15]:
        print(f"  {final['w'][j + 1]:+.2f}  {names[j]}")
    settings.FILL_MODEL_FILE.write_text(json.dumps(final | {
        "names": names, "enc": enc_all, "uses_details": use_details, "fitted": dt.datetime.now(dt.timezone.utc).isoformat(),
        "bookings": len(bookings), "test_auc": auc(yte, p)}), encoding="utf-8")
    print(f"\nWrote {settings.FILL_MODEL_FILE}. Commit and push it to share it.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pull", help="read past bookings from Boostlingo (reads only)")
    p.add_argument("first", type=dt.date.fromisoformat)
    p.add_argument("last", type=dt.date.fromisoformat)
    p.add_argument("--details", action="store_true", help="also read each booking's full record (gender, city, ...): one more read each")
    f = sub.add_parser("fit", help="fit the model and write it for the Day view")
    f.add_argument("--test-from", type=dt.date.fromisoformat, help="test on bookings from this day on (default: the last 3 weeks)")
    f.add_argument("--details", action="store_true", help="use the full-record fields too (pulled with --details); the Day view then reads each open booking's record as well")
    a = ap.parse_args()
    if a.cmd == "pull":
        pull(a.first, a.last, a.details)
    else:
        rows = read_lines(settings.FILL_DATA / "rows.jsonl")
        last = max((parse_utc(r.get("startTime")) for r in rows.values() if parse_utc(r.get("startTime"))), default=None)
        if last is None:
            sys.exit("Nothing pulled yet: run  python scripts/fill_model.py pull FIRST LAST  first.")
        test_from = (dt.datetime.combine(a.test_from, dt.time(), dt.timezone.utc) if a.test_from
                     else min(last, dt.datetime.now(dt.timezone.utc)) - dt.timedelta(days=21))
        fit(test_from, a.details)


if __name__ == "__main__":
    main()
