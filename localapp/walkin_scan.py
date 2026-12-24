"""Reading the print on a walk-in sheet: the patient sticker a clinic puts on it, and where the sheet's own lines are.

A walk-in sheet (walkin.py) arrives as a phone photo of a form filled in by hand. Two things on it are print,
which Windows' own OCR reads on this computer (tablescan.Reader, the one Table from image uses):

- the patient sticker, the clinic's label: the patient's name, DOB and MR#, and on the larger kind the visit's date
  ("Appt:") and the Medicaid ID ("Sub#:"). read_sticker() turns it into the values walkin.plan() takes;
- the sheet's labels ("Location:", "Interpreter arrived at:"). find_labels() says where each one is, so a page can
  show the handwriting beside it next to the box it is typed into.

Handwriting is not read. A photo is read several times, at different sizes, and the sticker again enlarged: a value
the readings disagree on, or one that doesn't look like what it should be, is marked unsure for a person to check
(combine). On a poor copy the sheet's labels often can't be read at all; the sticker, printed by the clinic, usually
can. Nothing is stored, and nothing leaves this computer.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import difflib
import re
import struct
from datetime import date, datetime

import numpy as np
import pymupdf

from core.timefmt import DAY_TZ
import mchd
import tablescan
from tablescan import ScanError

SOURCE_SIDE = 3600                # a sheet is worked on at this size (its longest side, px): about a phone photo's own
PAGE_SIDES = (3600, 3200, 2400, 2000)   # ... and read whole at each of these sizes: what one misses another finds
STICKER_TEXT_PX = (30, 44)        # ... and its sticker again, enlarged until a line of it is this tall
TURNS = (90, 270, 180)            # a page nothing was read on is tried turned by these (degrees clockwise)

STICKER_FIELDS = ("first", "last", "dob", "mrn", "date", "medicaid")
# The sticker's own labels, as the OCR may write them ("D0B:", "MR#;"), each with whatever it ran into them
ANCHORS = {"dob": re.compile(r"^D[O0Q]B\b[:;.,]?(.*)$", re.I), "mrn": re.compile(r"^MR(?:[#N][:;.,]?|[:;.,])(.*)$", re.I),
           "date": re.compile(r"^Appt[:;.,](.*)$", re.I), "medicaid": re.compile(r"^Sub#?[:;.,](.*)$", re.I)}
NAME = re.compile(r"[A-Za-z][A-Za-z' -]*")
SLASHED_ZERO = str.maketrans({"Ø": "0", "ø": "0", "Θ": "0", "θ": "0"})     # how the OCR writes a zero with a stroke through it
DIGIT_IN_NAME = str.maketrans({"1": "l", "0": "o", "5": "s"})               # ... and a letter of a name it took for a digit


# --- Words on a page ------------------------------------------------------------------------------------
# A word is {"text", "x", "y", "w", "h"} in the pixels of the sheet's own image, as tablescan.Reader gives them.

def _mid(word: dict) -> float:
    return word["y"] + word["h"] / 2


def _letters(text) -> str:
    return re.sub(r"[^a-z]", "", str(text or "").lower())


def _like(word: dict, *names: str) -> bool:
    """Whether a word is one of these words, give or take a letter the OCR got wrong ("Dae" for "Date")."""
    got = _letters(word["text"])
    return any(got == n or (len(n) >= 4 and difflib.SequenceMatcher(None, got, n).ratio() >= (0.8 if len(n) < 6 else 0.7)) for n in names)


def after(words: list[dict], start: dict, max_gap: float = 2.5, limit: int = 8) -> list[dict]:
    """The words that carry on a line to the right of `start`: each time the nearest word further right whose middle
    is level with the one before it, so a line that slants across the photo is followed, until a gap wider than
    max_gap times the text's height."""
    line, last = [], start
    while len(line) < limit:
        end = last["x"] + last["w"]
        level = [w for w in words if w is not last and w["x"] >= end - 0.3 * last["h"] and w["x"] - end <= max_gap * last["h"]
                 and abs(_mid(w) - _mid(last)) <= 0.6 * max(last["h"], w["h"])]
        if not level:
            break
        last = min(level, key=lambda w: w["x"])
        line.append(last)
    return line


