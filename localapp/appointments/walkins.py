"""A walk-in sheet's five steps in Boostlingo, in order: create the appointment for the visit that has happened, put
the interpreter on it, mark it Completed, upload the signed sheet, add the Verified Signature tag.

Each step is one function of appointments/writes.py: one write, then the read that shows Boostlingo took it. run()
does them in order and stops at the first that does not read back. What has been done is kept in the job itself and
handed to `save` after every step, so whoever keeps the job (the page's work folder) can carry on later: a step
already done is not done twice, and above all a second appointment is never created for the same sheet.

A job is what walkin.plan() and the New appointment form's build worked out for one sheet (new_job). Nothing here
builds a payload or reads a sheet.

The second half is the work folder (settings.WALKIN_DIR): each sheet being entered has a folder with its file, a
picture of it for the page, and sheet.json (its boxes, HealthTrio's answer, its job). When a sheet's appointment is
finished the folder is deleted and one line stays in done.jsonl: number, day, account, file name, when. No patient.
"""

import re
import secrets
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path, PurePath

import pymupdf

from appointments import writes
from core.store import append_line, read_dict, read_lines, write_json, write_text
import settings
import walkin

STEPS = ("create", "interpreter", "completed", "upload", "tag")
STEP_NAMES = {"create": "Create", "interpreter": "Interpreter", "completed": "Completed", "upload": "Signature", "tag": "Tag"}
TAG = "Verified Signature"


def new_job(payload: dict, label: str, kind: str, start_at: str, interpreter_id: int, interpreter: str, original: str = "",
            service_name: str = "", fallback_name: str = "") -> dict:
    """The job for one sheet. payload: the create payload as the New appointment form builds it; label: how the page
    names the sheet; kind: "COA" or "MCHD" (the file's prefix); start_at: the visit's start as the sheet says it, in
    the appointment's own zone (2026-12-15T16:30:00), for the file's name; original: the sheet's own file name, for its
    ending; service_name and fallback_name: the service type it is created with and the one the rules name instead when
    the interpreter is not listed under the first ("" when there is none)."""
    return {"payload": payload, "label": label, "kind": kind, "start_at": start_at, "interpreter_id": int(interpreter_id),
            "interpreter": interpreter, "original": original, "account": payload.get("clientCompanyId"),
            "service_name": service_name, "fallback_name": fallback_name, "done": [], "said": {}}


def file_name(job: dict) -> str:
    """The name the sheet is uploaded under, once the appointment has its number."""
    start = datetime.fromisoformat(job["start_at"])
    number = str(job.get("number") or "")
    if number.isdigit():
        return walkin.form_file_name(job["kind"], start, number, job.get("original", ""))
    # a dry run's made-up number (DRY-3) is no appointment number: the name only shows what it would look like
    return f"{walkin.PREFIX[job['kind']]}_{start:%m.%d.%Y}_{start:%H.%M}&{number}{PurePath(job.get('original') or '').suffix.lower()}"


def _create(job: dict) -> dict:
    if job.get("id") is not None:          # created on an earlier run: only the check is made again
        res = writes.filed_as_past(job["id"])
    elif job.get("number"):                # created, but never read back (or created by hand and given here)
        res = writes.adopt(job["number"])
    elif job.get("unsure"):
        res = {"ok": False, "unsure": True, "error": "It is not known whether Boostlingo created this one. Look for it there: give its number here to "
                                                     "carry on with it, or say it is not there to create it."}
    else:
        res = writes.create_past(job["payload"], job["label"])
    for key in ("id", "number", "date", "boostlingo_url"):
        if res.get(key) not in (None, ""):
            job[key] = res[key]
    if res.get("unsure"):
        job["unsure"] = True
    return res


def _interpreter(job: dict) -> dict:
    res = writes.put_on(job["id"], job["interpreter_id"], job["interpreter"])
    if res.get("not_listed"):
        under = f" under {job['service_name']}" if job.get("service_name") else ""
        if job.get("fallback_name"):
            res["error"] = (f"{job['interpreter']} is not listed{under} for this appointment. Change its service type to {job['fallback_name']} in "
                            "Boostlingo, then continue: the list is read again.")
        else:
            res["error"] = f"{job['interpreter']} is not listed{under} for this appointment, so nobody was put on it. Look at it in Boostlingo."
    return res


def _upload(job: dict, sheet: bytes | None, content_type: str) -> dict:
    return writes.attach_signature(job["id"], file_name(job), sheet or b"", content_type)


