"""Reading the print on a walk-in sheet (localapp/walkin_scan.py): the patient sticker's values, and where the
sheet's labels are.

Most tests work on words as the OCR gives them, laid out by hand below, so they run anywhere. The last ones draw
a sheet, photograph-like, and read it with Windows' own OCR; they are skipped where that isn't there. Every
person, birth date, MRN and Medicaid ID is made up, and no real sheet is stored.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pymupdf
import pytest

import tablescan
import walkin
import walkin_scan as scan

TODAY = date(2026, 12, 22)
CHAR, HEIGHT = 11, 18      # a letter's width and height in the made-up layouts, in pixels


def line(x: float, y: float, text: str, slant: float = 0.0, h: float = HEIGHT) -> list[dict]:
    """The words of one printed line as the OCR gives them: each with its place, in a typewriter's spacing.
    `slant` is how many pixels the line drops per letter (a photo taken at an angle)."""
    words, at = [], 0
    for part in text.split(" "):
        if part:
            words.append({"text": part, "x": x + at * CHAR, "y": y + at * slant, "w": len(part) * CHAR, "h": h})
        at += len(part) + 1
    return words


def sticker(x: float = 600, y: float = 100, name: str = "Example,Alex", slant: float = 0.0, **changes) -> list[dict]:
    """The larger patient sticker, with these lines changed (None leaves a line out)."""
    lines = {"dob": "DOB: 01/02/1990  Female", "mrn": "MR#: 1234567  Appt: 12/15/2026", "phone": "HPhone: none",
             "pr": "Pr: SAMPLE, SAM", "ins": "Ins: CAREOREGON MEDICAID", "sub": "Sub#: AB123C4D", **changes}
    out = line(x, y, name, slant)
    for i, text in enumerate(t for t in lines.values() if t is not None):
        out += line(x, y + (i + 1) * 30, text, slant)
    return out


def values(words: list[dict]) -> dict:
    return {field: v["value"] for field, v in scan.read_sticker(words, TODAY).items()}


def doubts(words: list[dict]) -> set:
    return {field for field, v in scan.read_sticker(words, TODAY).items() if not v["ok"]}


# --- The patient sticker ------------------------------------------------------------------------------------

def test_the_larger_sticker():
    words = sticker()
    assert values(words) == {"first": "Alex", "last": "Example", "dob": "01/02/1990", "mrn": "1234567", "date": "12/15/2026", "medicaid": "AB123C4D"}
    assert doubts(words) == set()


def test_the_smaller_sticker_writes_the_first_name_first():
    words = line(600, 100, "Alex Example Sample") + line(600, 130, "DOB: 01/02/1990") + line(600, 160, "MR#: 1234567")
    assert values(words) == {"first": "Alex", "last": "Example Sample", "dob": "01/02/1990", "mrn": "1234567"}
    assert doubts(words) == set()


def test_what_the_sticker_gives_is_what_the_plan_takes():
    read = values(sticker())
    b = walkin.plan({"clinic": "ECCPC", "start": "4:30 PM", "end": "5:15 PM", "language": "Spanish", "interpreter": "Sam Sample", "interpreter_id": 77,
                     "signed": True, "coverage": {"status": "not found"}, **read}, "XX")
    assert b["problems"] == []
    assert (b["first"], b["last"], b["dob"], b["mrn"], b["medicaid"], b["date"]) == ("Alex", "Example", "01/02/1990", "1234567", "AB123C4D", "12/15/2026")


@pytest.mark.parametrize("name, first, last", [
    ("Example, Alex", "Alex", "Example"), ("Example,Alex", "Alex", "Example"), ("Example , Alex", "Alex", "Example"),
    ("Example Sample, Alex", "Alex", "Example Sample"), ("EXAMPLE, ALEX", "Alex", "Example"),
    ("Example, A1ex", "Alex", "Example"),                      # a letter read as a digit
])
def test_the_name_line(name, first, last):
    read = values(sticker(name=name))
    assert (read["first"], read["last"]) == (first, last) and not doubts(sticker(name=name)) & {"first", "last"}


def test_a_name_without_its_comma_on_the_larger_sticker_is_doubted():
    words = sticker(name="Example Alex")
    assert doubts(words) == {"first", "last"}


@pytest.mark.parametrize("changes, field, value", [
    ({"dob": "D0B: O1/O2/199O  Female"}, "dob", "01/02/1990"),                 # zeros and the letter O
    ({"dob": "DOB:01/02/1990 Female"}, "dob", "01/02/1990"),                   # run together
    ({"dob": "DOB: 0110211990"}, "dob", "01/02/1990"),                         # both slashes read as 1
    ({"mrn": "MR#; l234S67  Appt: 12/15/2026"}, "mrn", "1234567"),
    ({"mrn": "MRN: 1234567  Appt: 12/15/2026"}, "mrn", "1234567"),
    ({"mrn": "MR#: 1234567  Appt: l2/15/2O26"}, "date", "12/15/2026"),
    ({"sub": "sub#: AB1Z3C4D"}, "medicaid", "AB123C4D"),                       # a digit read as a letter, put right by the ID's pattern
    ({"sub": "Sub#: ABIØ3C4D"}, "medicaid", "AB103C4D"),                       # a one read as I, and a zero with a stroke through it
])
def test_slips_of_the_reading_are_put_right(changes, field, value):
    words = sticker(**changes)
    assert values(words)[field] == value and field not in doubts(words)


@pytest.mark.parametrize("changes, field", [
    ({"dob": "DOB: 13/45/1990"}, "dob"),                                       # not a day
    ({"dob": "DOB: 01/02/2090"}, "dob"),                                       # ahead of today
    ({"mrn": "MR#: 12345  Appt: 12/15/2026"}, "mrn"),                          # not seven digits
    ({"mrn": "MR#: 1234567  Appt: 12/15/2020"}, "date"),                       # a visit six years back
    ({"sub": "Sub#: AB123"}, "medicaid"),                                      # not an ID's shape
    ({"sub": "Sub#: AB123I4D"}, "medicaid"),                                   # the sixth character could be the letter I or a one
])
def test_a_value_that_does_not_look_right_is_doubted(changes, field):
    words = sticker(**changes)
    assert field in doubts(words) and values(words)[field]


def test_a_sticker_photographed_at_an_angle():
    words = sticker(name="Example Sample, Alex", slant=1.2)
    assert values(words) == {"first": "Alex", "last": "Example Sample", "dob": "01/02/1990", "mrn": "1234567", "date": "12/15/2026", "medicaid": "AB123C4D"}


def test_no_sticker():
    assert scan.read_sticker(line(100, 100, "Consumer Date of Birth: 01/02/1990"), TODAY) == {}
    assert scan.read_sticker([], TODAY) == {}


def test_the_sheets_own_lines_are_not_taken_for_the_sticker():
    # the sheet's MRN line, a handwritten number after it, and its "Appt ID:" and "Subject:" lines, far from the sticker
    sheet = line(100, 700, "Consumer ID/ MRN: 7654321") + line(100, 300, "Appt ID: 12/01/2026") + line(100, 340, "Subject: ZZ999Z9Z")
    assert scan.read_sticker(sheet, TODAY) == {}
    read = values(sticker(mrn=None, sub=None) + sheet)
    assert read == {"first": "Alex", "last": "Example", "dob": "01/02/1990"}


# --- Several readings of one sticker ------------------------------------------------------------------------

def reading(**fields) -> dict:
    """One reading: field=value, or field=(value, False) for a value that doesn't look right."""
    return {f: {"value": v[0] if isinstance(v, tuple) else v, "ok": v[1] if isinstance(v, tuple) else True, "words": []} for f, v in fields.items()}