def _box(words: list[dict]) -> tuple[float, float, float, float] | None:
    if not words:
        return None
    return (min(w["x"] for w in words), min(w["y"] for w in words),
            max(w["x"] + w["w"] for w in words), max(w["y"] + w["h"] for w in words))


# --- The patient sticker ----------------------------------------------------------------------------------

def _digits(text: str) -> str:
    """A word that should be a number, with the letters the OCR reads digits as put right ("D0B: O7/3O/2O18")."""
    return str(text or "").strip("[](),.;:").translate(tablescan.TO_DIGIT)


def _day(text: str, today: date, earliest: int) -> tuple[str, bool]:
    """(MM/DD/YYYY, whether it is a real day between the year `earliest` and today) for a date as the sticker prints it."""
    t = _digits(text).replace(" ", "")
    if re.fullmatch(r"\d{10}", t) and t[2] == "1" and t[5] == "1":      # both slashes read as 1: "0713012018"
        t = f"{t[:2]}/{t[3:5]}/{t[6:]}"
    m = re.fullmatch(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})", t)
    if not m:
        return "", False
    month, day, year = (int(g) for g in m.groups())
    try:
        when = date(year, month, day)
    except ValueError:
        return f"{month:02d}/{day:02d}/{year}", False
    return f"{when:%m/%d/%Y}", earliest <= year and when <= today


def _name(text: str, comma_expected: bool) -> tuple[str, str, bool]:
    """(first, last, whether it reads like a name) from the sticker's name line: "Last, First" on the larger sticker,
    "First Last" on the smaller. A name in capitals is given in ordinary case."""
    text = " ".join(str(text or "").replace(" ,", ",").translate(DIGIT_IN_NAME).split())
    if text.isupper():
        text = text.title()
    if "," in text:
        last, _, first = (part.strip() for part in text.partition(","))
        sure = True
    else:
        first, _, last = text.partition(" ")
        sure = not comma_expected
    ok = bool(first and last and NAME.fullmatch(first) and NAME.fullmatch(last))
    return first, last, ok and sure


def read_sticker(words: list[dict], today: date | None = None) -> dict[str, dict]:
    """What a patient sticker among these words says: {field: {"value", "ok", "words"}} for first, last, dob, mrn,
    date (of the visit) and medicaid, each as walkin.plan takes it. "ok" is whether the value looks like what it
    should be (a real birth date, seven digits, a Medicaid ID's shape and no other way to read it); "words" are the
    words it was read from. {} when there is no sticker: it is found by its "DOB:" with a date after it."""
    today = today or datetime.now(DAY_TZ).date()

    def value_after(anchor: dict, attached: str) -> list[dict]:
        """The words holding an anchor's value: what ran into the anchor itself, else the words after it."""
        return [anchor] if attached.strip(" :;.,") else [w for w in after(words, anchor, limit=3) if w["text"].strip(" :;.,#")]

    def found(key: str) -> list[tuple[dict, list[dict], str]]:
        out = []
        for w in words:
            m = ANCHORS[key].match(w["text"].strip())
            if m:
                values = value_after(w, m.group(1))
                out.append((w, values, m.group(1) if values and values[0] is w else (values[0]["text"] if values else "")))
        return out

    births = [(w, vals, _day(text, today, 1900)) for w, vals, text in found("dob")]
    births = [b for b in births if b[2][0]]
    if not births:
        return {}
    anchor, dob_words, (dob, dob_ok) = min(births, key=lambda b: b[0]["y"])
    h = anchor["h"]

    def on_sticker(w: dict) -> bool:      # another of its lines: the DOB line or one of the five under it, not far to either side
        return -1.0 * h <= _mid(w) - _mid(anchor) <= 12 * h and -3 * h <= w["x"] - anchor["x"] <= 24 * h

    out = {"dob": {"value": dob, "ok": dob_ok, "words": [anchor, *dob_words]}}
    for key in ("mrn", "date", "medicaid"):
        hits = [(w, vals, text) for w, vals, text in found(key) if on_sticker(w) and text]
        if not hits:
            continue
        w, vals, text = hits[0]
        if key == "mrn":
            value = re.sub(r"\D", "", _digits(text))
            ok = bool(re.fullmatch(r"\d{7}", value))
        elif key == "date":
            value, ok = _day(text, today, today.year - 2)
        else:
            value = tablescan.fix_medicaid(re.sub(r"[^A-Za-z0-9]", "", text.translate(SLASHED_ZERO)).upper())
            ok = bool(mchd.MEDICAID.match(value)) and not tablescan.other_medicaid(value)
        if value:
            out[key] = {"value": value, "ok": ok, "words": [w, *vals]}

    # The name is the line above the DOB line, starting where that line starts.
    above = [w for w in words if 0.7 * h <= _mid(anchor) - _mid(w) <= 2.6 * h and abs(w["x"] - anchor["x"]) <= 2.5 * h
             and not any(a.match(w["text"].strip()) for a in ANCHORS.values())]
    if above:
        start = min(above, key=lambda w: (abs(w["x"] - anchor["x"]), _mid(anchor) - _mid(w)))
        line = [start, *after(words, start, max_gap=1.8)]
        first, last, ok = _name(" ".join(w["text"] for w in line), comma_expected=len(out) > 2)
        if first or last:
            out["first"] = {"value": first, "ok": ok and bool(first), "words": line}
            out["last"] = {"value": last, "ok": ok and bool(last), "words": line}
    return out


