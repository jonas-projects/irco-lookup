"""Read a table out of a screenshot or PDF of a spreadsheet (Epic's Interpreter Scheduling report and
similar grids), cell by cell, on this computer.

    result = scan([("report.pdf", pdf_bytes), ("shot.png", png_bytes)])

How it works:
- PDFs are rendered to images (the sample reports have no text layer: the letters are drawn shapes).
- The grid is found from the image itself: thin horizontal lines and changes of row background mark
  the rows; the header labels (the first band) give where each column starts.
- Every cell is cut out and read with Windows' built-in OCR (Windows.Media.Ocr), so nothing leaves
  this computer. Small text reads differently at different zooms, so each cell is read several ways
  and the readings vote; column rules (a time has a colon, brackets pair up) break ties. Cells where
  the readings disagree are marked "unsure" and keep the other readings to pick from.
- Text that wrapped inside a cell is put back together: a word cut off at the cell edge is joined
  without a space ("11/17/202" + "6"), an ordinary wrap gets a space, and a line break that came
  early (the next word would have fit) is kept as a line break.
- Known OCR slips are fixed per column (Medicaid ID letter/digit pattern, "]" read as "1", codes in
  capitals, O/0 and l/1 in numbers, "Hrn:" for "Hm:").

Nothing is saved; images are processed in memory and forgotten.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import difflib
import re
from dataclasses import dataclass, field

import numpy as np
import pymupdf

PDF_DPI = 200           # render scale for PDF pages; their text comes out about 16-19 px tall
PDF_TEXT_PX = 17        # small print is rendered larger until its headings are about this tall
PDF_MAX_DPI = 400
OCR_MAX_SIDE = 9000     # Windows' OCR refuses images over 10000 px on a side
MAX_PAGES = 30
PREVIEW_WIDTH = 1600    # width of the page images sent back for checking
SCREEN_TEXT_PX = 14     # height of a line of text in a 100% screenshot; zooms are relative to this


class ScanError(Exception):
    pass


class Squeezed(Exception):
    """The page's letters are much narrower than usual; read it again drawn wider by this factor."""


# --- Images -----------------------------------------------------------------------------------

@dataclass
class Page:
    source: str
    number: int          # 1-based page within the source
    rgb: np.ndarray      # h x w x 3 uint8
    pdf: object = None   # the PDF page it was drawn from, to draw it again (with its document, kept open)
    dpi: int = 0
    stretched: bool = False
    gray: np.ndarray = field(init=False)

    def __post_init__(self):
        self.gray = self.rgb.astype(np.float32).mean(axis=2)


def _pix_to_rgb(pix: pymupdf.Pixmap) -> np.ndarray:
    if pix.colorspace is None or pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.alpha:  # flatten transparency onto white
        alpha = a[:, :, 3:4].astype(np.float32) / 255
        return (a[:, :, :3] * alpha + 255 * (1 - alpha)).astype(np.uint8)
    return a[:, :, :3].copy()


def load_pages(name: str, data: bytes) -> list[Page]:
    try:
        if data[:5] == b"%PDF-":
            doc = pymupdf.open(stream=data, filetype="pdf")
            if doc.page_count > MAX_PAGES:
                raise ScanError(f"{name} has {doc.page_count} pages; at most {MAX_PAGES} are read at once.")
            return [_render(name, i + 1, (doc, p)) for i, p in enumerate(doc)]
        pix = pymupdf.Pixmap(data)
    except ScanError:
        raise
    except Exception as exc:
        raise ScanError(f"{name} isn't an image or PDF this can read ({exc}).")
    return [Page(name, 1, _pix_to_rgb(pix))]


def _render(name: str, number: int, pdf) -> Page:
    """A PDF page as an image. Pages with small print (a report shrunk to fit) are rendered again
    larger, so the text is about as tall as on a landscape page."""
    pdf_page = pdf[1]
    page = Page(name, number, _pix_to_rgb(pdf_page.get_pixmap(dpi=PDF_DPI)), pdf=pdf, dpi=PDF_DPI)
    try:
        bands, (left, right) = _bands(page)
        lines = ink_lines(page.gray, bands[0][0] + 2, bands[0][1] - 1, left + 3, right - 3)
        height = float(np.median([b - a for a, b in lines]))
    except (ScanError, ValueError):
        return page
    if height < PDF_TEXT_PX * 0.85:
        dpi = min(PDF_MAX_DPI, round(PDF_DPI * PDF_TEXT_PX / max(height, 1.0)))
        page = Page(name, number, _pix_to_rgb(pdf_page.get_pixmap(dpi=dpi)), pdf=pdf, dpi=dpi)
    return page


NORMAL_WIDTH = 0.5   # a heading letter's width over the height of the heading text, in Epic's font


def widen(page: Page, factor: float) -> Page:
    """The page drawn wider by factor: a landscape report printed onto a portrait page comes out
    squeezed sideways, with letters so narrow that slashes read as 1s."""
    if page.pdf is not None:
        zoom = page.dpi / 72
        pix = page.pdf[1].get_pixmap(matrix=pymupdf.Matrix(zoom * factor, zoom))
    else:
        h, w = page.gray.shape
        src = pymupdf.Pixmap(pymupdf.csRGB, w, h, np.ascontiguousarray(page.rgb).tobytes(), 0)
        pix = pymupdf.Pixmap(src, round(w * factor), h, None)
    out = Page(page.source, page.number, _pix_to_rgb(pix), pdf=page.pdf, dpi=page.dpi)
    out.stretched = True
    return out


def png_bytes(a: np.ndarray) -> bytes:
    a = np.ascontiguousarray(a, dtype=np.uint8)
    h, w = a.shape[:2]
    pix = pymupdf.Pixmap(pymupdf.csGRAY if a.ndim == 2 else pymupdf.csRGB, w, h, a.tobytes(), 0)
    return pix.tobytes("png")


def preview(page: Page) -> tuple[dict, float]:
    """The page as a data: URL for checking ({src, w, h}), and the factor from page pixels to preview pixels."""
    h, w = page.gray.shape
    scale = min(1.0, PREVIEW_WIDTH / w)
    pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, np.ascontiguousarray(page.rgb).tobytes(), 0)
    if scale < 1:
        pix = pymupdf.Pixmap(pix, round(w * scale), round(h * scale), None)
    return {"src": "data:image/png;base64," + base64.b64encode(pix.tobytes("png")).decode(), "w": pix.width, "h": pix.height}, scale


# --- Grid -------------------------------------------------------------------------------------

INK = 140   # gray below this is text


def _runs(mask) -> list[tuple[int, int]]:
    """[start, end) runs of True."""
    out, start = [], None
    for i, v in enumerate(mask):
        if v and start is None:
            start = i
        elif not v and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(mask)))
    return out