def test_readings_that_agree_are_sure():
    got = scan.combine([reading(mrn="1234567", dob="01/02/1990")] * 3)
    assert {f: (v["value"], v["unsure"], v["alts"]) for f, v in got.items()} == {"mrn": ("1234567", False, []), "dob": ("01/02/1990", False, [])}


def test_a_reading_that_differs_makes_it_unsure_and_is_offered():
    got = scan.combine([reading(date="12/15/2026"), reading(date="12/15/2026"), reading(date="12/15/2024")])
    assert (got["date"]["value"], got["date"]["unsure"], got["date"]["alts"]) == ("12/15/2026", True, ["12/15/2024"])


def test_a_value_that_looks_right_wins_over_more_that_do_not():
    got = scan.combine([reading(medicaid=("AB1I3C4D", False)), reading(medicaid=("AB1I3C4D", False)), reading(medicaid="AB113C4D")])
    assert (got["medicaid"]["value"], got["medicaid"]["unsure"], got["medicaid"]["alts"]) == ("AB113C4D", True, ["AB1I3C4D"])


def test_a_value_only_one_reading_of_several_found_is_unsure():
    got = scan.combine([reading(dob="01/02/1990", medicaid="AB123C4D"), reading(dob="01/02/1990"), reading(dob="01/02/1990")])
    assert (got["dob"]["unsure"], got["medicaid"]["unsure"]) == (False, True)


