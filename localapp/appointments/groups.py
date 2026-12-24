"""Groups: back-to-back appointments (MCHD batch) offered to the interpreter who takes the first. The groups file and the rules that follow one."""

import threading
import time
from datetime import datetime, timedelta, timezone

from appointments.queue import queued_broadcasts
from appointments.writes import send_broadcast
from boostlingo import BoostlingoError
from core.audit import log_lookup
from core.ids import BROADCASTED, CONFIRM, DRAFT_APPROVAL, IN_PROGRESS, NEW, SCHEDULED
from core.store import read_list, write_json
from core.text import text
from core.timefmt import parse_utc
import interpreter_names
import services
import settings
from settings import GROUP_FILE


# --- Groups: back-to-back appointments offered to the interpreter who takes the first ------------------
GROUP_LEAD_WAIT = timedelta(minutes=settings.GROUP_LEAD_MINUTES)    # for someone to take the first
GROUP_OFFER_WAIT = timedelta(minutes=settings.GROUP_OFFER_MINUTES)  # for them to take the rest
group_lock = threading.Lock()


def read_groups() -> list[dict]:
    return read_list(GROUP_FILE)


def write_groups(items: list[dict]) -> None:
    write_json(GROUP_FILE, items[-200:])


def _group_label(b: dict) -> str:
    """A group member as the Broadcasts page shows it (no patient details)."""
    return f"{b['weekday']} {b['date']} {b['appt_time']} · {b['clinic']} · {b['language']}"


def follow_group(label: str, members: list[tuple[dict, dict]]) -> None:
    """After a group is saved: keep following it (its first appointment broadcast, the rest held), or,
    if the first wasn't created, broadcast the rest now. A first whose broadcast is scheduled for later is
    followed from that time: the wait for someone to take it starts when the broadcast goes out, and if
    the queued broadcast is canceled or fails, the rest go to everyone."""
    now = datetime.now(timezone.utc)
    first_b, first_r = members[0]
    rest = [(b, r) for b, r in members[1:] if r.get("ok") and r.get("id")]
    if not rest:
        return
    if first_r.get("held") or not (first_r.get("ok") and first_r.get("id")):
        for b, r in rest:   # nobody to follow: broadcast as usual
            r["broadcast"] = send_broadcast(r["id"])
        return
    bc = first_r.get("broadcast") or {}
    due = parse_utc(bc.get("due_iso")) if bc.get("scheduled") else None
    group = {"id": f"{first_r['id']}-{int(time.time())}", "label": label, "created_at": now.isoformat(timespec="seconds"),
             "status": "waiting", "until": ((due or now) + GROUP_LEAD_WAIT).isoformat(timespec="seconds"), "interpreter": None,
             "first": {"id": first_r["id"], "number": first_r.get("number", ""), "label": _group_label(first_b),
                       **({"queue_id": bc.get("queue_id"), "due": bc.get("due_iso")} if due else {})},
             "rest": [{"id": r["id"], "number": r.get("number", ""), "label": _group_label(b), "status": "held"} for b, r in rest]}
    with group_lock:
        items = read_groups()
        items.append(group)
        write_groups(items)
    log_lookup(f"group:{group['id']}", f"following; {len(rest)} held")


def _states(ids: list[int]) -> dict[int, dict]:
    """Each appointment's state and assigned interpreters, from Boostlingo's list."""
    return {r["id"]: r for r in services.client.appointments_by_id(ids) if r.get("id")}


def _taken_by(row: dict | None) -> dict | None:
    """The interpreter an appointment is scheduled with (confirmed), if any."""
    if not row or row.get("state") not in (SCHEDULED, IN_PROGRESS):
        return None
    for i in row.get("interpreters") or []:
        if (i.get("status") or {}).get("name") == "Confirmed" and i.get("id"):
            return {"id": i["id"], "name": text(i.get("name"))}
    return None


