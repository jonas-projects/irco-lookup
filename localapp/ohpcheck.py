"""OHP check: a workbook of CareOregon member IDs in, their coverage from HealthTrio out.

The team sends a workbook with the member IDs in column A of its first sheet (a header such as "OHP #" on
top) and wants the answers on its second sheet under the headers Name, Start, End, Birth Date, Member ID,
Product, Code, Note. Each ID is looked up in HealthTrio the way the MCHD batch does (healthtrio.check_member),
in the background, a job at a time, with the progress kept on disk so a check of hundreds of IDs survives a
restart or a HealthTrio sign-out and carries on where it stopped.

    new_job(name, ids, asof, workbook_bytes) -> job id      the IDs to check, and the workbook to fill in
    run(job_id, client, stop)                               look up what isn't done yet (the thread's work)
    workbook(job_id) -> bytes                               the workbook with Sheet2 filled in

Jobs live in %USERPROFILE%\\.irco-tools\\ohp-check\\<job>.json next to the uploaded workbook; they hold member
IDs and names, so Delete on the page removes them when the check is done with.
"""

from __future__ import annotations

import io
import json
import os
import re
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path

HOME = Path(os.environ.get("IRCO_TOOLS_HOME") or Path.home() / ".irco-tools")   # where IRCO lookup keeps its files

FOLDER = HOME / "ohp-check"
HEADERS = ["Name", "Start", "End", "Birth Date", "Member ID", "Product", "Code", "Note"]   # Member ID as HealthTrio writes it (EN701G1H_BRG), Product the benefit plan, Code the bare id
MEMBER_ID = re.compile(r"^[A-Za-z0-9]{6,12}$")
_lock = threading.Lock()


def _path(job_id: str, ext: str):
    return FOLDER / f"{re.sub(r'[^A-Za-z0-9_-]', '', job_id)}.{ext}"