def test_a_single_reading_stands_when_it_looks_right():
    got = scan.combine([reading(mrn="1234567", dob=("01/02/2090", False))])
    assert (got["mrn"]["unsure"], got["dob"]["unsure"]) == (False, True)


def test_names_agree_whatever_their_capitals_and_spacing():
    got = scan.combine([reading(first="Alex"), reading(first="ALEX"), reading(first="Al ex")])
    assert (got["first"]["value"], got["first"]["unsure"], got["first"]["alts"]) == ("Alex", True, ["Al ex"])


def test_a_medicaid_id_that_reads_two_ways_offers_the_other():
    got = scan.combine([reading(medicaid=("AB123I4D", False))] * 2)
    assert (got["medicaid"]["unsure"], got["medicaid"]["alts"]) == (True, ["AB12314D"])


# --- The sheet's labels -------------------------------------------------------------------------------------

def sheet_words(shorter: bool = False) -> list[dict]:
    """The sheet's print, laid out as on the sheet: the fuller version, or the one without a birth-date line."""
    words = line(100, 40, "The following information is intended for all parties who attended Appointments ONLY.")
    words += line(100, 70, "with signatures and date/times is subject to approval by LSC administrator.")
    words += line(100, 110, "Appointment Information")
    words += line(100, 160, "Appt ID:") + line(700, 160, "Account Name:")
    words += line(100, 200, "Subject:") + line(700, 200, "Requester Name:")
    words += line(100, 240, "Interpreter:") + line(700, 240, "Requester Phone #:")
    words += line(100, 300, "Requester Information")
    left = ["Language:", "Date and Time:", "Duration:", "Location:", "Consumer:"]
    left += ["Phone:", "Consumer ID:"] if shorter else ["Consumer Date of Birth:", "Phone:", "Consumer ID/MRN:"]
    for i, text in enumerate(left):
        words += line(100, 360 + 40 * i, text)
    words += line(900, 640, "Notes:")
    for i, text in enumerate(["Interpreter arrived at:", "Appointment ended at:", "Total time Onsite:"]):
        words += line(100, 740 + 40 * i, text)
    words += line(100, 900, "Signature of Acceptance") + line(100, 1040, "Requester Print Name")
    words += line(100, 1140, "Requester Signature") + line(700, 1100, "Interpreter Signature")
    return words


EVERY_LINE = {"subject", "interpreter", "account", "requester", "language", "date", "duration", "clinic", "consumer", "dob", "mrn", "start", "end",
              "total", "signature"}


def test_every_line_of_the_fuller_sheet_is_found():
    assert set(scan.find_labels(sheet_words())) == EVERY_LINE


def test_the_shorter_sheet_has_no_birth_date_line():
    found = scan.find_labels(sheet_words(shorter=True))
    assert set(found) == EVERY_LINE - {"dob"}
    assert found["mrn"]["label"][1] == 360 + 40 * 6                         # its "Consumer ID:" line