def find_rules(gray: np.ndarray) -> tuple[list[int], tuple[int, int]]:
    """Horizontal separators (y of each, top to bottom) and the table's x extent.

    A separator is a thin line darker than the rows just above and below it across most of the
    width, or a place where the row background changes (a shaded header or selected row)."""
    h, w = gray.shape
    hits = np.zeros(h, dtype=bool)
    left, right = w, 0
    for d in (2, 3):
        up = np.vstack([np.full((d, w), 255, np.float32), gray[:-d]])
        down = np.vstack([gray[d:], np.full((d, w), 255, np.float32)])
        darker = (np.maximum(up, down) - gray) > 10
        line_rows = darker.mean(axis=1) > 0.5
        hits |= line_rows
        for y in np.nonzero(line_rows)[0]:
            xs = np.nonzero(darker[y])[0]
            left, right = min(left, int(xs[0])), max(right, int(xs[-1]) + 1)
    bg = np.median(gray, axis=1)
    bg_up = np.concatenate([np.full(3, bg[0]), bg[:-3]])
    bg_down = np.concatenate([bg[3:], np.full(3, bg[-1])])
    hits |= np.abs(bg_up - bg_down) > 8
    if right <= left:
        left, right = 0, w
    merged: list[int] = []
    for a, b in _runs(hits):
        y = (a + b - 1) // 2
        if merged and y - merged[-1] < 4:
            merged[-1] = (merged[-1] + y) // 2
        else:
            merged.append(y)
    if len(merged) >= 2:
        # the table's outer border on the left and right: text starts just inside it
        span = gray[merged[0]:merged[-1]]
        for d in (2, 3):
            lft = np.hstack([np.full((span.shape[0], d), 255, np.float32), span[:, :-d]])
            rgt = np.hstack([span[:, d:], np.full((span.shape[0], d), 255, np.float32)])
            vertical = ((np.maximum(lft, rgt) - span) > 10).mean(axis=0) > 0.6
            for x in np.nonzero(vertical)[0]:
                if left <= x < left + 0.03 * (right - left):
                    left = max(left, int(x) + 2)
                elif right - 0.03 * (right - left) < x < right:
                    right = min(right, int(x) - 1)
    return merged, (left, right)