def run(job: dict, sheet: bytes | None = None, content_type: str = "", save=None) -> dict:
    """Do the job's remaining steps in order and stop at the first that fails. `sheet` is the signed sheet's file, for
    the upload. Returns the job: "done" lists the steps that read back, "said" what each came to, "stopped" the step
    that failed and why (gone again once it passes), "finished" that all five are done."""
    save = save or (lambda _job: None)
    job.pop("stopped", None)
    for step in STEPS:
        if step in job["done"]:
            continue
        if step == "create":
            res = _create(job)
        elif step == "interpreter":
            res = _interpreter(job)
        elif step == "completed":
            res = writes.mark_completed(job["id"])
        elif step == "upload":
            res = _upload(job, sheet, content_type)
        else:
            res = writes.add_tag(job["id"], TAG, job.get("account"))
        if not res.get("ok"):
            job["stopped"] = {"step": step, "error": res.get("error") or "It did not work.", **({"not_listed": True} if res.get("not_listed") else {})}
            save(job)
            return job
        job["done"].append(step)
        job["said"][step] = res.get("said", "")
        if res.get("dry"):
            job["dry"] = True
        if res.get("file"):
            job["file"] = res["file"]
        save(job)
    job["finished"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save(job)
    return job


def found_it(job: dict, number: str) -> dict:
    """The scheduler found the appointment in Boostlingo after a create nobody could be sure of: carry on with it."""
    job["number"] = str(number).strip()
    job.pop("unsure", None)
    return job


def not_there(job: dict) -> dict:
    """The scheduler looked and the appointment is not in Boostlingo: the create may be tried again."""
    if job.get("id") is None and not job.get("number"):
        job.pop("unsure", None)
    return job


def kept_line(job: dict) -> dict:
    """What stays of a finished job once the sheet and the patient's details are deleted."""
    return {"number": job.get("number", ""), "date": job.get("date", ""), "account": job.get("account"), "kind": job.get("kind", ""),
            "file": job.get("file", ""), "finished": job.get("finished", ""), **({"dry": True} if job.get("dry") else {})}



# --- The work folder ----------------------------------------------------------------------------------------------

SHEET_ID = re.compile(r"[0-9a-f]{12}")
MAX_SHEET_BYTES = 30 * 1024 * 1024      # one file as it is added
MAX_PAGES = 40                          # of one PDF: each page becomes a sheet of its own
PICTURE_SIDE = 3000                     # the longer side of the picture the page shows, in pixels: sharp when zoomed in
KINDS = {b"%PDF-": ("application/pdf", ".pdf"), b"\xff\xd8\xff": ("image/jpeg", ".jpeg"), b"\x89PNG": ("image/png", ".png")}


_lock = threading.RLock()                # guards the work folder's files against this app's own other requests
DELETE_WAITS = (0.1, 0.2, 0.4, 0.8)     # seconds between tries when Windows is holding one of a sheet's files


class SheetError(Exception):
    """A file that can't be taken as a sheet, or a sheet that can't be deleted yet, in one sentence for the scheduler."""


def _folder(sheet_id: str) -> Path:
    if not SHEET_ID.fullmatch(str(sheet_id or "")):
        raise SheetError("That isn't one of the sheets here.")
    return settings.WALKIN_DIR / sheet_id


def _picture(pix: pymupdf.Pixmap) -> bytes:
    if pix.alpha or pix.colorspace is None or pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix) if not pix.alpha else pymupdf.Pixmap(pymupdf.csRGB, pymupdf.Pixmap(pix, 0))
    scale = min(1.0, PICTURE_SIDE / max(pix.width, pix.height))
    if scale < 1:
        pix = pymupdf.Pixmap(pix, round(pix.width * scale), round(pix.height * scale), None)
    return pix.tobytes("jpg", jpg_quality=85)


def _pieces(name: str, data: bytes) -> list[tuple[str, bytes, str, str, bytes]]:
    """A file as sheets: (name, the sheet's own file, content type, ending, picture). A PDF of several pages is split,
    so each appointment gets only its own page."""
    kind = next((v for magic, v in KINDS.items() if data.startswith(magic)), None)
    if not kind:
        raise SheetError(f"{name} isn't a PDF, JPEG or PNG.")
    try:
        if kind[1] != ".pdf":
            return [(name, data, kind[0], PurePath(name).suffix.lower() or kind[1], _picture(pymupdf.Pixmap(data)))]
        doc = pymupdf.open(stream=data, filetype="pdf")
        if doc.page_count > MAX_PAGES:
            raise SheetError(f"{name} has {doc.page_count} pages; add at most {MAX_PAGES} at a time.")
        out = []
        for n, page in enumerate(doc):
            zoom = PICTURE_SIDE / max(page.rect.width, page.rect.height, 1)
            picture = _picture(page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)))
            if doc.page_count == 1:
                out.append((name, data, kind[0], ".pdf", picture))
            else:
                one = pymupdf.open()
                one.insert_pdf(doc, from_page=n, to_page=n)
                out.append((f"{PurePath(name).stem} (page {n + 1}).pdf", one.tobytes(), kind[0], ".pdf", picture))
        return out
    except SheetError:
        raise
    except Exception as exc:  # noqa: BLE001  (whatever the file is, it can't be opened)
        raise SheetError(f"{name} couldn't be opened ({type(exc).__name__}).")