def test_each_label_is_where_its_line_is():
    found = scan.find_labels(sheet_words())
    tops = {key: f["label"][1] for key, f in found.items()}
    assert tops == {"subject": 200, "interpreter": 240, "account": 160, "requester": 200, "language": 360, "date": 400, "duration": 440,
                    "clinic": 480, "consumer": 520, "dob": 560, "mrn": 640, "start": 740, "end": 780, "total": 820, "signature": 1140}


def test_labels_the_reading_got_a_letter_wrong_in():
    words = line(100, 400, "Dae and Time:") + line(100, 740, "allived at:") + line(100, 820, "Toul åme Onsite:") + line(100, 160, "Accourt Name:")
    assert set(scan.find_labels(words)) == {"date", "start", "total", "account"}


def test_words_that_are_not_labels():
    words = line(100, 70, "with signatures and date/times is subject to approval") + line(700, 1100, "Interpreter Signature")
    words += line(700, 240, "Requester Phone #:") + line(100, 300, "Requester Information") + line(100, 1040, "Requester Print Name")
    words += line(100, 600, "Phone:") + line(100, 160, "Appt ID:")
    assert scan.find_labels(words) == {}


def test_the_stickers_own_mrn_line_is_not_the_sheets():
    assert "mrn" not in scan.find_labels(sticker())


# --- Where the handwriting is ---------------------------------------------------------------------------------

def test_the_handwriting_is_to_the_right_of_its_label():
    words = sheet_words()
    found = scan.find_labels(words)
    places = scan.regions(found, words, 1400, 1300)
    for key in EVERY_LINE - {"signature"}:
        lx0, ly0, lx1, ly1 = found[key]["label"]
        x0, y0, x1, y1 = places[key]
        assert x0 >= lx1 and x1 - x0 > 200, key                             # beside the label, and wide enough to hold a line of writing
        assert y0 < ly0 and y1 > ly1, key                                   # the label's own height and more: handwriting is taller than print


def test_a_left_hand_line_stops_where_the_right_hand_column_begins():
    words = sheet_words()
    places = scan.regions(scan.find_labels(words), words, 1400, 1300)
    assert places["subject"][2] < 700 and places["interpreter"][2] < 700     # "Requester Name:" and "Requester Phone #:" start at 700
    assert places["language"][2] > 400                                      # nothing beside it


def test_the_signature_is_above_its_label():
    words = sheet_words()
    found = scan.find_labels(words)
    x0, y0, x1, y1 = scan.regions(found, words, 1400, 1300)["signature"]
    assert y0 < found["signature"]["label"][1] - 100 and y1 >= found["signature"]["label"][3]


def test_a_region_stays_on_the_page():
    words = line(1200, 10, "Language:")
    x0, y0, x1, y1 = scan.regions(scan.find_labels(words), words, 1500, 1000)["language"]
    assert 0 <= x0 < x1 <= 1500 and 0 <= y0 < y1 <= 1000


# --- A drawn sheet, read with Windows' own OCR -------------------------------------------------------------------

def drawn_sheet(with_sticker: bool = True) -> np.ndarray:
    """A sheet drawn in print, with a sticker in a typewriter's letters, as an image the size of a phone photo."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    put = lambda x, y, text, font="tiro", size=11: page.insert_text((x, y), text, fontname=font, fontsize=size)   # noqa: E731
    put(50, 50, "IRCO")
    put(50, 95, "The following information is intended for all parties who attended Appointments ONLY.", size=9)
    put(50, 125, "Appointment Information", font="tibo")
    for i, (left, right) in enumerate([("Appt ID:", "Account Name:"), ("Subject:", "Requester Name:"), ("Interpreter:", "Requester Phone #:")]):
        put(55, 155 + 25 * i, left)
        put(310, 155 + 25 * i, right)
    put(50, 245, "Requester Information", font="tibo")
    for i, text in enumerate(["Language:", "Date and Time:", "Duration:", "Location:", "Consumer:", "Consumer Date of Birth:", "Phone:", "Consumer ID/MRN:"]):
        put(55, 280 + 26 * i, text)
    for i, text in enumerate(["Interpreter arrived at:", "Appointment ended at:", "Total time Onsite:"]):
        put(50, 510 + 26 * i, text)
    put(40, 610, "Signature of Acceptance", font="tibo")
    put(40, 690, "Requester Print Name", font="tibo")
    put(40, 750, "Requester Signature", font="tibo")
    put(330, 730, "Interpreter Signature", font="tibo")
    if with_sticker:
        for i, text in enumerate(["Example,Alex", "DOB: 01/02/1990  Female", "MR#: 1234567  Appt: 12/15/2026", "HPhone: none", "Pr: SAMPLE, SAM",
                                  "Ins: CAREOREGON MEDICAID", "Sub#: AB123C4D"]):
            put(345, 60 + 11 * i, text, font="cour", size=8)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(3.4, 3.4))
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()


@pytest.fixture(scope="module")
def ocr():
    """Windows' OCR, or the test is skipped: it is part of Windows, with the English language pack."""
    try:
        return tablescan.Reader()
    except tablescan.ScanError as exc:
        pytest.skip(str(exc))