def load(job_id: str) -> dict | None:
    try:
        d = json.loads(_path(job_id, "json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def save(job: dict) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    tmp = _path(job["id"], "tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    tmp.replace(_path(job["id"], "json"))


def jobs() -> list[dict]:
    """Every job, newest first, without the rows."""
    out = []
    if FOLDER.exists():
        for p in FOLDER.glob("*.json"):
            j = load(p.stem)
            if j:
                out.append({k: v for k, v in j.items() if k != "rows"} | {"done": sum(1 for r in j["rows"] if r.get("status")),
                                                                       "active": sum(1 for r in j["rows"] if r.get("status") == "active")})
    return sorted(out, key=lambda j: j.get("created", ""), reverse=True)


def delete(job_id: str) -> None:
    for ext in ("json", "xlsx", "tmp"):
        try:
            _path(job_id, ext).unlink()
        except OSError:
            pass


def ids_from_workbook(data: bytes) -> list[str]:
    """Every value in column A of the first sheet, in order, blanks and a header row left out. A value that isn't
    a member ID stays in the list: the check marks it "Not a member ID" so the row isn't lost."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.worksheets[0]
    out = []
    for n, row in enumerate(ws.iter_rows(min_col=1, max_col=1, values_only=True)):
        v = " ".join(str(row[0] or "").split())
        if not v or (n == 0 and not MEMBER_ID.match(v)):
            continue
        out.append(v.upper() if MEMBER_ID.match(v) else v)
    return out


def ids_from_text(text: str) -> list[str]:
    return [t.upper() for t in re.split(r"[\s,;]+", text or "") if MEMBER_ID.match(t)]


def new_job(name: str, ids: list[str], asof: date, workbook_bytes: bytes | None) -> str:
    job_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    seen: set[str] = set()
    rows = []
    for i in ids:
        rows.append({"id": i, "status": "", "dup": i in seen})
        seen.add(i)
    job = {"id": job_id, "name": name or f"{len(ids)} member IDs", "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "asof": asof.isoformat(), "rows": rows, "state": "ready", "note": "", "has_workbook": bool(workbook_bytes)}
    FOLDER.mkdir(parents=True, exist_ok=True)
    if workbook_bytes:
        _path(job_id, "xlsx").write_bytes(workbook_bytes)
    save(job)
    return job_id


def run(job_id: str, client, stop: threading.Event, log=None) -> dict:
    """Look up every row without a status yet; a duplicate ID copies the first answer. Stops when HealthTrio wants a
    sign-in (state "paused", to continue from the page), on stop, or when done. Returns the job."""
    import healthtrio
    job = load(job_id)
    if not job:
        return {}
    job["state"], job["note"] = "running", ""
    save(job)
    answers: dict[str, dict] = {r["id"]: r for r in job["rows"] if r.get("status")}
    asof = date.fromisoformat(job["asof"])
    last_save = time.time()
    try:
        for r in job["rows"]:
            if stop.is_set():
                job["state"], job["note"] = "stopped", "Stopped from the page."
                break
            if r.get("status"):
                continue
            if r["id"] in answers:
                r.update({k: v for k, v in answers[r["id"]].items() if k != "dup"})
                r["note"] = "Listed more than once." + (f" {r['note']}" if r.get("note") else "")
                continue
            got = None
            for attempt in (1, 2):   # the tab may be mid-navigation (someone using HealthTrio): wait and try once more
                try:
                    got = client.check_member(r["id"], asof)
                    break
                except healthtrio.NotSignedIn as exc:
                    job["state"], job["note"] = "paused", f"HealthTrio wants a sign-in: {exc} Sign in, then Continue."
                    break
                except healthtrio.HealthTrioError as exc:
                    r.update({"status": "error", "note": str(exc)})
                    break
                except Exception as exc:  # noqa: BLE001  (a browser hiccup: once more after a pause, then the row is marked)
                    if attempt == 2:
                        r.update({"status": "error", "note": f"Couldn't look it up ({type(exc).__name__}); try again later."})
                    else:
                        time.sleep(5)
            if job["state"] == "paused":
                break
            if got is None:
                answers[r["id"]] = r
                continue
            shown = got.get("member_id") or got.get("row_member_id") or r["id"]   # the plan page's, which carries a plan suffix when HealthTrio adds one
            r.update({"status": got["status"], "name": got.get("name", ""), "start": got.get("start", ""), "end": got.get("end", ""),
                      "dob": got.get("dob", ""), "member_id": shown, "product": got.get("product", ""), "plan": got.get("plan", ""),
                      "code": re.sub(r"_.*$", "", shown),   # the member id without its plan suffix
                      "keyed": 2,
                      "note": {"active": "", "expired": "No eligibility" + (f" as of {asof:%m/%d/%Y}" if got.get("end") else ""),
                               "not found": "Not found in HealthTrio", "invalid": "Not a member ID (not looked up)"}.get(got["status"], got["status"])})
            extras = [o for o in got.get("others") or [] if o and "dental" not in o.lower()]   # a dental row sits beside nearly every plan
            if extras:
                r["note"] = (r["note"] + "; " if r["note"] else "") + "Also listed: " + ", ".join(extras)
            answers[r["id"]] = r
            if time.time() - last_save > 5:
                save(job)
                last_save = time.time()
        else:
            job["state"] = "done"
    finally:
        save(job)
    if log:
        log(f"{job['id']}: {job['state']}, {sum(1 for r in job['rows'] if r.get('status'))}/{len(job['rows'])} checked")
    return job


def _as_date(text: str):
    try:
        return datetime.strptime(text, "%m/%d/%Y") if text else None
    except ValueError:
        return None


def workbook(job_id: str) -> bytes:
    """The uploaded workbook with its second sheet filled in under the headers Name, Start, End, Birth Date, Member ID,
    Product (the benefit plan), Code, Note (written over whatever header row the sheet has, from the column where "Name"
    sits, else column A),
    or a fresh workbook with the IDs on Sheet1 and the answers on Sheet2 when the IDs were pasted."""
    import openpyxl
    from openpyxl.styles import Font
    job = load(job_id) or {}
    src = _path(job_id, "xlsx")
    if src.exists():
        wb = openpyxl.load_workbook(src)
    else:
        wb = openpyxl.Workbook()
        ws1 = wb.active
        ws1.title = "Sheet1"
        ws1.append(["OHP #"])
        for r in job.get("rows", []):
            ws1.append([r["id"]])
    ws = wb.worksheets[1] if len(wb.worksheets) > 1 else wb.create_sheet("Sheet2")
    # the headers as the team wrote them (Sheet2 starts them in column C), else our own in column A
    first_col, header_row = 1, 1
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 5)):
        for cell in row:
            if str(cell.value or "").strip().lower() == "name":
                first_col, header_row = cell.column, cell.row
                break
        else:
            continue
        break
    bold = ws.cell(header_row, first_col).font.bold if str(ws.cell(header_row, first_col).value or "").strip().lower() == "name" else True
    for i, h in enumerate(HEADERS):
        ws.cell(header_row, first_col + i, h).font = Font(bold=bool(bold))
    for n, r in enumerate(job.get("rows", []), start=header_row + 1):
        member = r.get("member_id") or r["id"]
        plan = r.get("plan") or ("" if MEMBER_ID.match(r.get("code") or "") else r.get("code") or "")   # rows checked before "plan" was kept hold it in code
        values = [r.get("name", ""), _as_date(r.get("start", "")), _as_date(r.get("end", "")), _as_date(r.get("dob", "")),
                  member, plan, re.sub(r"_.*$", "", member), r.get("note", "")]
        for i, v in enumerate(values):
            cell = ws.cell(n, first_col + i, v)
            if isinstance(v, datetime):
                cell.number_format = "mm/dd/yyyy"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