def ink_lines(gray: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> list[tuple[int, int]]:
    """Text lines (y runs that have ink) inside a box, in page coordinates."""
    if y1 <= y0 or x1 <= x0:
        return []
    rows = (gray[y0:y1, x0:x1] < INK).any(axis=1)
    return [(y0 + a, y0 + b) for a, b in _runs(rows) if b - a >= 2]


def _bands(page: Page) -> tuple[list[tuple[int, int]], tuple[int, int]]:
    """Bands between rules that hold the header and the rows: [(y0, y1), …], the first is the header."""
    gray = page.gray
    h, w = gray.shape
    rules, (left, right) = find_rules(gray)
    if not rules:
        raise ScanError("Couldn't find the table's lines. Is this a screenshot of a grid?")
    bounds = [0] + rules + [h]
    out = []
    for a, b in zip(bounds, bounds[1:]):
        if b - a <= 6:
            continue
        lines = ink_lines(gray, a + 2, b - 1, left + 3, right - 3)
        if lines:   # not small marks (a sort arrow over a heading)
            tallest = max(e - s for s, e in lines)
            lines = [(s, e) for s, e in lines if e - s >= max(5, 0.5 * tallest)]
        if not lines:
            continue
        if b <= rules[0] + 1:
            # above the table's first line: the header only when it sits right on that line
            # (a tightly cropped screenshot), not a report title floating above it
            if rules[0] - lines[-1][1] > 1.2 * (lines[-1][1] - lines[-1][0]):
                continue
        if not out and len(lines) >= 2:
            # the header with no line or shading under it: headings are one line of text, so a
            # clear gap after the first line of text is where the first row starts
            (s0, e0), (s1, _) = lines[0], lines[1]
            if s1 - e0 > 0.6 * (e0 - s0):
                cut = (e0 + s1) // 2
                out += [(a, cut), (cut, b)]
                continue
        out.append((a, b))
    if len(out) < 2:
        raise ScanError("Found the headings but no rows under them.")
    return out, (left, right)


# --- Column headings --------------------------------------------------------------------------

# Words seen in Epic's scheduling report headings; OCR'd headings are snapped to these.
HEADING_WORDS = ["Visit", "Date", "Time", "Tot", "Total", "Dept", "Type", "Appointment", "Appt", "MRN", "Patient",
                 "DOB", "Phone", "Pref", "Lang", "Language", "Notes", "Provider/Resource", "Benefit", "Plan",
                 "Medicaid", "ID", "Permanent", "Comments", "CSN", "Interp", "Interpreter", "Status", "Vendor", "Mode"]


def _fix_heading(text: str) -> str:
    out = []
    for word in text.split():
        star = word.startswith("*")
        core = word.lstrip("*")
        cut = bool(re.search(r"(\.+|…|_|-)$", core))
        core = re.sub(r"(\.+|…|_|-)+$", "", core)
        if core:
            # an exact or close match; a truncated word matches the start of a known one
            match = difflib.get_close_matches(core, HEADING_WORDS, n=1, cutoff=0.72)
            if not match and cut:
                match = [w[:len(core)] for w in HEADING_WORDS if difflib.SequenceMatcher(None, core.lower(), w[:len(core)].lower()).ratio() >= 0.75][:1]
            if match:
                core = match[0] if not cut or len(match[0]) == len(core) else match[0][:len(core)]
        out.append(("*" if star else "") + core + ("…" if cut else ""))
    return " ".join(out).strip() or "…"


# Whole headings seen in Epic's report. Small print leaves little space between headings, so
# "Provider/Resource Benefit Plan" is read as one; it's split where one of these ends.
HEADINGS = ["Visit Date", "Time", "Total Time", "Dept", "Type", "Appointment Type", "MRN", "Patient", "DOB", "Phone",
            "Pref Language", "Appt Notes", "Provider/Resource", "Benefit Plan", "Medicaid ID", "Permanent Comments",
            "Appt CSN", "Interp Status", "Interp Vendor", "Interpreter"]
_HEADING_WORDS_LOWER = [h.lower().split() for h in HEADINGS]


def _word_is(word: str, known: str) -> bool:
    w = re.sub(r"(\.+|…|_|-)+$", "", word.lstrip("*")).lower()
    cut = w != word.lstrip("*").lower()
    if not w:
        return False
    target = known[:len(w)] if cut else known
    return difflib.SequenceMatcher(None, w, target).ratio() >= 0.75


def _split_heading(group: list[dict]) -> list[list[dict]]:
    """Split a run of heading words where a whole known heading ends and the next word starts one."""
    out, start, i = [], 0, 0
    words = [g["text"] for g in group]
    while i < len(words):
        split = None
        for known in _HEADING_WORDS_LOWER:
            n = len(known)
            if i - start + 1 >= n and all(_word_is(words[start + k], known[k]) for k in range(n)) and i == start + n - 1:
                nxt = i + 1
                if nxt < len(words) and (words[nxt].startswith("*") or any(_word_is(words[nxt], k[0]) for k in _HEADING_WORDS_LOWER)):
                    split = nxt
        if split:
            out.append(group[start:split])
            start = split
        i += 1
    out.append(group[start:])
    return [g for g in out if g]


def _heading_likeness(raw: str) -> float:
    words = [re.sub(r"(\.+|…|_|-)+$", "", w.lstrip("*")) for w in raw.split()]
    words = [w for w in words if w]
    if not words:
        return 0.0
    score = 0.0
    for w in words:
        score += max(difflib.SequenceMatcher(None, w.lower(), k[:max(len(w), 1)].lower() if len(w) < len(k) else k.lower()).ratio()
                     for k in HEADING_WORDS)
    return score / len(words)


def columns_from_header(words: list[dict], left: int, right: int) -> list[dict]:
    """Group the header's words into labels; each label starts a column. Returns
    [{"label", "x0", "x1", "pad"}] in page pixels."""
    words = sorted((w for w in words if w["text"].strip()), key=lambda wd: wd["x"])
    if not words:
        raise ScanError("Couldn't read the column headings.")
    height = float(np.median([wd["h"] for wd in words]))
    groups: list[list[dict]] = []
    for wd in words:
        if groups:
            prev = groups[-1][-1]
            gap = wd["x"] - (prev["x"] + prev["w"])
            ends_label = bool(re.search(r"(\.\.|…)$", prev["text"]))
            if gap <= 0.8 * height and not ends_label:
                groups[-1].append(wd)
                continue
        groups.append([wd])
    groups = [part for g in groups for part in _split_heading(g)]
    cols = []
    for group in groups:
        if len(group) > 1 and len(group[0]["text"]) == 1 and group[0]["text"].isalpha():
            group = group[1:]      # the filter icon in front of a heading reads as a letter
        raw = " ".join(g["text"] for g in group)
        label = "…" if re.fullmatch(r"[.…_\-,' ]+", raw) else _fix_heading(raw)
        cols.append({"label": label, "raw": raw, "x0": round(group[0]["x"]), "x1": 0, "pad": 0, "h": height,
                     "end": group[-1]["x"] + group[-1]["w"]})
    return _place(cols, left, right, height)


def add_unread_headings(cols: list[dict], gray: np.ndarray, y0: int, y1: int, left: int, right: int) -> list[dict]:
    """Headings the OCR didn't read at all (a lone "…" over a narrow column) still start a column:
    any patch of ink in the header row that no read heading covers becomes one."""
    height = cols[0]["h"]
    band = gray[y0 + 2:y1 - 1, left:right] < INK
    runs = _runs(band.any(axis=0))
    groups: list[list[int]] = []
    for a, b in runs:
        if groups and a - groups[-1][1] <= 0.8 * height:
            groups[-1][1] = b
        else:
            groups.append([a, b])
    starts = [c["x0"] + c["pad"] for c in cols]
    found = [(c["x0"] + c["pad"], c["end"]) for c in cols]
    extra = []
    for a, b in groups:
        a, b = a + left, b + left
        if band[:, a - left:b - left].sum() < 3:
            continue
        if any(a < e + 2 and b > s - 2 for s, e in found):
            continue
        extra.append({"label": "…", "raw": "…", "x0": a, "x1": 0, "pad": 0, "h": height, "end": b})
    if not extra:
        return cols
    merged = sorted([{**c, "x0": s} for c, s in zip(cols, starts)] + extra, key=lambda c: c["x0"])
    return _place(merged, left, right, height)


def fit_columns_to_rows(cols: list[dict], gray: np.ndarray, y0: int, y1: int, char_w: float) -> list[dict]:
    """Move column edges that cut through the rows' text to the nearest blank gap between columns.

    Edges come from where the headings start; when a heading is only partly read ("Lan…" for
    "Pref Lan…") or a stray one is added, its edge can land inside the text of the cells. Text
    never crosses from one column to the next, so the real edge is in a blank gap."""
    blank = ~(gray[y0:y1] < INK).any(axis=0)
    # only gaps wider than the space between letters (rows that all say "Assigned" leave
    # thin blank stripes between its letters)
    wide = max(3, round(0.6 * char_w))
    gap = np.zeros_like(blank)
    for a, b in _runs(blank):
        if b - a >= wide:
            gap[a:b] = True
    blank = gap
    for i in range(1, len(cols)):
        x = cols[i]["x0"]
        if blank[x]:
            continue
        lo, hi = max(cols[i - 1]["x0"] + 1, round(x - 6 * char_w)), min(cols[i]["x1"] - 1, round(x + 3 * char_w))
        gaps = [g for g in range(lo, hi + 1) if blank[g]]
        if gaps:
            cols[i]["x0"] = cols[i - 1]["x1"] = min(gaps, key=lambda g: abs(g - x))
    # an edge that met another one, or a "…" column with nothing in it, goes
    out: list[dict] = []
    for c in cols:
        empty = blank[c["x0"]:c["x1"]].all()
        if out and (c["x0"] - out[-1]["x0"] < 2 or (c["label"] == "…" and empty)):
            if out[-1]["label"] == "…" and c["label"] != "…":
                c["x0"] = out[-1]["x0"]
                out[-1] = c
            else:
                out[-1]["x1"] = c["x1"]
            continue
        out.append(c)
    return out


def _place(cols: list[dict], left: int, right: int, height: float) -> list[dict]:
    """Column edges from where the headings start (x0 holds the heading's start on the way in)."""
    pad = max(2, round(height * 0.35))
    for i, c in enumerate(cols):
        c["pad"] = pad
        c["x0"] = left if i == 0 else c["x0"] - pad
    for i, c in enumerate(cols):
        c["x1"] = cols[i + 1]["x0"] if i + 1 < len(cols) else right
    return cols


# --- OCR --------------------------------------------------------------------------------------

class Reader:
    """Windows' OCR engine."""

    def __init__(self):
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.graphics.imaging import BitmapDecoder
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream
        except ImportError as exc:  # pragma: no cover - depends on the machine
            raise ScanError(f"Windows OCR isn't available ({exc}). Run: pip install -r requirements.txt")
        self._decoder, self._writer, self._stream = BitmapDecoder, DataWriter, InMemoryRandomAccessStream
        make = lambda: OcrEngine.try_create_from_language(Language("en-US")) or OcrEngine.try_create_from_user_profile_languages()
        # one engine reads one image at a time; a few of them read a cell's versions side by side
        self.engines = [make() for _ in range(len(VARIANTS) + len(SHADED_VARIANTS))]
        if self.engines[0] is None:
            raise ScanError("Windows OCR has no English language pack on this computer.")

    async def words(self, png: bytes, engine: int = 0) -> list[dict]:
        """Words with boxes, in the image's pixels."""
        stream = self._stream()
        writer = self._writer(stream)
        writer.write_bytes(png)
        await writer.store_async()
        await writer.flush_async()
        writer.detach_stream()
        stream.seek(0)
        bitmap = await (await self._decoder.create_async(stream)).get_software_bitmap_async()
        try:
            result = await self.engines[engine].recognize_async(bitmap)
        except OSError:   # an image it won't take (too large): no reading from this one
            return []
        out = []
        for line in result.lines:
            for wd in line.words:
                r = wd.bounding_rect
                out.append({"text": wd.text, "x": r.x, "y": r.y, "w": r.width, "h": r.height})
        return out


def _no_rules(crop: np.ndarray) -> np.ndarray:
    """Paint out table lines that run through a crop (they read as "1", "|" or ")")."""
    # Only near the crop's edges: in the middle, a row through bold text can be nearly all ink.
    crop = crop.copy()
    bg = float(np.median(crop))
    dark = crop < bg - 25
    edge = 5
    h, w = crop.shape
    if h >= 4:
        cols = np.nonzero(dark.mean(axis=0) > 0.8)[0]
        crop[:, [x for x in cols if x < edge or x >= w - edge]] = bg
    if w >= 4:
        rows = np.nonzero(dark.mean(axis=1) > 0.8)[0]
        crop[[y for y in rows if y < edge or y >= h - edge], :] = bg
    return crop


def _whiten(crop: np.ndarray) -> np.ndarray:
    """Black text on white: a shaded background goes to white."""
    bg = float(np.median(crop))
    dark = float(crop.min())
    if bg - dark < 40:
        return np.full_like(crop, 255)
    return np.clip((crop - dark) / max(1.0, (bg - 18) - dark) * 255, 0, 255)


def _zoom(a: np.ndarray, factor: float, smooth: bool) -> np.ndarray:
    a = np.ascontiguousarray(np.clip(a, 0, 255), dtype=np.uint8)
    if factor <= 1.05:
        return a
    if not smooth:
        k = max(2, round(factor))
        return np.repeat(np.repeat(a, k, axis=0), k, axis=1)
    h, w = a.shape
    pix = pymupdf.Pixmap(pymupdf.Pixmap(pymupdf.csGRAY, w, h, a.tobytes(), 0), round(w * factor), round(h * factor), None)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)


