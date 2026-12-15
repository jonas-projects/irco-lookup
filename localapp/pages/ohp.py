"""OHP check: a workbook of member IDs looked up in HealthTrio in the background (ohpcheck.py does the work)."""

import re
import threading
from datetime import date

from flask import abort, Blueprint, redirect, render_template, request, url_for

from core.audit import log_lookup
from pages.table import TABLE_SCAN_MAX_BYTES
import services

bp = Blueprint("ohp", __name__)


# --- OHP check: a workbook of member IDs looked up in HealthTrio (ohpcheck.py) -------------------------
_ohp_threads: dict[str, threading.Event] = {}   # job id -> its stop flag, while it runs
_ohp_lock = threading.Lock()


def _ohp_jobs():
    import ohpcheck
    out = []
    for j in ohpcheck.jobs():
        with _ohp_lock:
            if j["state"] == "running" and j["id"] not in _ohp_threads:
                j["state"] = "stopped"   # the app was restarted mid-check: Continue picks it up
        j["rows_total"] = len((ohpcheck.load(j["id"]) or {}).get("rows", []))
        out.append(j)
    return out


@bp.get("/ohp", endpoint="page")
def ohp_page():
    import ohpcheck
    return render_template("ohp.html", jobs=_ohp_jobs(), today=date.today().isoformat(), folder=str(ohpcheck.FOLDER),
                           error=request.args.get("error") or "")


@bp.post("/ohp/start", endpoint="start")
def ohp_start():
    """A new check from an uploaded workbook (IDs in column A of its first sheet) or pasted IDs."""
    import ohpcheck
    if (request.content_length or 0) > TABLE_SCAN_MAX_BYTES:
        return redirect(url_for("ohp.page", error="That file is too big."), code=303)
    f = request.files.get("workbook")
    data = f.read() if f and f.filename else b""
    ids: list[str] = []
    if data:
        try:
            ids = ohpcheck.ids_from_workbook(data)
        except Exception as exc:  # noqa: BLE001
            return redirect(url_for("ohp.page", error=f"Couldn't read the workbook: {exc}"), code=303)
    ids += ohpcheck.ids_from_text(request.form.get("ids") or "")
    if not ids:
        return redirect(url_for("ohp.page", error="No member IDs found: column A of the workbook's first sheet, or paste them."), code=303)
    try:
        asof = date.fromisoformat(request.form.get("asof") or "")
    except ValueError:
        asof = date.today()
    name = (request.form.get("name") or "").strip() or (f.filename if f and f.filename else "")
    job_id = ohpcheck.new_job(name, ids, asof, data or None)
    log_lookup(f"ohp:{job_id}", f"new check: {len(ids)} ids")
    return _ohp_run(job_id)


def _ohp_run(job_id: str):
    import ohpcheck
    with _ohp_lock:
        if job_id in _ohp_threads:
            return redirect(url_for("ohp.page"), code=303)
        stop = threading.Event()
        _ohp_threads[job_id] = stop

    def work():
        try:
            ohpcheck.run(job_id, services.healthtrio, stop, log=lambda m: log_lookup("ohp", m))
        except Exception as exc:  # noqa: BLE001
            j = ohpcheck.load(job_id)
            if j:
                j["state"], j["note"] = "stopped", f"{type(exc).__name__}: {exc}"
                ohpcheck.save(j)
            log_lookup(f"ohp:{job_id}", f"{type(exc).__name__}: {exc}")
        finally:
            with _ohp_lock:
                _ohp_threads.pop(job_id, None)
    threading.Thread(target=work, name=f"ohp-{job_id}", daemon=True).start()
    return redirect(url_for("ohp.page"), code=303)


@bp.post("/ohp/run", endpoint="run")
def ohp_run():
    return _ohp_run(re.sub(r"[^A-Za-z0-9_-]", "", request.form.get("job") or ""))


@bp.post("/ohp/stop", endpoint="stop")
def ohp_stop():
    with _ohp_lock:
        stop = _ohp_threads.get(re.sub(r"[^A-Za-z0-9_-]", "", request.form.get("job") or ""))
    if stop:
        stop.set()
    return redirect(url_for("ohp.page"), code=303)


@bp.get("/ohp/status", endpoint="status")
def ohp_status():
    import ohpcheck
    j = ohpcheck.load(re.sub(r"[^A-Za-z0-9_-]", "", request.args.get("job") or ""))
    if not j:
        return {"error": "no such check"}, 404
    with _ohp_lock:
        state = j["state"] if not (j["state"] == "running" and j["id"] not in _ohp_threads) else "stopped"
    return {"state": state, "done": sum(1 for r in j["rows"] if r.get("status")), "total": len(j["rows"]),
            "active": sum(1 for r in j["rows"] if r.get("status") == "active"), "note": j.get("note", "")}


@bp.get("/ohp/download", endpoint="download")
def ohp_download():
    import ohpcheck
    from flask import Response
    job_id = re.sub(r"[^A-Za-z0-9_-]", "", request.args.get("job") or "")
    j = ohpcheck.load(job_id)
    if not j:
        abort(404)
    data = ohpcheck.workbook(job_id)
    name = re.sub(r"[^A-Za-z0-9 _.-]", "", j.get("name") or "ohp-check").replace(".xlsx", "") or "ohp-check"
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name} - checked.xlsx"'})


@bp.post("/ohp/delete", endpoint="delete")
def ohp_delete():
    import ohpcheck
    job_id = re.sub(r"[^A-Za-z0-9_-]", "", request.form.get("job") or "")
    with _ohp_lock:
        stop = _ohp_threads.get(job_id)
    if stop:
        stop.set()
    ohpcheck.delete(job_id)
    return redirect(url_for("ohp.page"), code=303)