def test_a_drawn_sheet_is_read(ocr):
    out = scan.scan("sheet.png", tablescan.png_bytes(drawn_sheet()), TODAY)
    (sheet,), (preview,) = out["sheets"], out["previews"]
    assert (sheet["sticker"], sheet["turned"], sheet["page"]) == (True, 0, 0)
    assert {f: v["value"] for f, v in sheet["values"].items()} == {"first": "Alex", "last": "Example", "dob": "01/02/1990", "mrn": "1234567",
                                                                    "date": "12/15/2026", "medicaid": "AB123C4D"}
    assert not any(sheet["values"][f]["unsure"] for f in ("dob", "mrn", "date", "medicaid"))
    assert set(sheet["regions"]) >= {"interpreter", "language", "date", "duration", "clinic", "consumer", "dob", "mrn", "start", "end", "total", "signature"}
    assert preview["src"].startswith("data:image/jpeg;base64,") and preview["label"] == "sheet.png"
    for box in [v["box"] for v in sheet["values"].values()] + list(sheet["regions"].values()):
        page, x0, y0, x1, y1 = box
        assert page == 0 and 0 <= x0 < x1 <= preview["w"] and 0 <= y0 < y1 <= preview["h"]
    # the sticker is at the top right of the sheet, the Language line at the left under the heading
    assert sheet["values"]["dob"]["box"][1] > preview["w"] / 2 and sheet["values"]["dob"]["box"][2] < preview["h"] / 4
    assert sheet["regions"]["language"][1] < preview["w"] / 2


def test_a_sheet_without_a_sticker_has_no_values(ocr):
    out = scan.scan("sheet.png", tablescan.png_bytes(drawn_sheet(with_sticker=False)), TODAY)
    assert (out["sheets"][0]["sticker"], out["sheets"][0]["values"]) == (False, {})
    assert len(out["sheets"][0]["regions"]) >= 12


def test_a_photo_on_its_side_is_turned(ocr):
    sideways = np.ascontiguousarray(np.rot90(drawn_sheet(), k=1))            # lying on its left side: a quarter turn clockwise rights it
    sheet = scan.scan("sheet.png", tablescan.png_bytes(sideways), TODAY)["sheets"][0]
    assert sheet["turned"] == 90 and sheet["values"]["mrn"]["value"] == "1234567"


def test_each_page_of_a_pdf_is_a_sheet(ocr):
    doc = pymupdf.open()
    for with_sticker in (True, False):
        image = drawn_sheet(with_sticker)
        page = doc.new_page(width=612, height=792)
        page.insert_image(page.rect, stream=tablescan.png_bytes(image))
    out = scan.scan("two.pdf", doc.tobytes(), TODAY)
    assert [s["sticker"] for s in out["sheets"]] == [True, False] and [s["page"] for s in out["sheets"]] == [0, 1]
    assert [p["label"] for p in out["previews"]] == ["two.pdf, page 1", "two.pdf, page 2"]


def test_a_file_that_is_not_a_picture():
    with pytest.raises(tablescan.ScanError, match="isn't an image or PDF"):
        scan.load_sheets("notes.txt", b"just some text")