# (zoom relative to a 100% screenshot, smooth enlarging, whiten the background)
VARIANTS = [(2, False, False), (1, True, False), (2, True, False), (3, False, False), (3, True, False), (4, False, False)]
SHADED_VARIANTS = [(2, False, True), (3, True, True)]   # extra readings for shaded (selected/header) rows
MARGIN = 24


async def read_box(reader: Reader, gray: np.ndarray, x0: int, y0: int, x1: int, y1: int, text_px: float,
                   variants=None, lines=None, char_w: float = 7.0) -> list[list[dict]]:
    """Read one box several ways. Each reading is a list of words in page pixels.
    lines: the box's lines of text (page y runs), for also reading a wrapped cell unwrapped."""
    crop = _no_rules(gray[y0:y1, x0:x1].astype(np.float32))
    shaded = float(np.median(crop)) < 236
    base = SCREEN_TEXT_PX / max(text_px, 1.0)
    jobs = []
    for zoom, smooth, whiten in (variants or VARIANTS + (SHADED_VARIANTS if shaded else [])):
        src = _whiten(crop) if whiten else crop
        factor = max(1.0, min(zoom * base, OCR_MAX_SIDE / max(crop.shape)))
        big = _zoom(src, factor, smooth)
        factor = big.shape[1] / src.shape[1]
        framed = np.full((big.shape[0] + 2 * MARGIN, big.shape[1] + 2 * MARGIN), 255, dtype=np.uint8)
        framed[MARGIN:MARGIN + big.shape[0], MARGIN:MARGIN + big.shape[1]] = big
        jobs.append((png_bytes(framed), factor))
    results = await asyncio.gather(*(reader.words(png, i % len(reader.engines)) for i, (png, _) in enumerate(jobs)))
    out = []
    for words, (_, factor) in zip(results, jobs):
        out.append([{**wd, "x": x0 + (wd["x"] - MARGIN) / factor, "y": y0 + (wd["y"] - MARGIN) / factor,
                     "w": wd["w"] / factor, "h": wd["h"] / factor} for wd in words])
    if lines and variants is None:
        if len(lines) > 1:
            out += await _read_unwrapped(reader, crop, x0, y0, lines, text_px, char_w)
        if not any(out):
            # nothing read at all: Windows' OCR won't read a lone digit or two ("3" over "0" in a
            # narrow column), but does with a word in front of them
            out += await _read_unwrapped(reader, crop, x0, y0, lines, text_px, char_w, anchor=True)
    return out


UNWRAPPED_VARIANTS = [(2, False, False), (3, True, False), (3, False, False)]
ANCHOR_WORD = "Total"
_anchors: dict[int, np.ndarray] = {}


def _anchor(text_px: float) -> np.ndarray:
    """The word "Total" drawn in Helvetica about as tall as the page's text, trimmed to its ink."""
    size = max(6, round(text_px / 0.95))
    if size not in _anchors:
        doc = pymupdf.open()
        page = doc.new_page(width=size * 6, height=size * 2)
        page.insert_text((size * 0.3, size * 1.3), ANCHOR_WORD, fontsize=size, fontname="helv")
        pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csGRAY)
        a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).astype(np.float32)
        ys, xs = np.nonzero(a < INK)
        _anchors[size] = a[max(0, ys.min() - 2):ys.max() + 3, max(0, xs.min() - 2):xs.max() + 3]
    return _anchors[size]


