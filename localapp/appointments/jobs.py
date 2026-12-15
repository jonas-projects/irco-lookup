"""What runs on a timer while IRCO lookup is open: sending queued broadcasts that have come due, following groups, checking
watched appointments (reads only), and keeping the HealthTrio session alive. Nothing here starts by itself: app.start_jobs() starts the threads.
"""

import threading
import time
from datetime import datetime, timezone

from appointments.groups import run_groups
from appointments.queue import queue_lock, read_queue, write_queue
from appointments.watches import check_if_due as check_watches_if_due
from appointments.writes import send_broadcast, send_rest
from boostlingo import BoostlingoError
from core.audit import log_lookup
from core.ids import BROADCASTED, NOT_BROADCAST
from core.timefmt import parse_utc
import services
import settings


SCHEDULER_SECONDS = 30


def _send_queued(item: dict) -> dict:
    """Send one queued broadcast now, unless the appointment has moved on (broadcast by hand, scheduled, canceled)."""
    try:
        a = services.client.appointment(item["appointment_id"])
    except BoostlingoError as exc:
        return {"status": "failed", "result": {"ok": False, "error": f"Couldn't read the appointment: {exc}"}}
    state = a.get("appointmentStateId")
    if item.get("kind") == "rest":
        # The second step of "requested first": everyone else, while nobody has taken it. Broadcasted means the
        # requested interpreter hasn't answered; New, that they turned it down. Anything further on is settled.
        start = parse_utc(a.get("startTime"))
        if state not in NOT_BROADCAST | {BROADCASTED}:
            return {"status": "skipped", "result": {"ok": False, "error": f"Not sent to the rest: the appointment is {a.get('appointmentStateName') or 'settled'}."}}
        if start and start <= datetime.now(timezone.utc):
            return {"status": "skipped", "result": {"ok": False, "error": "Not sent to the rest: the appointment has already started."}}
        res = send_rest(item["appointment_id"], a)
        return {"status": "sent" if res.get("ok") else "failed", "result": res}
    if state not in NOT_BROADCAST:  # anything past Draft approval or New was handled already
        return {"status": "skipped", "result": {"ok": False, "error": f"Not sent: the appointment is {a.get('appointmentStateName') or 'no longer New'}."}}
    res = send_broadcast(item["appointment_id"], item.get("requested") or "", item.get("mode") or "", item.get("label") or "",
                         item.get("requested_ids") or None)
    return {"status": "sent" if res.get("ok") else "failed", "result": res}


def run_due_broadcasts(now: datetime | None = None, only_id: str | None = None) -> list[dict]:
    """Send every pending broadcast whose time has come (or the one named, whatever its time). Returns what was done."""
    now = now or datetime.now(timezone.utc)
    with queue_lock:
        items = read_queue()
        due = [i for i in items if i.get("status") == "pending" and (i.get("id") == only_id if only_id else (parse_utc(i.get("due")) or now) <= now)]
        for i in due:
            i["status"] = "sending"
        if due:
            write_queue(items)
    done = []
    for i in due:
        outcome = _send_queued(i)
        with queue_lock:
            items = read_queue()
            for j in items:
                if j.get("id") == i["id"]:
                    j.update(outcome, done_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                    done.append(j)
            write_queue(items)
    return done


def _scheduler_loop() -> None:
    while True:
        try:
            run_due_broadcasts()
            run_groups()
            check_watches_if_due()
        except Exception as exc:  # noqa: BLE001  (keep the thread alive whatever Boostlingo or the disk does)
            try:
                log_lookup("broadcast:scheduler", f"{type(exc).__name__}: {exc}")
            except OSError:
                pass
        time.sleep(SCHEDULER_SECONDS)


HEALTHTRIO_KEEPALIVE_MINUTES = settings.HEALTHTRIO_KEEPALIVE_MINUTES   # 0 turns it off


def _healthtrio_keepalive_loop() -> None:
    """While a HealthTrio window is signed in, fetch its home page every few minutes from inside the tab, so the
    session doesn't time out between lookups. Nothing happens when the window is closed or signed out."""
    was = None
    while True:
        time.sleep(HEALTHTRIO_KEEPALIVE_MINUTES * 60)
        try:
            s = services.healthtrio.status()
            if s["open"] and (s["signed_in"] or s["session_ended"]):
                ok = services.healthtrio.ping()
                if ok != was:
                    log_lookup("healthtrio", "session alive" if ok else "session ended")
                was = ok
        except Exception as exc:  # noqa: BLE001  (keep the thread alive)
            try:
                log_lookup("healthtrio", f"keepalive: {type(exc).__name__}")
            except OSError:
                pass


def start() -> None:
    """Start the timers: queued broadcasts and groups, and the HealthTrio keep-alive. Called once by app.start_jobs()."""
    threading.Thread(target=_scheduler_loop, name="broadcasts", daemon=True).start()
    if HEALTHTRIO_KEEPALIVE_MINUTES > 0:
        threading.Thread(target=_healthtrio_keepalive_loop, name="healthtrio-keepalive", daemon=True).start()