def _same(value: str) -> str:
    return " ".join(str(value or "").split()).casefold()


def combine(readings: list[dict[str, dict]]) -> dict[str, dict]:
    """One answer per field from several readings of one sticker (read_sticker): {field: {"value", "unsure", "alts",
    "words"}}. The value is the one most readings gave, among those that look like what they should be when any does.
    It is unsure when a reading gave something else, when only one reading of several found it at all, or when it
    doesn't look right; "alts" are the other readings, and for a Medicaid ID whose sixth character could be a letter
    or a digit, the other way to read it."""
    out = {}
    for field in STICKER_FIELDS:
        got = [r[field] for r in readings if r.get(field) and r[field]["value"]]
        if not got:
            continue
        counts = collections.Counter(_same(g["value"]) for g in got)
        top = max(counts, key=lambda v: (any(g["ok"] for g in got if _same(g["value"]) == v), counts[v]))
        best = next(g for g in got if _same(g["value"]) == top)
        alts = list(dict.fromkeys(g["value"] for g in got if _same(g["value"]) != top))
        if field == "medicaid" and tablescan.other_medicaid(best["value"]):
            alts.append(tablescan.other_medicaid(best["value"]))
        agreed = len(counts) == 1 and counts[top] >= min(2, len(readings))
        out[field] = {"value": best["value"], "unsure": not (agreed and best["ok"]), "alts": list(dict.fromkeys(alts))[:4], "words": best["words"]}
    return out


# --- The sheet's own lines --------------------------------------------------------------------------------
# Each line of the sheet a person fills in, by a word of its label that no other label has. A one-word label counts
# only with its colon ("Subject:"), since the sheet's opening sentence has the words too ("is subject to approval").