async def _read_unwrapped(reader: Reader, crop: np.ndarray, x0: int, y0: int, lines: list[tuple[int, int]],
                          text_px: float, char_w: float, anchor: bool = False) -> list[list[dict]]:
    """Read a wrapped cell with its lines laid end to end on one line, so a letter or two that
    wrapped onto a line of its own is read with the text around it (alone, the OCR often drops it).
    Words are mapped back to where they are in the cell. With anchor, a known word goes first."""
    bg = float(np.median(crop))
    segs = []   # (image, row in crop, column in crop, baseline)
    for s, e in lines:
        r0, r1 = max(0, s - y0 - 2), min(crop.shape[0], e - y0 + 2)
        part = crop[r0:r1]
        inked = np.nonzero((part < INK).any(axis=0))[0]
        if not len(inked):
            continue
        c0, c1 = max(0, int(inked[0]) - 2), min(crop.shape[1], int(inked[-1]) + 3)
        part = part[:, c0:c1]
        counts = (part < INK).sum(axis=1)
        base = int(np.nonzero(counts >= 0.3 * counts.max())[0][-1])
        segs.append((part, r0, c0, base))
    if len(segs) < (1 if anchor else 2):
        return []
    if anchor:
        word = _anchor(text_px)
        counts = (word < INK).sum(axis=1)
        segs.insert(0, (word, None, 0, int(np.nonzero(counts >= 0.3 * counts.max())[0][-1])))
    above = max(b for _, _, _, b in segs)
    below = max(p.shape[0] - b for p, _, _, b in segs)
    gap = max(4, round(1.2 * char_w))   # about a space, so the OCR reads it as one line of text
    width = sum(p.shape[1] for p, *_ in segs) + gap * (len(segs) - 1)
    strip = np.full((above + below, width), bg, dtype=np.float32)
    places = []   # (x in strip, top in strip, width, row in crop, column in crop)
    x = 0
    for part, r0, c0, base in segs:
        top = above - base
        strip[top:top + part.shape[0], x:x + part.shape[1]] = part
        places.append((x, top, part.shape[1], r0, c0))
        x += part.shape[1] + gap
    base_zoom = SCREEN_TEXT_PX / max(text_px, 1.0)
    jobs = []
    for zoom, smooth, _ in UNWRAPPED_VARIANTS:
        big = _zoom(strip, max(1.0, min(zoom * base_zoom, OCR_MAX_SIDE / max(strip.shape))), smooth)
        factor = big.shape[1] / strip.shape[1]
        framed = np.full((big.shape[0] + 2 * MARGIN, big.shape[1] + 2 * MARGIN), 255, dtype=np.uint8)
        framed[MARGIN:MARGIN + big.shape[0], MARGIN:MARGIN + big.shape[1]] = big
        jobs.append((png_bytes(framed), factor))
    results = await asyncio.gather(*(reader.words(png, i % len(reader.engines)) for i, (png, _) in enumerate(jobs)))
    out = []
    for words, (_, factor) in zip(results, jobs):
        mapped = []
        for wd in words:
            sx, sy, sw = (wd["x"] - MARGIN) / factor, (wd["y"] - MARGIN) / factor, wd["w"] / factor
            # the stretch of each line this word covers; a word run across two lines is split
            parts = [(p, max(0.0, min(sx + sw, p[0] + p[2]) - max(sx, p[0]))) for p in places]
            parts = [(p, o) for p, o in parts if o > 0] or [(min(places, key=lambda p: abs(sx + sw / 2 - p[0] - p[2] / 2)), sw)]
            text, start = wd["text"], 0
            total = sum(o for _, o in parts)
            for k, (p, o) in enumerate(parts):
                px, top, pw, r0, c0 = p
                end = len(text) if k == len(parts) - 1 else start + round(len(text) * o / total)
                piece = text[start:end]
                start = end
                if not piece or r0 is None:   # nothing, or the anchor word
                    continue
                left_x = max(sx, px)
                mapped.append({**wd, "text": piece, "x": x0 + c0 + (left_x - px), "y": y0 + r0 + (sy - top),
                               "w": o, "h": wd["h"] / factor})
        out.append(mapped)
    return out


# --- Cell text --------------------------------------------------------------------------------

def _lines_of(words: list[dict]) -> list[list[dict]]:
    """Group words into visual lines by their vertical middle."""
    lines: list[list[dict]] = []
    for wd in sorted(words, key=lambda wd: wd["y"] + wd["h"] / 2):
        mid = wd["y"] + wd["h"] / 2
        if lines:
            last = lines[-1]
            lmid = float(np.mean([o["y"] + o["h"] / 2 for o in last]))
            lh = float(np.median([o["h"] for o in last]))
            if abs(mid - lmid) < 0.55 * max(lh, wd["h"]):
                last.append(wd)
                continue
        lines.append([wd])
    return [sorted(l, key=lambda wd: wd["x"]) for l in lines]


NUMBERISH = re.compile(r"^[\d/]+$")
# Short words that start a wrapped line on their own rather than finish a word cut at the cell edge.
SHORT_WORDS = {"a", "an", "and", "or", "to", "the", "of", "for", "in", "on", "at", "by", "is", "it", "if", "per",
               "no", "not", "has", "due", "new", "pt", "dr", "md", "y", "de", "la", "el", "con", "sin", "por"}


def line_width(line: list[dict]) -> float:
    return line[-1]["x"] + line[-1]["w"] - line[0]["x"]


def join_lines(lines: list[list[dict]], room: float, used: float, char_w: float) -> str:
    """Put a cell's wrapped lines back together (see the module docstring).

    room: the column's width for text, from its edges; used: the widest line of text seen in the
    column, which is how far text really goes before it wraps."""
    out, prev = "", None
    for line in lines:
        text = " ".join(wd["text"] for wd in line)
        if prev is None:
            out = text
        else:
            last, first = prev[-1], line[0]
            prev_width = line_width(prev)
            if NUMBERISH.match(last["text"]) and NUMBERISH.match(first["text"]) and len(prev) == 1:
                sep = ""                         # a number wrapped in a narrow column
            elif prev_width + 0.55 * char_w + first["w"] + 1.2 * char_w < max(room, used):
                sep = "\n"                       # the next word would have fit: a real line break
            elif len(last["text"]) > 1 and last["text"].endswith("-"):
                sep = ""                         # wrapped after a hyphen
            elif re.search(r"[,;:.)\]]$", last["text"]) or re.match(r"[\[(]", first["text"]) \
                    or (last["text"][-1:].islower() and first["text"][:1].isupper()):
                sep = " "                        # clearly two words
            elif len(prev) == 1 and len(re.sub(r"\W", "", first["text"])) <= 3 \
                    and first["text"].lower().strip(".,;:") not in SHORT_WORDS \
                    and prev_width + 1.5 * char_w > max(used, 0.9 * room):
                # a word too long for the cell is cut where the line is full: it fills its line
                # alone, and what's left over (a few letters) starts the next line
                sep = ""
            else:
                sep = " "
            out += sep + text
        prev = line
    return out


# --- Clean-ups --------------------------------------------------------------------------------

TO_DIGIT = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1", "i": "1", "!": "1",
                          "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2", "G": "6", "g": "9", "q": "9"})
TO_LETTER = str.maketrans({"0": "O", "1": "I", "5": "S", "8": "B", "2": "Z", "6": "G", "4": "A", "7": "T"})
MEDICAID_SHAPES = ("LLDDDLDL", "LLDDDDDL")   # e.g. KI401E3R, CV12985A
MEDICAID = re.compile(r"medicai", re.I)


def fix_medicaid(token: str) -> str:
    t = token.replace("IJ", "U").replace(" ", "")
    if len(t) != 8 or not t.isalnum():
        return token
    best = None
    for shape in MEDICAID_SHAPES:
        fixed, changes = [], 0
        for ch, kind in zip(t, shape):
            new = ch.translate(TO_DIGIT) if kind == "D" else ch.upper().translate(TO_LETTER)
            if (kind == "D" and not new.isdigit()) or (kind == "L" and not new.isalpha()):
                break
            changes += new != ch
            fixed.append(new)
        else:
            if best is None or changes < best[1]:
                best = ("".join(fixed), changes)
    return best[0] if best and best[1] <= 4 else token


