"""Table from image: screenshots or PDFs of a spreadsheet read into cells on this computer (tablescan.py reads them)."""

import threading

from flask import Blueprint, render_template, request

import tablescan

bp = Blueprint("table", __name__)


TABLE_SCAN_MAX_BYTES = 60 * 1024 * 1024
scan_lock = threading.Lock()   # one scan at a time: it keeps every OCR engine busy


@bp.get("/table", endpoint="page")
def table_page():
    return render_template("table.html")


@bp.post("/table/scan", endpoint="scan")
def table_scan():
    """Read the table in the uploaded screenshots/PDFs. Files are processed in memory; nothing is kept."""
    if (request.content_length or 0) > TABLE_SCAN_MAX_BYTES:
        return {"error": "That's more than 60 MB; send fewer pages at a time."}, 413
    files = [(f.filename or "pasted image", f.read()) for f in request.files.getlist("files") if f]
    files = [(name, data) for name, data in files if data]
    if not files:
        return {"error": "No image or PDF came through."}, 400
    try:
        with scan_lock:
            return tablescan.scan(files)
    except tablescan.ScanError as exc:
        return {"error": str(exc)}, 422