def find_labels(words: list[dict]) -> dict[str, dict]:
    """Where the sheet's labels are among these words: {line: {"label": (x0, y0, x1, y1), "h": the label's text
    height}} for subject, interpreter, account, requester, language, date, duration, clinic (the Location line),
    consumer, dob, mrn, start ("Interpreter arrived at"), end ("Appointment ended at"), total ("Total time Onsite")
    and signature ("Requester Signature"). Only the labels the OCR could read are there."""
    found: dict[str, dict] = {}

    def put(key: str, label: list[dict]) -> None:
        box = _box(label)
        if key not in found or box[1] < found[key]["label"][1]:
            found[key] = {"label": box, "h": float(np.median([w["h"] for w in label]))}

    def colon(word: dict, rest: list[dict]) -> bool:
        return word["text"].rstrip().endswith(":") or bool(rest and rest[0]["text"].strip() == ":")

    for w in words:
        rest = after(words, w, max_gap=1.2, limit=3)
        nxt = rest[0] if rest else None
        to_colon = []                       # the label's words up to the one that ends it
        for r in rest:
            to_colon.append(r)
            if r["text"].rstrip().endswith(":"):
                break
        if _like(w, "arrived"):
            put("start", [w, *to_colon[:1]])
        elif _like(w, "ended"):
            put("end", [w, *to_colon[:1]])
        elif _like(w, "onsite"):
            put("total", [w])
        elif _like(w, "birth"):
            put("dob", [w])
        elif "mrn" in _letters(w["text"]) and not ANCHORS["mrn"].match(w["text"].strip()):
            put("mrn", [w])
        elif _like(w, "consumer"):
            ends = w["text"].rstrip().endswith(":")
            follows = _letters(nxt["text"]) if nxt and not ends else ""
            if follows in ("id", "d", "ld"):                                    # "Consumer ID:" on the shorter sheet
                put("mrn", [w, nxt])
            elif not (follows.startswith("dat") or "mrn" in follows):          # not "Consumer Date of Birth:" or "Consumer ID/MRN:"
                put("consumer", [w])
        elif _like(w, "interpreter") and colon(w, rest):
            put("interpreter", [w])
        elif _like(w, "account") and nxt and _like(nxt, "name"):
            put("account", [w, nxt])
        elif _like(w, "requester") and nxt and _like(nxt, "name") and not _like(nxt, "print"):
            put("requester", [w, nxt])
        elif _like(w, "requester") and nxt and _like(nxt, "signature"):
            put("signature", [w, nxt])
        elif _like(w, "date") and any(_like(r, "time") for r in rest[:2]):
            put("date", [w, *rest[:next(i for i, r in enumerate(rest[:2]) if _like(r, "time")) + 1]])
        else:
            for key, name in (("subject", "subject"), ("language", "language"), ("duration", "duration"), ("clinic", "location")):
                if _like(w, name) and w["text"].rstrip().endswith(":"):
                    put(key, [w])
    return found


def regions(labels: dict[str, dict], words: list[dict], width: float, height: float) -> dict[str, tuple[float, float, float, float]]:
    """Where the handwriting for each found label is: to the right of the label, up to the next label on its row (the
    sheet has two columns at the top) or about as far as the sheet's answer lines run. The signature's place is the
    space above its label. (x0, y0, x1, y1) in the words' pixels, inside the page."""
    starts = [w for w in words if _like(w, "account", "requester", "notes")]      # where a label of the right-hand column begins
    out = {}
    for key, found in labels.items():
        x0, y0, x1, y1 = found["label"]
        h = found["h"]
        if key == "signature":
            box = (x0 - h, y0 - 9 * h, x0 + 27 * h, y1 + 0.5 * h)
        else:
            reach = x0 + (27 if key in ("account", "requester") else 36) * h
            nearer = [w["x"] for w in starts if w["x"] > x1 + 2 * h and abs(_mid(w) - (y0 + y1) / 2) <= 1.2 * h]
            box = (x1 + 0.3 * h, y0 - 1.4 * h, min([reach, *(n - 0.5 * h for n in nearer)]), y1 + 0.8 * h)
        box = (max(0.0, box[0]), max(0.0, box[1]), min(float(width), box[2]), min(float(height), box[3]))
        if box[2] - box[0] > 2 * h and box[3] > box[1]:
            out[key] = box
    return out


# --- A sheet's image ---------------------------------------------------------------------------------------

def _rgb(pix: pymupdf.Pixmap) -> np.ndarray:
    if pix.colorspace is None or pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.alpha:      # a see-through picture is laid on white
        alpha = a[:, :, 3:4].astype(np.float32) / 255
        return (a[:, :, :3] * alpha + 255 * (1 - alpha)).astype(np.uint8)
    return a[:, :, :3].copy()