def add_sheets(name: str, data: bytes) -> list[dict]:
    """Keep a file as one sheet per page, each with empty boxes. Returns the new sheets."""
    if len(data) > MAX_SHEET_BYTES:
        raise SheetError(f"{name} is more than {MAX_SHEET_BYTES // (1024 * 1024)} MB.")
    added, first = [], time.time_ns()
    for n, (piece_name, piece, content_type, ending, picture) in enumerate(_pieces(name or "sheet", data)):
        sheet_id = secrets.token_hex(6)
        folder = _folder(sheet_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "file").write_bytes(piece)
        (folder / "picture.jpg").write_bytes(picture)
        sheet = {"id": sheet_id, "name": piece_name, "type": content_type, "ending": ending,
                 "added": datetime.now(timezone.utc).isoformat(timespec="seconds"), "order": first + n, "form": {}}
        write_json(folder / "sheet.json", sheet)
        added.append(sheet)
    return added


def sheet(sheet_id: str) -> dict | None:
    with _lock:
        found = read_dict(_folder(sheet_id) / "sheet.json")
    return found if found.get("id") == sheet_id else None


def sheets() -> list[dict]:
    """Every sheet being entered, the one added first at the top."""
    with _lock:
        if not settings.WALKIN_DIR.is_dir():
            return []
        found = [read_dict(f / "sheet.json") for f in settings.WALKIN_DIR.iterdir() if f.is_dir() and SHEET_ID.fullmatch(f.name)]
    return sorted((s for s in found if s.get("id")), key=lambda s: (s.get("order", 0), s["id"]))


def save_sheet(s: dict) -> None:
    """Keep the sheet. A job that already has its appointment is never lost to a save that does not know of it (the
    boxes saved a moment after Create was pressed): the job on file stays unless the sheet saved carries one too."""
    with _lock:
        path = _folder(s["id"]) / "sheet.json"
        on_file = read_dict(path).get("job") or {}
        if on_file.get("number") and not (s.get("job") or {}).get("number"):
            s["job"] = on_file
        write_json(path, s)


def note_created(sheet_id: str, job: dict) -> None:
    """Write down that this sheet's appointment exists, in a file that is only ever added to. Adding a line works
    even when Windows will not let sheet.json be replaced, so the number is never lost and the sheet is never created
    a second time. The line names the sheet, the appointment's id and number and the time: no patient."""
    with _lock:
        append_line(settings.WALKIN_DIR / "created.jsonl", {"sheet": sheet_id, "id": job.get("id"), "number": str(job.get("number") or ""),
                                                            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})


def created_as(sheet_id: str) -> dict:
    """The appointment written down for this sheet by note_created ({} when there is none)."""
    with _lock:
        return next((e for e in reversed(read_lines(settings.WALKIN_DIR / "created.jsonl")) if e.get("sheet") == sheet_id), {})


def sheet_file(sheet_id: str) -> bytes:
    try:
        with _lock:
            return (_folder(sheet_id) / "file").read_bytes()
    except OSError:
        return b""


def sheet_picture(sheet_id: str, side: int | None = None) -> bytes:
    """The sheet's picture (a JPEG; b"" when there is none). With `side`, no larger than that on its longer side."""
    try:
        with _lock:
            data = (_folder(sheet_id) / "picture.jpg").read_bytes()
    except OSError:
        return b""
    if side:
        pix = pymupdf.Pixmap(data)
        if max(pix.width, pix.height) > side:
            scale = side / max(pix.width, pix.height)
            return pymupdf.Pixmap(pix, round(pix.width * scale), round(pix.height * scale), None).tobytes("jpg", jpg_quality=85)
    return data


def remove_sheet(sheet_id: str) -> None:
    """Delete a sheet's folder: its file and picture first and its boxes last, so that a sheet Windows is still
    holding a file of stays in the list, whole, to be removed again. Raises SheetError when it could not all go."""
    folder = _folder(sheet_id)
    with _lock:
        for wait in (*DELETE_WAITS, None):
            try:
                for name in ("file", "picture.jpg", "sheet.tmp", "sheet.json"):
                    (folder / name).unlink(missing_ok=True)
                shutil.rmtree(folder)
                return
            except FileNotFoundError:
                return
            except OSError:
                if wait is None:
                    raise SheetError("Windows is holding one of the sheet's files, so it is not deleted yet. Remove it again in a moment.")
                time.sleep(wait)


def finish_sheet(s: dict) -> dict:
    """A sheet whose five steps are done: one line stays, and its folder goes, with the file and the patient's details.
    The line is written first; SheetError says the folder could not go yet."""
    line = kept_line(s.get("job") or {})
    with _lock:
        append_line(settings.WALKIN_DIR / "done.jsonl", line)
    remove_sheet(s["id"])
    return line


def kept_lines() -> list[dict]:
    """The lines of the sheets finished here, the latest first."""
    with _lock:
        return list(reversed(read_lines(settings.WALKIN_DIR / "done.jsonl")))


def forget_line(number: str) -> None:
    """Delete a finished sheet's line (the appointment in Boostlingo is not touched)."""
    import json
    with _lock:
        left = [line for line in read_lines(settings.WALKIN_DIR / "done.jsonl") if str(line.get("number")) != str(number)]
        write_text(settings.WALKIN_DIR / "done.jsonl", "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in left))
