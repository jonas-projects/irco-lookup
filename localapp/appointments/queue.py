"""Broadcasts waiting for their time: the queue file, and adding to it or canceling in it. Sending is in jobs.py."""

import threading
import time
from datetime import datetime, timezone

from core.audit import log_lookup
from core.store import read_list, write_json
from core.timefmt import DAY_TZ, fmt_time, parse_utc
from settings import BROADCAST_FILE


# --- Delayed broadcasts --------------------------------------------------------------------
# A scheduler can't live in Boostlingo (its auto-broadcast has only a batch size and interval), so it
# lives here: a small queue file, a thread that checks it every half minute while IRCO lookup runs,
# and a page to see, send now or cancel what's waiting. Closed at the time? It sends when next started.

queue_lock = threading.Lock()


def read_queue() -> list[dict]:
    return read_list(BROADCAST_FILE)


def write_queue(items: list[dict]) -> None:
    write_json(BROADCAST_FILE, items)


def queued_broadcasts() -> list[dict]:
    with queue_lock:
        return read_queue()


def due_text(iso: str) -> str:
    dt = parse_utc(iso)
    return fmt_time(dt, DAY_TZ) if dt else str(iso)


def schedule_broadcast(appointment_id: int, number: str, label: str, account: str, due_utc: str, requested: str = "", mode: str = "",
                       kind: str = "", first: str = "", requested_ids=None) -> dict:
    """Queue a broadcast for later. Returns a result in the same shape the page shows for a sent one.
    mode: how a requested interpreter is treated when it goes out, "first" or "only" ("" lets the appointment's
    language decide then). kind "rest" is the second step of a "first" broadcast: everyone eligible who has not been
    invited yet, after the interpreter(s) named in `first` had it to themselves. requested_ids: the Boostlingo
    interpreters picked for the requested names, kept as "123,456"."""
    item = {"id": f"{appointment_id}-{int(time.time() * 1000)}", "appointment_id": int(appointment_id), "number": str(number or ""),
            "label": label, "account": account, "due": due_utc, "requested": requested or "",
            **({"mode": mode} if mode else {}), **({"kind": kind, "first": first} if kind else {}),
            **({"requested_ids": ",".join(str(int(i)) for i in requested_ids)} if requested_ids and requested else {}),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "status": "pending"}
    with queue_lock:
        items = read_queue()
        items.append(item)
        write_queue(items)
    log_lookup(f"broadcast:{appointment_id}", f"scheduled for {due_utc}" + (" (the rest, after the requested interpreter)" if kind == "rest" else ""))
    return {"ok": True, "scheduled": True, "due": due_text(due_utc), "due_iso": due_utc, "queue_id": item["id"], "requested": requested or "",
            **({"mode": mode} if mode else {}), **({"kind": kind, "first": first} if kind else {})}


def cancel_broadcast(queue_id: str) -> bool:
    with queue_lock:
        items = read_queue()
        hit = next((i for i in items if i.get("id") == queue_id and i.get("status") == "pending"), None)
        if not hit:
            return False
        hit.update(status="canceled", done_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        write_queue(items)
    log_lookup(f"broadcast:{hit['appointment_id']}", "scheduled broadcast canceled")
    return True