def _scaled(rgb: np.ndarray, factor: float) -> np.ndarray:
    if abs(factor - 1) < 0.02:
        return rgb
    h, w = rgb.shape[:2]
    source = pymupdf.Pixmap(pymupdf.csRGB, w, h, np.ascontiguousarray(rgb).tobytes(), 0)
    pix = pymupdf.Pixmap(source, max(1, round(w * factor)), max(1, round(h * factor)), None)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()


def _bmp(rgb: np.ndarray) -> bytes:
    """The image as an uncompressed BMP for the OCR to open. Packing a phone photo as a PNG takes longer than
    reading it; this takes next to nothing."""
    h, w = rgb.shape[:2]
    row = (w * 3 + 3) & ~3      # each row is filled out to a multiple of four bytes
    body = np.zeros((h, row), dtype=np.uint8)
    body[:, :w * 3] = rgb[:, :, ::-1].reshape(h, w * 3)      # blue, green, red; a negative height says the rows run top to bottom
    return (b"BM" + struct.pack("<IHHI", 54 + row * h, 0, 0, 54)
            + struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 24, 0, row * h, 2835, 2835, 0, 0) + body.tobytes())


def _preview(rgb: np.ndarray) -> tuple[dict, float]:
    """The sheet as a data: URL to look at ({src, w, h}), and the factor from its own pixels to the preview's. A
    photo, so a JPEG: a PNG of one is ten times the size."""
    scale = min(1.0, tablescan.PREVIEW_WIDTH / rgb.shape[1])
    small = _scaled(rgb, scale)
    h, w = small.shape[:2]
    jpg = pymupdf.Pixmap(pymupdf.csRGB, w, h, np.ascontiguousarray(small).tobytes(), 0).tobytes("jpg", jpg_quality=85)
    return {"src": "data:image/jpeg;base64," + base64.b64encode(jpg).decode(), "w": w, "h": h}, w / rgb.shape[1]


def load_sheets(name: str, data: bytes) -> list[np.ndarray]:
    """Each page of a PDF, or the one picture, as an RGB image whose longest side is at most SOURCE_SIDE."""
    try:
        if data[:5] == b"%PDF-":
            doc = pymupdf.open(stream=data, filetype="pdf")
            if doc.page_count > tablescan.MAX_PAGES:
                raise ScanError(f"{name} has {doc.page_count} pages; at most {tablescan.MAX_PAGES} are read at once.")
            return [_rgb(p.get_pixmap(matrix=pymupdf.Matrix(*[SOURCE_SIDE / max(p.rect.width, p.rect.height)] * 2))) for p in doc]
        rgb = _rgb(pymupdf.Pixmap(data))
    except ScanError:
        raise
    except Exception as exc:  # noqa: BLE001  (whatever the file is, it isn't one of ours)
        raise ScanError(f"{name} isn't an image or PDF this can read ({exc}).")
    return [_scaled(rgb, min(1.0, SOURCE_SIDE / max(rgb.shape[:2])))]


async def _read(reader, rgb: np.ndarray, factor: float, origin: tuple[float, float] = (0.0, 0.0), engine: int = 0) -> list[dict]:
    """The words on an image read at `factor` times its size, placed back in the sheet's own pixels (`origin` is where
    a cut-out piece sits on the sheet)."""
    words = await reader.words(_bmp(_scaled(rgb, factor)), engine)
    return [{"text": w["text"], "x": origin[0] + w["x"] / factor, "y": origin[1] + w["y"] / factor, "w": w["w"] / factor, "h": w["h"] / factor}
            for w in words]