def _fix_numberish(token: str) -> str:
    """O/0, l/1 and so on inside things that are mostly digits (dates, MRNs, phone numbers, CSNs)."""
    core = token.strip("[](),.;:")
    if len(core) < 4:      # "B12" is a vitamin, not 812
        return token
    digits = sum(c.isdigit() for c in core)
    seps = sum(c in "/-:." for c in core)
    if digits / len(core) >= 0.7 and digits + seps < len(core) <= digits + seps + 2:
        return token.replace(core, core.translate(TO_DIGIT))
    return token


def _fix_code_brackets(text: str) -> str:
    """The [id] after a code or name: "CS 1181" -> "CS [18]", "[603300131" -> "[60330013]"."""
    words = text.split(" ")
    if len(words) < 2:
        return text
    tok = words[-1]
    if re.fullmatch(r"\[\d+\]", tok):
        return text
    opened, closed = tok[:1] in "[({", tok[-1:] in "])}"
    body = tok[1 if opened else 0:len(tok) - (1 if closed else 0)]
    if not opened and body[:1] in ("1", "l", "I", "|") and (closed or body[-1:] in ("1", "l", "I", "J", "|")):
        body, opened = body[1:], True
    if opened and not closed and body[-1:] in ("1", "l", "I", "J", "|"):
        body, closed = body[:-1], True
    if opened and closed and body.isdigit():
        words[-1] = f"[{body}]"
    return " ".join(words)


def _time(text: str) -> str:
    m = re.fullmatch(r"([0-9OoIl]{1,2})\s?[:.;,•]?\s?([0-9OoIl]{2})\s*([AaPp])\.?\s*[MmN]\.?", text.strip())
    if not m:
        return text
    hh, mm = m.group(1).translate(TO_DIGIT), m.group(2).translate(TO_DIGIT)
    if not (1 <= int(hh) <= 12 and int(mm) < 60):
        return text
    return f"{int(hh)}:{mm} {m.group(3).upper()}M"


def _date(text: str) -> str:
    t = text.replace(" ", "")
    if len(t) == 10 and t[2] in "/1lI|" and t[5] in "/1lI|":   # slashes read as 1: "0611812021"
        t = t[:2] + "/" + t[3:5] + "/" + t[6:]
    m = re.fullmatch(r"([0-9OoIl]{1,2})/([0-9OoIl]{2})/([0-9OoIl]{4})", t)
    if m:
        return "/".join(g.translate(TO_DIGIT) for g in m.groups())
    return text


PHONE_PREFIX = {"hm": "Hm", "hrn": "Hm", "hr-n": "Hm", "hn": "Hm", "hrm": "Hm", "him": "Hm",
                "wk": "Wk", "wkl": "Wk", "wki": "Wk", "mob": "Mob", "cell": "Cell"}


def _is(label: str, *names: str) -> bool:
    low = label.lower().lstrip("*")
    return any(low.startswith(n) for n in names)


def tidy(label: str, text: str) -> str:
    """Fixes for one cell, by what its column holds."""
    text = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")).strip()
    if not text:
        return text
    lines = [" ".join(_fix_numberish(t) for t in line.split(" ")) for line in text.split("\n")]
    if _is(label, "phone"):
        fixed, split = [], []
        for line in lines:   # each number on its own line: "Hm: 503-… Wk: 503-…"
            split += re.split(r"\s+(?=[A-Za-z][A-Za-z\-]{0,4}[:;.,]?\s*\d{3}\W?\d{3}\W?\d{4})", line)
        for line in split:
            m = re.match(r"^([A-Za-z0-9\-]{1,5}?)\s*[:;.,]?\s*(?=\d{3}\W?\d{3}\W?\d{4})", line)
            if m and m.group(1):
                key = m.group(1).lower()
                name = PHONE_PREFIX.get(key) or ("Hm" if key.endswith("m") and len(key) <= 5 else
                                                 "Wk" if key.startswith("w") and len(key) <= 3 else None)
                if name:
                    line = name + ": " + line[m.end():]
            line = re.sub(r"(\d{3})\s?[-–.]?\s?(\d{3})\s?[-–.]\s?(\d{4})", r"\1-\2-\3", line)
            fixed.append(line)
        lines = fixed
    text = "\n".join(lines)
    if MEDICAID.search(label):
        text = " ".join(fix_medicaid(t) for t in [text.replace("\n", " ")]) if len(text.replace(" ", "").replace("IJ", "U")) == 8 \
            else " ".join(fix_medicaid(t) for t in text.split(" "))
    if _is(label, "type", "dept", "provider"):
        text = "\n".join(_fix_code_brackets(line) for line in text.split("\n"))
    elif not re.search(r"note|comment|permanen", label, re.I):
        # a small bracketed id outside the free-text columns: "IRCO 141" -> "IRCO [4]"
        last = text.split("\n")[-1].split(" ")[-1]
        if " " in text.split("\n")[-1] and re.fullmatch(r"[\[({1lI|]\d{1,2}[\])}1lIJ|]|\[\d+[1lIJ|]|[1lI|]\d+\]", last):
            text = text[: len(text) - len(last)] + _fix_code_brackets("x " + last)[2:]
    if _is(label, "type", "dept"):
        text = text.upper()
    if _is(label, "patient", "provider"):
        text = re.sub(r"(?<=[a-z])[;.](?= [A-Z])", ",", text)   # "Garcia; Ayleen" -> "Garcia, Ayleen"
    text = re.sub(r"\b0K\b", "OK", text)
    if _is(label, "time") or re.fullmatch(r"[0-9OoIl]{1,2}[:.;]?[0-9OoIl]{2}\s*[AaPp]\.?\s*[Mm]\.?", text):
        text = _time(text)
    if _is(label, "dob", "visit", "date") or re.fullmatch(r"[\dOoIl/ ]{8,12}", text):
        text = _date(text)
    # a closing bracket read as 1 at the end of an id anywhere: "[653591" -> "[65359]"
    text = re.sub(r"\[(\d{2,})[1lIJ|](?=\s|$)", r"[\1]", text)
    return text


def plausible(label: str, text: str) -> float:
    """How believable a reading is for its column, beyond how many readings agree."""
    score = 0.0
    if not text:
        return -3.0
    if text.count("[") != text.count("]") or text.count("(") != text.count(")"):
        score -= 1.5
    score -= 0.7 * len(re.findall(r"[„•`~¦«»¡¿]|''", text))
    if _is(label, "time"):
        score += 2 if re.fullmatch(r"\d{1,2}:\d{2} [AP]M", text) else -1
    if _is(label, "dob", "visit"):
        score += 2 if re.fullmatch(r"\d{2}/\d{2}/\d{4}", text) else -1
    if _is(label, "mrn"):
        score += 1 if re.fullmatch(r"\d{5,10}", text) else -1
    if MEDICAID.search(label):
        score += 1 if re.fullmatch(r"[A-Z]{2}\d{3}[A-Z]\d[A-Z]|[A-Z]{2}\d{5}[A-Z]|None", text) else -1
    if _is(label, "type", "dept"):
        score += 1 if re.search(r"\[\d+\]$", text) else 0
    return score