def _broadcast_rest(group: dict, why: str, only: list[dict] | None = None) -> None:
    for m in only if only is not None else group["rest"]:
        if m["status"] in ("held", "offered"):
            res = send_broadcast(m["id"])
            m.update(status="broadcast" if res.get("ok") else "failed", note=why if res.get("ok") else res.get("error", ""),
                     done_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def _queued_first(group: dict) -> dict | None:
    """The queue entry for the group's first appointment, when its broadcast was scheduled rather than sent."""
    qid = (group.get("first") or {}).get("queue_id")
    if not qid:
        return None
    return next((i for i in queued_broadcasts() if i.get("id") == qid), None)


def run_groups(now: datetime | None = None, only_id: str | None = None) -> None:
    """One look at every group being followed (the scheduler calls this every half minute):
    - the first one taken (Scheduled): offer the held ones to that interpreter only;
    - not taken in time, or canceled: broadcast the held ones to everyone;
    - an offered one taken: done; turned down (back to New) or not taken in time: broadcast it to everyone.
    `only_id` broadcasts that group's remaining ones now (the Broadcasts page's button)."""
    now = now or datetime.now(timezone.utc)
    with group_lock:
        items = read_groups()
        active = [g for g in items if g.get("status") in ("waiting", "offered") and (not only_id or g["id"] == only_id)]
        if not active:
            return
        try:
            states = _states(sorted({g["first"]["id"] for g in active} | {m["id"] for g in active for m in g["rest"]}))
        except BoostlingoError as exc:
            log_lookup("group:check", str(exc))
            return
        for g in active:
            if only_id:
                _broadcast_rest(g, "broadcast by hand")
            elif g["status"] == "waiting":
                first = states.get(g["first"]["id"])
                who = _taken_by(first)
                queued = _queued_first(g)
                if queued and queued.get("status") in ("pending", "sending") and not who:
                    continue    # the first's broadcast hasn't gone out yet: nothing to wait for
                if queued and queued.get("status") == "sent" and not g.get("first_sent"):
                    sent_at = parse_utc(queued.get("done_at")) or now   # the wait starts when it went out, however late
                    g["first_sent"] = sent_at.isoformat(timespec="seconds")
                    g["until"] = max(parse_utc(g["until"]) or now, sent_at + GROUP_LEAD_WAIT).isoformat(timespec="seconds")
                if who and interpreter_names.is_placeholder(who["name"], who["id"]):   # never offered more without the scheduler's say
                    g["interpreter"] = who
                    _broadcast_rest(g, f"the first went to {who['name']}, a placeholder, so the rest went to everyone")
                elif who:
                    g["interpreter"] = who
                    for m in g["rest"]:
                        status, body = services.client.broadcast(m["id"], [who["id"]])
                        if status == 200:
                            m.update(status="offered", until=(now + GROUP_OFFER_WAIT).isoformat(timespec="seconds"))
                        else:
                            _broadcast_rest(g, f"couldn't offer it to {who['name']}", only=[m])
                    g["status"] = "offered"
                elif queued and queued.get("status") in ("canceled", "skipped", "failed"):
                    _broadcast_rest(g, "the first's scheduled broadcast was canceled" if queued["status"] == "canceled"
                                    else f"the first wasn't broadcast ({(queued.get('result') or {}).get('error') or queued['status']})")
                elif (parse_utc(g["until"]) or now) <= now or (first and first.get("state") not in (DRAFT_APPROVAL, NEW, BROADCASTED, CONFIRM, SCHEDULED)):
                    _broadcast_rest(g, "nobody took the first one in time" if (parse_utc(g["until"]) or now) <= now else "the first one was canceled")
            if g["status"] == "offered":
                for m in g["rest"]:
                    if m["status"] != "offered":
                        continue
                    row = states.get(m["id"])
                    if _taken_by(row):
                        m.update(status="taken", note=f"taken by {_taken_by(row)['name']}", done_at=now.isoformat(timespec="seconds"))
                    elif row and row.get("state") == NEW:
                        _broadcast_rest(g, f"{g['interpreter']['name']} turned it down", only=[m])
                    elif (parse_utc(m.get("until")) or now) <= now and not (row and row.get("state") == CONFIRM):
                        _broadcast_rest(g, f"{g['interpreter']['name']} didn't take it in time", only=[m])
            if all(m["status"] not in ("held", "offered") for m in g["rest"]):
                g["status"] = "done"
                g["done_at"] = now.isoformat(timespec="seconds")
        write_groups(items)
