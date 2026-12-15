"""Broadcasts: what is waiting in the queue and what became of the earlier ones, the MCHD groups, Send now and Cancel."""

from datetime import datetime, timedelta, timezone

from flask import Blueprint, redirect, render_template, request, url_for

from appointments.groups import read_groups, run_groups
from appointments.jobs import run_due_broadcasts
from appointments.queue import cancel_broadcast, due_text, queued_broadcasts
from core.audit import log_lookup
from core.timefmt import parse_utc
import settings
from settings import appointment_url, BROADCAST_FILE

bp = Blueprint("broadcasts", __name__)


def _queue_rows(items: list[dict]) -> list[dict]:
    out = []
    for i in items:
        r = dict(i)
        r["due_local"] = due_text(i.get("due"))
        r["done_local"] = due_text(i["done_at"]) if i.get("done_at") else ""
        r["boostlingo_url"] = appointment_url(i.get("number"))
        res = i.get("result") or {}
        if i.get("kind") == "rest":
            r["to"] = f"everyone else eligible, banned skipped ({i.get('first') or 'the requested interpreter'} had it first)"
        elif i.get("requested") and i.get("mode") == "only":
            r["to"] = f"only {i['requested']}"
        elif i.get("requested") and i.get("mode") == "first":
            r["to"] = f"first {i['requested']}; everyone else eligible later, the sooner it starts the sooner"
        elif i.get("requested"):
            r["to"] = f"{i['requested']}, first or only as usual for the language"
        else:
            r["to"] = "everyone eligible, banned skipped"
        if i.get("status") == "sent":
            r["outcome"] = res.get("said") or (f"Sent to {res.get('sent', 0)} interpreter{'' if res.get('sent') == 1 else 's'}"
                                               + (f" ({res['banned']} banned skipped)" if res.get("banned") else ""))
            r["names"] = ", ".join(res.get("names") or [])
        elif i.get("status") in ("failed", "skipped"):
            r["outcome"] = res.get("error") or i["status"]
        elif i.get("status") == "canceled":
            r["outcome"] = "Canceled"
        else:
            r["outcome"] = ""
        out.append(r)
    return out


@bp.get("/broadcasts", endpoint="page")
def broadcasts_page():
    """Broadcasts waiting for their time, and the recent ones that went out (or didn't)."""
    items = queued_broadcasts()
    pending = sorted([i for i in items if i.get("status") in ("pending", "sending")], key=lambda i: i.get("due") or "")
    done = sorted([i for i in items if i.get("status") not in ("pending", "sending")], key=lambda i: i.get("done_at") or "", reverse=True)[:50]
    return render_template("broadcasts.html", pending=_queue_rows(pending), done=_queue_rows(done), queue_path=str(BROADCAST_FILE),
                           running=not settings.NO_SCHEDULER, groups=_group_rows())


GROUP_STATUS = {"held": "held until the first is taken", "offered": "offered to {who} only", "taken": "taken",
                "broadcast": "broadcast to everyone", "failed": "not broadcast"}


def _group_rows() -> list[dict]:
    """Groups being followed, then the last few days' finished ones, for the Broadcasts page."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=3)
    out = []
    for g in reversed(read_groups()):
        if g.get("status") == "done" and (parse_utc(g.get("done_at")) or cutoff) < cutoff:
            continue
        who = (g.get("interpreter") or {}).get("name") or ""
        url = appointment_url
        out.append({**g, "who": who, "until_local": due_text(g.get("until")), "first_url": url(g["first"].get("number")),
                    "first_due_local": due_text(g["first"]["due"]) if g["first"].get("due") and not g.get("first_sent") else "",
                    "rest": [{**m, "url": url(m.get("number")), "text": GROUP_STATUS.get(m["status"], m["status"]).format(who=who or "?")
                              + (f" ({m['note']})" if m.get("note") and m["status"] in ("broadcast", "failed", "taken") else "")}
                             for m in g["rest"]]})
    return out[:30]


@bp.post("/broadcasts/group", endpoint="group")
def broadcast_group_now():
    """Stop waiting on a group: broadcast its remaining appointments to everyone now."""
    run_groups(only_id=request.form.get("id") or "-")
    return redirect(url_for("broadcasts.page"), code=303)


@bp.post("/broadcasts/send", endpoint="send")
def broadcast_send_now():
    done = run_due_broadcasts(only_id=request.form.get("id") or "")
    log_lookup("broadcast:send-now", f"{len(done)} sent")
    return redirect(url_for("broadcasts.page"), code=303)


@bp.post("/broadcasts/cancel", endpoint="cancel")
def broadcast_cancel():
    cancel_broadcast(request.form.get("id") or "")
    return redirect(url_for("broadcasts.page"), code=303)