def choose(label: str, readings: list[tuple[str, int]], ink: int) -> tuple[str, bool, list[str]]:
    """The reading to use, whether the readings disagreed, and the other readings.
    readings: (text, how many lines it found); ink: how many lines of text the cell has."""
    counts = collections.Counter(t for t, _ in readings)
    lines = {}
    for t, n in readings:
        lines[t] = max(lines.get(t, 0), n)
    order = {}
    for i, (t, _) in enumerate(readings):
        order.setdefault(t, i)
    def score(t):   # agreement, believability, and not missing a line of the cell
        return counts[t] + 1.5 * plausible(label, t) - 5 * max(0, ink - lines[t])
    ranked = sorted(counts, key=lambda t: (-score(t), order[t]))
    best = ranked[0]
    nonempty = [t for t, _ in readings if t]
    disagree = len(set(nonempty)) > 1 and counts[best] < max(2, 0.5 * len(nonempty))
    # Outvoted only by readings that lost a wrapped line, and right for its column: not in doubt.
    if disagree and lines[best] >= ink and plausible(label, best) > 0 and counts[best] >= 2 \
            and all(lines[t] < ink for t in counts if t and t != best):
        disagree = False
    unsure = bool(nonempty) and (disagree or lines[best] < ink)
    return best, unsure, [t for t in ranked[1:] if t][:4]


def _same_id(a: str, b: str) -> bool:
    """b is the ID a was meant to be (letters and digits the OCR mixes up)."""
    a = re.sub(r"[I1l]J", "U", a.replace(" ", "")).upper()
    if len(a) != len(b):
        return False
    pairs = {frozenset(p) for p in ("0O", "1I", "1L", "5S", "8B", "2Z", "6G", "0D", "4A", "7T")}
    diffs = [(x, y) for x, y in zip(a, b) if x != y]
    return len(diffs) <= 4 and all(frozenset(d) in pairs for d in diffs)


def tidy_row(labels: list[str], cells: list[str]) -> list[str]:
    """Fixes across a row: the Medicaid ID quoted in the notes is the same ID."""
    ids = [c for lab, c in zip(labels, cells) if MEDICAID.search(lab) and re.fullmatch(r"[A-Z]{2}\d{3}[A-Z]\d[A-Z]|[A-Z]{2}\d{5}[A-Z]", c)]
    if not ids:
        return cells
    out = []
    for lab, c in zip(labels, cells):
        if not MEDICAID.search(lab):
            c = "\n".join(_swap_ids(line, ids) for line in c.split("\n"))
        out.append(c)
    return out


def _swap_ids(line: str, ids: list[str]) -> str:
    """Words (or two words run together) in a line that are a misread of one of the IDs."""
    runs = [m.span() for m in re.finditer(r"[A-Za-z0-9|]+", line)]
    swaps, i = [], 0
    while i < len(runs):
        for n in (2, 1):
            if i + n > len(runs) or (n == 2 and line[runs[i][1]:runs[i + 1][0]] != " "):
                continue
            a, b = runs[i][0], runs[i + n - 1][1]
            text = line[a:b].replace(" ", "")
            hit = next((x for x in ids if text.upper() == x or _same_id(text, x)), None)
            if hit:
                swaps.append((a, b, hit))
                i += n
                break
        else:
            i += 1
    for a, b, hit in reversed(swaps):
        line = line[:a] + hit + line[b:]
    return line


# --- Scan -------------------------------------------------------------------------------------

def _source_label(page: Page, many: bool) -> str:
    return page.source + (f" · page {page.number}" if many else "")