async def _read_sheet(reader, rgb: np.ndarray, today: date) -> dict:
    """One sheet's sticker values and label places, in the image's own pixels, and how far it had to be turned."""
    side = max(rgb.shape[:2])
    # each size once: a picture smaller than a size is read as it is, and then once more enlarged for a second opinion
    factors = list(dict.fromkeys(min(1.0, size / side) for size in PAGE_SIDES))
    factors += [1.5] if len(factors) == 1 else []

    def found(words: list[dict]) -> int:      # how much of a sheet is in a reading: a sticker's fields and the labels
        return len(read_sticker(words, today)) + len(find_labels(words))

    async def read_whole(image: np.ndarray, at: list[float]) -> list[list[dict]]:
        return list(await asyncio.gather(*(_read(reader, image, f, engine=i) for i, f in enumerate(at))))

    turned = 0
    reads = await read_whole(rgb, factors)
    if sum(found(r) for r in reads) < 3:      # next to nothing: the photo may be on its side or upside down
        for turn in TURNS:
            image = np.ascontiguousarray(np.rot90(rgb, k=(360 - turn) // 90))
            if found((await read_whole(image, factors[:1]))[0]) >= 4:
                turned, rgb, reads = turn, image, await read_whole(image, factors)
                break
    height, width = rgb.shape[:2]

    stickers = [s for s in (read_sticker(r, today) for r in reads) if s]
    if stickers:      # read it again, cut out and enlarged
        best = max(stickers, key=len)
        x0, y0, x1, y1 = _box([w for f in best.values() for w in f["words"]])
        line = float(np.median([w["h"] for f in best.values() for w in f["words"]]))
        cx0, cy0 = max(0, int(x0 - 2 * line)), max(0, int(y0 - 2 * line))
        piece = rgb[cy0:min(height, int(y1 + 2 * line)), cx0:min(width, int(x1 + 6 * line))]
        closer = await asyncio.gather(*(_read(reader, piece, px / max(line, 1.0), (cx0, cy0), engine=i) for i, px in enumerate(STICKER_TEXT_PX)))
        stickers += [s for s in (read_sticker(words, today) for words in closer) if s]
    values = combine(stickers) if stickers else {}

    labels: dict[str, dict] = {}
    for words in reads:      # a label any reading found; the first reading that found it places it
        for key, found in find_labels(words).items():
            labels.setdefault(key, found)
    words = max(reads, key=len)
    return {"values": {f: {"value": v["value"], "unsure": v["unsure"], "alts": v["alts"], "box": _box(v["words"])} for f, v in values.items()},
            "regions": regions(labels, words, width, height), "turned": turned, "rgb": rgb}


def scan(name: str, data: bytes, today: date | None = None) -> dict:
    """Read the print on a file of walk-in sheets (a PDF's pages, or one picture): one sheet per page.

    Returns {"previews": [{"src", "w", "h", "label"}], "sheets": [{"page", "sticker", "values", "regions", "turned"}]}.
    values: {field: {"value", "unsure", "alts", "box"}} for what the patient sticker says (first, last, dob, mrn, date,
    medicaid), as walkin.plan takes them; none without a sticker. regions: {line: box} for the handwriting beside each
    label that could be read (see find_labels). A box is [preview index, x0, y0, x1, y1] in preview pixels, as Table
    from image gives them. turned: the degrees clockwise the page was turned to read it (its preview is turned too)."""
    today = today or datetime.now(DAY_TZ).date()
    images = load_sheets(name, data)
    reader = tablescan.Reader()

    async def run():
        return [await _read_sheet(reader, rgb, today) for rgb in images]

    previews, sheets = [], []
    for i, sheet in enumerate(asyncio.run(run())):
        image, scale = _preview(sheet["rgb"])
        previews.append({**image, "label": name if len(images) == 1 else f"{name}, page {i + 1}"})

        def box(b, i=i, scale=scale):
            return [i, *(round(v * scale) for v in b)] if b else None
        sheets.append({"page": i, "sticker": bool(sheet["values"]), "turned": sheet["turned"],
                       "values": {f: {**v, "box": box(v["box"])} for f, v in sheet["values"].items()},
                       "regions": {key: box(b) for key, b in sheet["regions"].items()}})
    return {"previews": previews, "sheets": sheets}