async def _scan_page(reader: Reader, page: Page, page_index: int, scale: float) -> dict:
    gray = page.gray
    bands, (left, right) = _bands(page)
    hy0, hy1 = bands[0]
    head_lines = ink_lines(gray, hy0 + 2, hy1 - 1, left + 3, right - 3)
    text_px = float(np.median([b - a for a, b in head_lines])) if head_lines else float(SCREEN_TEXT_PX)
    head_readings = await read_box(reader, gray, left, max(0, hy0), right, hy1, text_px,
                                   variants=[(2, False, True), (2, False, False), (3, True, True)])
    layouts = [columns_from_header(words, left, right) for words in head_readings if words]
    if not layouts:
        raise ScanError("Couldn't read the column headings.")
    pick = max(range(len(layouts)), key=lambda i: len(layouts[i]))
    header_words, cols = head_readings[pick], layouts[pick]
    for c in cols:   # the heading that reads most like a known one, among the readings that put a column here
        options = [o["raw"] for lay in layouts for o in lay if abs(o["x0"] - c["x0"]) <= c["h"]] or [c["raw"]]
        best = max(options, key=_heading_likeness)
        c["label"] = "…" if re.fullmatch(r"[.…_\-,' ]+", best) else _fix_heading(best)
    cols = add_unread_headings(cols, gray, hy0, hy1, left, right)
    char_w = float(np.median([wd["w"] / max(1, len(wd["text"])) for wd in header_words]))
    cols = fit_columns_to_rows(cols, gray, bands[1][0] + 2, bands[-1][1] - 1, char_w)
    labels = [c["label"] for c in cols]
    if not page.stretched and char_w / text_px < 0.8 * NORMAL_WIDTH:
        raise Squeezed(NORMAL_WIDTH * text_px / char_w)
    # Read every cell first; joining wrapped lines needs to know how wide the column's text gets.
    page_h = gray.shape[0]
    raw_rows = []   # [(y0, y1, [cell or None])]; cell = (readings as lines, ink line count)
    for y0, y1 in bands[1:]:
        if y1 - y0 < text_px:   # a sliver between two lines
            continue
        cells = []
        for c in cols:
            cx0, cx1 = c["x0"] + 1, c["x1"] - 1
            lines = ink_lines(gray, y0 + 2, y1 - 1, cx0, cx1)
            if not lines:
                cells.append(None)
                continue
            ly0, ly1 = max(y0 + 2, lines[0][0] - 4), min(y1 - 1, lines[-1][1] + 4)
            readings = await read_box(reader, gray, cx0, ly0, cx1, ly1, text_px, lines=lines, char_w=char_w)
            cells.append(([_lines_of(words) for words in readings], len(lines), (ly0, ly1)))
        if all(x is None for x in cells):
            continue
        if y1 >= page_h - 1 and cells[0] is None:
            continue   # under the table's last line with nothing in the first column: a page footer
        raw_rows.append((y0, y1, cells))

    used = []   # per column, the widest line of text (the median of a cell's readings)
    for i in range(len(cols)):
        widths = [float(np.median([max((line_width(l) for l in lines), default=0) for lines in cell[0]]))
                  for _, _, cells in raw_rows if (cell := cells[i])]
        used.append(max(widths, default=0.0))

    rows, unsure, alts, boxes = [], [], [], []
    for y0, y1, raw in raw_rows:
        cells, row_unsure, row_alts, row_boxes = [], [], [], []
        for i, (c, cell) in enumerate(zip(cols, raw)):
            by0, by1 = cell[2] if cell else (y0, y1)   # the cell's text, for showing it to check
            row_boxes.append([page_index] + [round(v * scale) for v in (c["x0"], by0, c["x1"], by1)])
            if cell is None:
                cells.append(""), row_unsure.append(False), row_alts.append([])
                continue
            readings, ink, _ = cell
            room = (c["x1"] - c["x0"]) - 2 * c["pad"]
            texts = [(tidy(c["label"], join_lines(lines, room, used[i], char_w)), len(lines)) for lines in readings]
            best, doubt, others = choose(c["label"], texts, ink)
            cells.append(best), row_unsure.append(doubt or not best), row_alts.append(others)
        rows.append(tidy_row(labels, cells)), unsure.append(row_unsure), alts.append(row_alts), boxes.append(row_boxes)
    tidy_columns(labels, rows)
    # A column that mostly holds one value ("IRCO [4]", "Assigned"): a doubtful cell that was also
    # read as that value takes it.
    for i in range(len(cols)):
        common = collections.Counter(r[i] for r in rows if r[i]).most_common(1)
        if not common or common[0][1] < max(3, 0.5 * len(rows)):
            continue
        value = common[0][0]
        if common[0][1] < 0.7 * len(rows):
            continue
        like = lambda t: difflib.SequenceMatcher(None, t, value).ratio() >= 0.6
        for r, row in enumerate(rows):
            if row[i] and row[i] != value and value.startswith(row[i] + " ") and re.search(r"\[\d+\]$", value):
                unsure[r][i] = True   # "IRCO" where the column says "IRCO [4]": the [id] wasn't read
            if unsure[r][i] and row[i] != value and (value in alts[r][i] or like(row[i]) or any(like(a) for a in alts[r][i])):
                alts[r][i] = [row[i]] + [a for a in alts[r][i] if a != value]
                row[i], unsure[r][i] = value, False
    for i, label in enumerate(labels):
        if MEDICAID.search(label):
            for r, row in enumerate(rows):
                other = other_medicaid(row[i])
                if other:
                    unsure[r][i] = True
                    alts[r][i] = [other] + [a for a in alts[r][i] if a != other]
        elif _is(label, "type", "dept", "provider", "benefit", "pref", "lan", "interp"):
            clean = collections.Counter(row[i] for r, row in enumerate(rows) if row[i] and not unsure[r][i])
            for r, row in enumerate(rows):
                if not unsure[r][i] or not row[i]:
                    continue
                near = [v for v in clean if v != row[i] and len(v) == len(row[i])
                        and sum(a != b for a, b in zip(v, row[i])) <= 2]
                if len(near) == 1:   # "PROPHIHYG [306]" when other rows read "PROPH/HYG [306]"
                    alts[r][i] = [row[i]] + [a for a in alts[r][i] if a != near[0]]
                    row[i], unsure[r][i] = near[0], False
    return {"headers": labels, "rows": rows, "unsure": unsure, "alts": alts, "boxes": boxes}


def other_medicaid(value: str) -> str:
    """The other reading of a Medicaid ID whose 6th character could be a letter or a digit
    ("WK801I2I" / "WK80112I"): both ID formats fit, and the OCR can't tell I from 1 there."""
    if not re.fullmatch(r"[A-Z]{2}\d{3}[A-Z0-9]\d[A-Z]", value):
        return ""
    ch = value[5]
    swap = ch.translate(TO_LETTER) if ch.isdigit() else ch.translate(TO_DIGIT)
    if swap == ch or swap.isdigit() == ch.isdigit() or swap not in "IO1025S8BZG":
        return ""
    if ch not in "IO1025S8BZG":
        return ""
    return value[:5] + swap + value[6:]


def tidy_columns(labels: list[str], rows: list[list[str]]) -> None:
    """Fixes by column: where most cells end in an [id], the rest do too ("IRCO 141" -> "IRCO [4]")."""
    for i in range(len(labels)):
        values = [r[i] for r in rows if r[i]]
        if not values or sum(bool(re.search(r"\[\d+\]$", v)) for v in values) < 0.4 * len(values):
            continue
        for r in rows:
            if r[i] and not re.search(r"\[\d+\]$", r[i]):
                lines = r[i].split("\n")
                lines[-1] = _fix_code_brackets(lines[-1])
                r[i] = "\n".join(lines)


def _same_headers(a: list[str], b: list[str]) -> bool:
    if len(a) != len(b):
        return False
    norm = lambda s: re.sub(r"[^a-z]", "", s.lower())[:4]
    return sum(norm(x) == norm(y) for x, y in zip(a, b)) >= 0.6 * len(a)


def scan(files: list[tuple[str, bytes]]) -> dict:
    """Read every table in the files. Consecutive pages whose columns match make one table.

    Returns {"tables": [{"headers", "rows", "unsure", "alts", "boxes", "sources"}],
             "previews": [{"src", "w", "h", "label"}], "problems": [str]}
    boxes are [preview index, x0, y0, x1, y1] in preview pixels: where each cell is, for checking."""
    pages: list[Page] = []
    for name, data in files:
        pages.extend(load_pages(name, data))
    if not pages:
        raise ScanError("Nothing to read.")
    reader = Reader()
    previews, tables, problems = [], [], []

    async def run():
        for i, page in enumerate(pages):
            image, scale = preview(page)
            label = _source_label(page, sum(p.source == page.source for p in pages) > 1)
            previews.append({**image, "label": label})
            try:
                try:
                    t = await _scan_page(reader, page, i, scale)
                except Squeezed as sq:
                    page = pages[i] = widen(page, min(1.8, sq.args[0]))
                    image, scale = preview(page)
                    previews[-1] = {**image, "label": label}
                    t = await _scan_page(reader, page, i, scale)
            except ScanError as exc:
                problems.append(f"{label}: {exc}")
                continue
            t["sources"] = [label]
            if tables and _same_headers(tables[-1]["headers"], t["headers"]):
                for key in ("rows", "unsure", "alts", "boxes", "sources"):
                    tables[-1][key] += t[key]
            else:
                tables.append(t)

    asyncio.run(run())
    if not tables and problems:
        raise ScanError(" ".join(problems))
    return {"tables": tables, "previews": previews, "problems": problems}
