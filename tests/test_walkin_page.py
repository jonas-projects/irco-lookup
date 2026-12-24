"""Walk-in forms, the page (pages/walkin.py): sheets added, boxes kept and planned, coverage, the confirm step, the
five steps, and what stays on this computer. Every person, number and sheet is made up.
"""

from __future__ import annotations

from datetime import date, datetime

import pymupdf
import pytest

import mchd
import walkin
from appointments import walkins
from core.ids import COMPLETED
from test_walkin import COA_QUESTIONS, MCHD_QUESTIONS, county as _county_accounts   # noqa: F401  (the fake taught the two accounts)
from test_walkin_steps import SAM, Past

ACTIVE = {"status": "active", "how": "last name and birth date", "first": "Alex", "last": "Example", "dob": "01/02/1990",
          "member_id": "AB123C4D_XYZ", "plan": "Example Plan", "product": "Example Medical"}
BOXES = {"interpreter": "Sam Sample", "language": "Spanish", "date": "12/15/2026", "start": "430p", "end": "515p",
         "clinic": "ECCPC", "last": "Example", "first": "Alex", "dob": "1/2/1990", "mrn": "1234567", "signed": True}


def pdf(pages: int = 1) -> bytes:
    doc = pymupdf.open()
    for n in range(pages):
        doc.new_page(width=300, height=400).insert_text((40, 60), f"A made-up sheet, page {n + 1}")
    return doc.tobytes()


class Trio:
    """HealthTrio, answering every lookup with one made-up answer and keeping what it was asked."""

    def __init__(self, answer=ACTIVE):
        self.answer, self.asked, self.first_names = answer, [], []

    def status(self):
        return {"open": True, "signed_in": True, "signing_in": False, "error": ""}

    def ping(self):
        return True

    def lookup(self, member_id, asof, last_name="", dob=None, dental=False, first_name=""):
        self.asked.append((member_id, asof, last_name, dob, dental))
        self.first_names.append(first_name)
        if isinstance(self.answer, Exception):
            raise self.answer
        return dict(self.answer)


@pytest.fixture
def county(app_module, home, monkeypatch, places):
    """The app on a Boostlingo that behaves for walk-ins and knows the two county accounts and two interpreters."""
    client = Past()
    import services
    monkeypatch.setattr(services, "client", client)
    monkeypatch.setattr(services, "places", places)
    trio = Trio()
    monkeypatch.setattr(services, "healthtrio", trio)
    monkeypatch.setattr(mchd, "_clinic_places", {})
    _county_accounts.__wrapped__(None, client)
    client.answer("GET", "/api/web/account/data", {"companyAccountId": 3320})
    client.answer("GET", "/api/web/company-users/users/3320", {"items": [{"id": SAM, "requiredName": "Sam Sample"}, {"id": 78, "requiredName": "Pat Example"}],
                                                               "totalPages": 1})
    web = app_module.app.test_client()
    web.trio, web.client = trio, client
    return web


def add(web, name="scan 12.pdf", data=None) -> str:
    """Add one file and return the id of its first sheet."""
    import io
    got = web.post("/walkin/add", data={"files": (io.BytesIO(data or pdf()), name)}, content_type="multipart/form-data")
    assert got.status_code == 200, got.get_data(as_text=True)
    return got.get_json()["open"].split("sheet=")[1]


def ready(web, **changes) -> str:
    """A sheet with every box filled and coverage looked up."""
    sheet = add(web)
    assert web.post("/walkin/boxes", json={"sheet": sheet, "form": {**BOXES, **changes}}).status_code == 200
    assert web.post("/walkin/coverage", json={"sheet": sheet}).status_code == 200
    return sheet


@pytest.fixture(autouse=True)
def a_monday_after(monkeypatch):
    """The sheets are for Tue, Dec 15, 2026; it is the Monday after."""
    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 21, 10, 0, tzinfo=tz)
    monkeypatch.setattr(walkin, "datetime", Now)


# --- Adding sheets ------------------------------------------------------------------------------------------

def test_a_pdf_of_several_pages_becomes_one_sheet_a_page(county):
    add(county, "scans.pdf", pdf(3))
    kept = walkins.sheets()
    assert [s["name"] for s in kept] == ["scans (page 1).pdf", "scans (page 2).pdf", "scans (page 3).pdf"]
    for s in kept:
        assert pymupdf.open(stream=walkins.sheet_file(s["id"]), filetype="pdf").page_count == 1
        assert county.get(f"/walkin/picture/{s['id']}").data[:3] == b"\xff\xd8\xff"            # a JPEG for the page to show
    page = county.get("/walkin").get_data(as_text=True)
    assert "scans (page 2).pdf" in page and "To fill in" in page


def test_a_photo_is_kept_as_it_is(county):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 80))
    pix.clear_with(250)
    photo = pix.tobytes("png")
    sheet = add(county, "IMG_0042.PNG", photo)
    assert walkins.sheet_file(sheet) == photo and walkins.sheet(sheet)["ending"] == ".png"


def test_the_sheets_picture_is_sharp_and_a_smaller_one_can_be_asked_for(county):
    sheet = add(county)
    whole = pymupdf.Pixmap(walkins.sheet_picture(sheet))
    assert max(whole.width, whole.height) == walkins.PICTURE_SIDE == 3000, "large enough to read small handwriting zoomed in"
    small = pymupdf.Pixmap(walkins.sheet_picture(sheet, side=1800))
    assert (small.width, small.height) == (1350, 1800), "the same picture, scaled"
    assert walkins.sheet_picture(sheet, side=5000) == walkins.sheet_picture(sheet), "never made larger than it is"
    assert walkins.sheet_picture("0" * 12, side=1800) == b""


def test_the_sheet_is_shown_to_zoom_and_move_and_cannot_be_dragged_off_as_a_file(county):
    sheet = add(county)
    page = county.get(f"/walkin?sheet={sheet}").get_data(as_text=True)
    assert 'class="sheet-view" id="w-picture" tabindex="0"' in page
    assert f'<img src="/walkin/picture/{sheet}" alt="The sheet as it was added" draggable="false">' in page
    for press in ("zoom-out", "zoom-in", "fit-width", "fit-whole", "turn"):
        assert f'data-do="{press}"' in page
    assert 'id="w-follow" checked' in page and 'id="w-zoom"' in page
    assert county.post("/walkin/delete", json={"sheet": sheet}).status_code == 200
    assert "sheet-view" not in county.get("/walkin").get_data(as_text=True), "no viewer without a sheet"


def test_a_file_that_is_no_sheet_is_refused(county):
    import io
    got = county.post("/walkin/add", data={"files": (io.BytesIO(b"just some text"), "notes.txt")}, content_type="multipart/form-data")
    assert got.status_code == 422 and got.get_json() == {"ok": False, "error": "notes.txt isn't a PDF, JPEG or PNG.", "code": "file"}
    assert walkins.sheets() == []


def test_a_made_up_sheet_id_reaches_no_file(county):
    assert county.get("/walkin/picture/..%2F..%2Fsaved").status_code == 404
    assert county.post("/walkin/boxes", json={"sheet": "../../x", "form": {}}).status_code == 404


# --- Boxes, and what follows from them -----------------------------------------------------------------------

def test_the_boxes_are_kept_and_read_back(county):
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": BOXES}).get_json()
    assert got["ok"] and got["state"] == "held"                                                 # coverage is not looked up yet
    assert got["read"].pop("language").startswith("Spanish - español in Boostlingo")            # the entry it is booked as, then how many worked in it
    assert got["read"] == {"date": "Tue, Dec 15, 2026", "start": "4:30 PM", "end": "5:15 PM", "dob": "01/02/1990", "clinic": "East County Medical",
                           "interpreter": "Sam Sample in Boostlingo"}
    assert "Coverage not checked in HealthTrio yet" in got["html"]["plan"]
    assert walkins.sheet(sheet)["form"]["start"] == "430p"                                      # as typed
    page = county.get(f"/walkin?sheet={sheet}").get_data(as_text=True)
    assert 'value="430p"' in page and "Held: Coverage not checked in HealthTrio yet" in page


# --- Lists to pick from, and date pickers ------------------------------------------------------------------------

def options(page: str, list_id: str) -> list[str]:
    """The <option> tags of one of the page's lists."""
    import re
    inner = re.search(rf'<datalist id="{list_id}">(.*?)</datalist>', page, re.S).group(1)
    return re.findall(r"<option [^>]*>", inner)


def test_the_boxes_are_lists_to_pick_from_and_date_pickers(county):
    sheet = add(county)
    county.post("/walkin/boxes", json={"sheet": sheet, "form": BOXES})
    page = county.get(f"/walkin?sheet={sheet}").get_data(as_text=True)
    for box, offered in (("interpreter", "w-interpreters"), ("language", "w-languages"), ("start", "w-times"), ("end", "w-times"),
                         ("clinic", "w-clinics")):
        assert f'name="{box}" value="{BOXES.get(box, "")}" data-list="{offered}"' in page, box
    assert 'type="date" id="w-date" name="date" value="2026-12-15" max="' in page          # typed 12/15/2026, shown as the picker takes it
    assert 'type="date" id="w-dob" name="dob" value="1990-01-02" max="' in page
    assert f'<option value="Sam Sample" data-id="{SAM}"' in page
    assert '<option value="Spanish" data-id="35" data-find="Spanish - español" data-side="' in page
    assert '<option value="East County Medical" data-find="ECCPC|600 NE 8th St, Gresham, OR 97030|417500" data-note="600 NE 8th St, Gresham, OR 97030">' in page
    times = options(page, "w-times")
    assert len(times) == 24 * 60 and times[0] == '<option value="7:00 AM" data-find="07:00" data-group="7 AM">'      # every minute, from when a clinic opens
    assert '<option value="4:32 PM" data-find="16:32" data-group="4 PM">' in times and times[-1].startswith('<option value="6:59 AM"')
    # the sheet's Duration and Total time Onsite lines have no box: the two times say how long the visit was
    assert 'name="duration"' not in page and 'name="total"' not in page and "w-lengths" not in page


def test_whatever_a_list_offers_is_understood_by_the_rules(county):
    """A pick is kept as its text, so the rules must read every entry as what it says."""
    import re
    import services
    sheet = add(county)
    page = county.get(f"/walkin?sheet={sheet}").get_data(as_text=True)
    for tag in options(page, "w-times"):
        label, clock = re.search(r'value="([^"]*)" data-find="([^"]*)"', tag).groups()
        assert walkin.parse_clock(label) == ((int(clock[:2]), int(clock[3:])), False), label
    for clinic in mchd.CLINICS.values():
        assert walkin.clinic_candidates(clinic.name) == [clinic], clinic.name
    import html
    known = {i["id"]: i["name"] for i in services.client.dictionaries()["languages"] if i.get("enabled", True)}
    offered = [(html.unescape(name), int(language)) for name, language in
               (re.search(r'value="([^"]*)" data-id="(\d+)"', tag).groups() for tag in options(page, "w-languages"))]
    assert {language for _, language in offered} == set(known), "every language Boostlingo has is on the list"
    assert all(mchd.language_name(name) for name, _ in offered), "none is taken for no language"
    for name in mchd.IRCO_LANGUAGES:        # IRCO's own names stand for the entry the rules book them as
        booked = mchd.language_id(mchd.language_name(name), known)
        assert not booked or (name, booked) in offered, name


def test_the_language_list_says_how_many_interpreters_worked_in_each_entry(county):
    """Boostlingo has some languages twice. The number beside each tells the one in use from its namesake."""
    import re
    sheet = add(county)
    tags = options(county.get(f"/walkin?sheet={sheet}").get_data(as_text=True), "w-languages")
    cantonese = [tag for tag in tags if tag.startswith('<option value="Cantonese" ') and 'data-group="Most booked"' not in tag]
    assert [re.search(r'data-id="(\d+)"', tag).group(1) for tag in cantonese] == ["165", "606"], "the entry in use first"
    assert 'data-note="Chinese (Cantonese) - 廣東話 in Boostlingo"' in cantonese[0] and "data-note" not in cantonese[1]
    worked = [int(re.search(r'data-side="(\d+) interpreters?"', tag).group(1)) for tag in cantonese]
    assert worked == sorted(worked, reverse=True)
    assert any(tag.startswith('<option value="Haitian Creole" data-id="152" data-find="Haitian Creole - Kreyòl ayisyen" data-side="') for tag in tags)


def test_a_language_taken_from_the_list_is_booked_as_that_very_entry(county):
    sheet = ready(county, language="Haitian Creole")         # typed, the rules book it as French Creole
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"signed": True}}).get_json()
    assert got["read"]["language"].startswith("French Creole - French Creole in Boostlingo") and 'name="language_id"' not in got["html"]["plan"]
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"language": "Haitian Creole", "language_id": "152"}}).get_json()
    assert got["read"]["language"].startswith("Haitian Creole - Kreyòl ayisyen in Boostlingo · ") and got["read"]["language"].endswith(" in the last year")
    assert '<input type="hidden" name="language_id" value="152">' in got["html"]["plan"] and got["state"] == "ready"
    typed_over = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"language": "Spanish", "language_id": "152"}}).get_json()
    assert typed_over["read"]["language"].startswith("Spanish - español in Boostlingo") and 'name="language_id"' not in typed_over["html"]["plan"]
    county.post("/walkin/boxes", json={"sheet": sheet, "form": {"language": "Haitian Creole", "language_id": "152"}})
    assert county.post("/walkin/create", json={"confirm": True}).get_json()["results"][0]["finished"]
    assert county.client.writes[0][1]["languageToId"] == 152


def test_a_date_from_a_picker_is_kept_and_one_that_cannot_be_read_is_not_lost(county):
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {**BOXES, "date": "2026-12-15", "dob": "1990-01-02"}}).get_json()
    assert got["dates"] == {"date": "2026-12-15", "dob": "1990-01-02"} and got["read"]["date"] == "Tue, Dec 15, 2026" and got["read"]["dob"] == "01/02/1990"
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"date": "12/1?/26", "dob": "1/2/90"}}).get_json()
    assert got["dates"] == {"date": "", "dob": "1990-01-02"}                # a reader's "1/2/90" is a date; "12/1?/26" is none
    page = county.get(f"/walkin?sheet={sheet}").get_data(as_text=True)
    assert 'name="date" value="" max="' in page and 'data-kept="12/1?/26"' in page and 'Written "12/1?/26": pick the date' in page


def test_the_interpreters_listed_for_the_sheets_language_come_first(county):
    import services
    known = {i["id"]: i["name"] for i in services.client.dictionaries()["languages"] if i.get("enabled", True)}
    spanish = mchd.language_id("Spanish", known)
    county.client.answer("GET", "/api/web/company-users/users/3320", {"items": [{"id": 78, "requiredName": "Pat Example"}], "totalPages": 1},
                         q={"pageSize": 1000, "pageIndex": 1, "language": [spanish]}, exact=True)
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"last": "Example"}}).get_json()
    assert "interpreters" not in got["html"]                                # only drawn again when the language changes
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"language": "Spanish"}}).get_json()
    drawn = [line.strip() for line in got["html"]["interpreters"].splitlines() if line.strip()]
    assert drawn == ['<option value="Pat Example" data-id="78" data-group="Listed for Spanish"></option>',
                     f'<option value="Sam Sample" data-id="{SAM}" data-group="Everyone else"></option>']
    assert "interpreters" not in county.post("/walkin/boxes", json={"sheet": sheet, "form": {"language": "Spanish"}}).get_json()["html"]
    assert options(county.get(f"/walkin?sheet={sheet}").get_data(as_text=True), "w-interpreters")[0].startswith('<option value="Pat Example"')


def test_an_interpreter_picked_from_the_list_is_that_one(county):
    county.client.answer("GET", "/api/web/company-users/users/3320", {"totalPages": 1, "items": [
        {"id": SAM, "requiredName": "Sam Sample"}, {"id": 78, "requiredName": "Pat Example"}, {"id": 79, "requiredName": "Sam Sample"}]})
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"interpreter": "Sam Sample"}}).get_json()
    assert got["read"]["interpreter"] == "Several fit: pick one below"       # two of that name: typed, it is asked about
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"interpreter": "Sam Sample", "interpreter_id": "79"}}).get_json()
    assert got["read"]["interpreter"] == "Sam Sample in Boostlingo" and 'value="79" checked' in got["html"]["plan"]


def test_a_stickers_last_comma_first_is_split(county):
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"last": "Example,Alex"}}).get_json()
    assert got["set"] == {"last": "Example", "first": "Alex"} and walkins.sheet(sheet)["form"]["first"] == "Alex"


def test_an_address_two_clinics_share_is_asked_about_and_the_pick_is_kept(county):
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {**BOXES, "clinic": "600 NE 8th St"}}).get_json()
    assert 'name="clinic_pick" value="ECCPC"' in got["html"]["plan"] and 'name="clinic_pick" value="ECCDN"' in got["html"]["plan"]
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"clinic_pick": "ECCDN"}}).get_json()
    assert got["set"] == {"clinic": "ECCDN"} and got["read"]["clinic"] == "East County Dental"


def test_dental_written_with_a_shared_address_settles_the_clinic_and_the_plan_looked_up(county):
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {**BOXES, "clinic": "600 NE 8th St (Dental)"}}).get_json()
    assert 'name="clinic_pick"' not in got["html"]["plan"] and got["read"]["clinic"] == "East County Dental"
    assert "both fit: taken as East County Dental, because the Location box says dental" in got["html"]["plan"]
    county.post("/walkin/coverage", json={"sheet": sheet})
    assert [dental for *_, dental in county.trio.asked] == [True]


def test_the_provider_box_goes_into_the_description(county):
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": BOXES}).get_json()
    assert "<dt>Description</dt><dd>Provider: Not listed</dd>" in got["html"]["plan"]             # the box is optional
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"provider": " Robin "}}).get_json()
    assert "<dt>Description</dt><dd>Provider: Robin</dd>" in got["html"]["plan"] and walkins.sheet(sheet)["form"]["provider"] == "Robin"
    assert 'id="w-provider" name="provider" value="Robin"' in county.get(f"/walkin?sheet={sheet}").get_data(as_text=True)


def test_an_interpreters_name_that_fits_nobody_holds_the_sheet(county):
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {**BOXES, "interpreter": "Nobody Atall"}}).get_json()
    assert got["read"]["interpreter"] == "Nobody in Boostlingo fits that name"
    assert "Pick Nobody Atall from Boostlingo" in got["html"]["plan"]


# --- Coverage -------------------------------------------------------------------------------------------------

def test_coverage_is_asked_for_the_day_of_the_visit_and_decides_the_account(county):
    sheet = add(county)
    county.post("/walkin/boxes", json={"sheet": sheet, "form": BOXES})
    got = county.post("/walkin/coverage", json={"sheet": sheet}).get_json()
    assert county.trio.asked == [("", date(2026, 12, 15), "Example", date(1990, 1, 2), False)]
    assert got["state"] == "ready" and "Active on Tue, Dec 15, 2026 → CareOregon Networks" in got["html"]["plan"]
    assert "<dt>Plan asked for</dt><dd>Medical, for East County Medical</dd>" in got["html"]["plan"]
    assert "CON_12.15.2026_16.30&amp;(number).pdf" in got["html"]["plan"]

    county.trio.answer = {"status": "not found", "how": "last name and birth date"}
    got = county.post("/walkin/coverage", json={"sheet": sheet}).get_json()
    assert "Not found on Tue, Dec 15, 2026 → Multco Health Division" in got["html"]["plan"] and "MCHD_12.15.2026_16.30" in got["html"]["plan"]


def test_a_change_to_the_patient_makes_coverage_stale(county):
    sheet = ready(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"dob": "1/3/1990"}}).get_json()
    assert got["state"] == "held" and "Coverage not checked in HealthTrio yet" in got["html"]["plan"]


def test_the_names_can_be_looked_up_swapped_and_a_dental_clinic_asks_for_the_dental_plan(county):
    sheet = add(county)
    county.post("/walkin/boxes", json={"sheet": sheet, "form": {**BOXES, "clinic": "ECCDN", "swap": "1"}})
    county.post("/walkin/coverage", json={"sheet": sheet})
    assert county.trio.asked == [("", date(2026, 12, 15), "Alex", date(1990, 1, 2), True)]
    assert county.trio.first_names == ["Example"]                               # swapped too: it tells siblings apart


def test_healthtrio_is_given_the_first_name_and_someone_else_found_holds_the_sheet(county):
    sheet = add(county)
    county.post("/walkin/boxes", json={"sheet": sheet, "form": BOXES})
    county.trio.answer = {**ACTIVE, "first": "Alexa", "member_id": "ZZ999Z9Z_XYZ"}                  # a sibling born the same day
    got = county.post("/walkin/coverage", json={"sheet": sheet}).get_json()
    assert county.trio.first_names == ["Alex"] and got["state"] == "held"
    assert "<strong>Someone else?</strong> HealthTrio found Alexa Example by the last name and birth date, not Alex." in got["html"]["plan"]
    assert "<dt>Consumer</dt><dd>Alex Example" in got["html"]["plan"]                               # the sheet's own name, not the sibling's
    # the first name corrected to HealthTrio's: asked again, by that name
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"first": "Alexa"}}).get_json()
    assert "Coverage not checked in HealthTrio yet" in got["html"]["plan"]
    got = county.post("/walkin/coverage", json={"sheet": sheet}).get_json()
    assert county.trio.first_names == ["Alex", "Alexa"] and got["state"] == "ready" and "Someone else?" not in got["html"]["plan"]


def test_a_sibling_healthtrio_also_found_is_shown_with_the_answer(county):
    sheet = add(county)
    county.post("/walkin/boxes", json={"sheet": sheet, "form": BOXES})
    county.trio.answer = {**ACTIVE, "others": [{"first": "Alexa", "last": "Example"}]}
    got = county.post("/walkin/coverage", json={"sheet": sheet}).get_json()
    assert got["state"] == "ready" and "<dt>Also found</dt><dd>Alexa Example, with the same last name and birth date</dd>" in got["html"]["plan"]
    assert "Alex Example was taken by the first name, not Alexa Example" in got["html"]["plan"]


def test_coverage_waits_for_the_clinic_which_says_whether_the_dental_plan_is_asked_for(county):
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {**BOXES, "clinic": "600 NE 8th St"}}).get_json()     # a medical and a dental clinic
    assert 'data-check=""' in got["html"]["plan"] and "Needs the date, the clinic, and" in got["html"]["plan"]
    refused = county.post("/walkin/coverage", json={"sheet": sheet})
    assert refused.status_code == 400 and refused.get_json()["error"].startswith("Settle the clinic first") and county.trio.asked == []
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"clinic_pick": "ECCDN"}}).get_json()
    assert 'data-check="1"' in got["html"]["plan"]                                                  # now the page looks it up by itself
    got = county.post("/walkin/coverage", json={"sheet": sheet}).get_json()
    assert county.trio.asked == [("", date(2026, 12, 15), "Example", date(1990, 1, 2), True)]
    assert "<dt>Plan asked for</dt><dd>Dental, for East County Dental</dd>" in got["html"]["plan"]
    assert "Dental clinic, but the CareOregon plan isn&#39;t dental" in got["html"]["plan"]        # the made-up answer is a medical plan


def test_coverage_is_not_asked_for_a_clinic_nobody_knows(county):
    sheet = add(county)
    county.post("/walkin/boxes", json={"sheet": sheet, "form": {**BOXES, "clinic": "Nowhere Clinic"}})
    assert county.post("/walkin/coverage", json={"sheet": sheet}).status_code == 400 and county.trio.asked == []


def test_a_change_of_clinic_asks_healthtrio_again_for_that_clinics_plan(county):
    sheet = ready(county)                                                                           # East County Medical
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {"clinic": "East County Dental"}}).get_json()
    assert "Coverage not checked in HealthTrio yet" in got["html"]["plan"] and 'data-check="1"' in got["html"]["plan"]
    county.post("/walkin/coverage", json={"sheet": sheet})
    assert [dental for *_, dental in county.trio.asked] == [False, True]


def test_healthtrio_signed_out_is_said_and_nothing_is_kept(county):
    import healthtrio
    sheet = add(county)
    county.post("/walkin/boxes", json={"sheet": sheet, "form": BOXES})
    county.trio.answer = healthtrio.NotSignedIn("HealthTrio isn't signed in.")
    got = county.post("/walkin/coverage", json={"sheet": sheet})
    assert got.status_code == 409 and got.get_json()["code"] == "sign_in" and "coverage" not in walkins.sheet(sheet)


def test_the_scheduler_can_book_on_multco_without_healthtrio(county):
    sheet = add(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {**BOXES, "coverage_override": "MCHD"}}).get_json()
    assert got["state"] == "ready" and "Booked on Multco Health Division without HealthTrio" in got["html"]["plan"] and county.trio.asked == []


# --- The patient's other bookings that day -------------------------------------------------------------------------

def test_another_booking_that_day_has_to_be_answered(county):
    import fakes
    county.client.day.append(fakes.list_row(700001, 1000000000021, "2026-12-15T16:45:00Z", "2026-12-15T18:00:00Z", state=COMPLETED,
                                            consumer={"consumerTypeId": 2, "firstName": "Alex", "lastName": "Example", "phone": None, "fileId": None}))
    sheet = ready(county)
    got = county.post("/walkin/boxes", json={"sheet": sheet, "form": {}}).get_json()
    assert got["state"] == "held" and "1000000000021" in got["html"]["plan"] and "say below whether this sheet is a second visit" in got["html"]["plan"]
    assert county.post("/walkin/boxes", json={"sheet": sheet, "form": {"same_day": "create"}}).get_json()["state"] == "ready"
    assert county.post("/walkin/boxes", json={"sheet": sheet, "form": {"same_day": "skip"}}).get_json()["state"] == "skip"
    assert county.post("/walkin/create", json={}).get_json() == {"ok": False, "error": "No sheet is ready to create.", "code": "none"}


# --- Creating ---------------------------------------------------------------------------------------------------

def test_nothing_is_written_before_yes(county):
    ready(county)
    got = county.post("/walkin/create", json={}).get_json()
    assert got["needs_confirm"] is True and got["count"] == 1
    assert got["said"] == ["CareOregon Networks · Tue, Dec 15 · 4:30 PM – 5:45 PM · Spanish · Medical, or Medical (non-certified) if Sam Sample is not listed "
                           "under it · Sam Sample put on it · marked Completed · signature file CON_12.15.2026_16.30&(number).pdf · tag Verified Signature"]
    assert "Yes, create 1" in got["html"]["confirm"] and county.client.writes == []
    for not_yes in ("true", 1, "yes"):
        assert county.post("/walkin/create", json={"confirm": not_yes}).get_json().get("needs_confirm") is True
    assert county.client.writes == []


def test_yes_runs_the_five_steps_and_only_one_line_stays(county):
    sheet = ready(county)
    got = county.post("/walkin/create", json={"confirm": True}).get_json()
    assert county.client.sent() == ["create", "add", "complete", "file", "tags"]
    record = county.client.one()
    number = str(record["accountUniqueId"])
    assert got["results"] == [{"number": number, "date": "12/15/2026", "finished": True, "sheet": sheet}]
    assert (record["appointmentStateName"], record["signed"], [t["name"] for t in record["tags"]]) == ("Completed", True, ["Verified Signature"])
    assert county.client.uploads[0]["name"] == f"CON_12.15.2026_16.30&{number}.pdf"
    created = county.client.writes[0][1]
    assert (created["clientCompanyId"], created["serviceTypeId"], created["startTime"], created["endTime"]) == (mchd.COA_ACCOUNT, 2, "2026-12-16T00:30:00Z", "2026-12-16T01:45:00Z")
    assert f"{number} 12/15/2026" in got["html"]["results"]
    # the sheet's file and the patient's details are gone; one line stays
    assert walkins.sheets() == [] and walkins.sheet_file(sheet) == b""
    line, = walkins.kept_lines()
    assert (line["number"], line["file"], line["kind"]) == (number, f"CON_12.15.2026_16.30&{number}.pdf", "COA")
    import settings
    assert "Example" not in (settings.WALKIN_DIR / "done.jsonl").read_text(encoding="utf-8")
    assert f"CON_12.15.2026_16.30&amp;{number}.pdf" in county.get("/walkin").get_data(as_text=True)


def test_a_held_sheet_is_not_created(county):
    ready(county, signed=False)
    assert county.post("/walkin/create", json={"confirm": True}).status_code == 400 and county.client.writes == []


def test_a_sheet_that_stops_is_carried_on_with_and_never_created_twice(county):
    county.client.listed = {78}
    sheet = ready(county)
    got = county.post("/walkin/create", json={"confirm": True}).get_json()
    assert got["results"][0]["finished"] is False and "Sam Sample is not listed under Medical for this appointment" in got["html"]["results"]
    assert county.client.sent() == ["create"]
    kept = walkins.sheet(sheet)
    assert kept["job"]["number"] and kept["summary"]["label"] == "Stopped at Interpreter"
    # its boxes are closed, and Create leaves it alone
    assert county.post("/walkin/boxes", json={"sheet": sheet, "form": {"mrn": "7654321"}}).status_code == 409
    assert county.post("/walkin/create", json={"confirm": True}).status_code == 400 and county.client.sent() == ["create"]
    # Continue asks first, then starts at the step that failed
    asked = county.post("/walkin/continue", json={"sheet": sheet}).get_json()
    assert asked["needs_confirm"] is True and "Interpreter, Completed, Signature, Tag" in asked["said"][0] and county.client.sent() == ["create"]
    county.client.listed.add(SAM)
    got = county.post("/walkin/continue", json={"sheet": sheet, "confirm": True}).get_json()
    assert got["results"][0]["finished"] is True and county.client.sent() == ["create", "add", "complete", "file", "tags"]
    assert walkins.sheets() == []


# --- This computer cannot keep its own files for a moment ---------------------------------------------------------

def test_a_save_that_comes_late_does_not_wipe_a_created_appointment(county):
    sheet = add(county)
    seen_before = walkins.sheet(sheet)                                # the boxes as a request read them
    walkins.save_sheet({**walkins.sheet(sheet), "job": {"number": "1000000000001", "id": 800001, "done": ["create"], "said": {}}})
    walkins.save_sheet({**seen_before, "form": {"mrn": "1234567"}})   # ... and saves a moment after the appointment was created
    kept = walkins.sheet(sheet)
    assert kept["job"]["number"] == "1000000000001" and kept["form"] == {"mrn": "1234567"}


def test_progress_that_cannot_be_recorded_never_leads_to_a_second_appointment(county, monkeypatch):
    sheet = ready(county)
    real_save, broken = walkins.save_sheet, {"on": True}

    def save(s):
        if broken["on"] and (s.get("job") or {}).get("number"):
            raise PermissionError(13, "Access is denied")
        return real_save(s)
    monkeypatch.setattr(walkins, "save_sheet", save)

    got = county.post("/walkin/create", json={"confirm": True}).get_json()
    number = got["results"][0]["number"]
    assert number and got["results"][0]["finished"] is False and county.client.sent() == ["create"]
    assert f"could not record where the sheet got to (PermissionError), so it stopped after creating {number}" in got["html"]["results"]
    assert "job" not in walkins.sheet(sheet), "the sheet's own file never got the job"
    assert walkins.created_as(sheet)["number"] == number, "but the appointment is written down"
    # so it is not Ready, cannot be changed, and Create leaves it alone
    assert f"Created as {number}, not finished" in county.get("/walkin").get_data(as_text=True)
    assert county.post("/walkin/boxes", json={"sheet": sheet, "form": {"mrn": "7654321"}}).status_code == 409
    assert county.post("/walkin/create", json={"confirm": True}).status_code == 400 and county.client.sent() == ["create"]

    broken["on"] = False                                               # the file can be written again
    asked = county.post("/walkin/continue", json={"sheet": sheet}).get_json()
    assert asked["needs_confirm"] is True and county.client.sent() == ["create"]
    done = county.post("/walkin/continue", json={"sheet": sheet, "confirm": True}).get_json()
    assert done["results"] == [{"number": number, "date": "12/15/2026", "finished": True, "sheet": sheet}]
    assert county.client.sent() == ["create", "add", "complete", "file", "tags"] and len(county.client.book) == 1


def test_a_finished_sheet_whose_file_windows_holds_stays_listed_until_it_can_go(county, monkeypatch):
    sheet = ready(county)
    real_remove, held = walkins.remove_sheet, {"on": True}

    def remove(sheet_id):
        if held["on"]:
            raise walkins.SheetError("Windows is holding one of the sheet's files, so it is not deleted yet. Remove it again in a moment.")
        return real_remove(sheet_id)
    monkeypatch.setattr(walkins, "remove_sheet", remove)

    got = county.post("/walkin/create", json={"confirm": True}).get_json()
    assert got["results"][0]["finished"] is True and "Windows is holding one of the sheet" in got["html"]["results"]
    assert len(walkins.kept_lines()) == 1 and walkins.sheet(sheet)["summary"]["label"] == "Finished: its file is still here, remove it"
    assert county.post("/walkin/create", json={"confirm": True}).status_code == 400 and county.client.sent().count("create") == 1
    assert county.post("/walkin/delete", json={"sheet": sheet}).get_json()["code"] == "in_use"

    held["on"] = False
    assert county.post("/walkin/delete", json={"sheet": sheet}).get_json() == {"ok": True} and walkins.sheets() == []


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows keeps a file that is open from being deleted")
def test_a_sheet_with_a_file_in_use_is_left_whole(county, monkeypatch):
    import settings
    monkeypatch.setattr(walkins, "DELETE_WAITS", (0.01, 0.01))
    sheet = add(county)
    with open(settings.WALKIN_DIR / sheet / "file", "rb"):
        with pytest.raises(walkins.SheetError, match="Windows is holding one of the sheet's files"):
            walkins.remove_sheet(sheet)
        assert walkins.sheet(sheet)["id"] == sheet and walkins.sheet_picture(sheet), "nothing of it is gone: it can be removed again"
    walkins.remove_sheet(sheet)
    assert walkins.sheets() == [] and not (settings.WALKIN_DIR / sheet).exists()


# --- Removing, and what a GET may do ---------------------------------------------------------------------------------

def test_a_sheet_and_a_finished_line_can_be_removed(county):
    sheet = add(county)
    assert county.post("/walkin/delete", json={"sheet": sheet}).get_json() == {"ok": True} and walkins.sheets() == []
    ready(county)
    number = county.post("/walkin/create", json={"confirm": True}).get_json()["results"][0]["number"]
    assert county.post("/walkin/delete", json={"number": number}).get_json() == {"ok": True} and walkins.kept_lines() == []
    assert county.client.sent() == ["create", "add", "complete", "file", "tags"], "removing a line touches nothing in Boostlingo"


def test_opening_the_page_keeps_nothing_and_writes_nothing(county):
    sheet = ready(county)
    before = walkins.sheet(sheet)
    asked = len(county.trio.asked)
    for _ in range(2):
        assert county.get(f"/walkin?sheet={sheet}").status_code == 200
    assert walkins.sheet(sheet) == before and county.client.writes == [] and len(county.trio.asked) == asked


def test_the_page_has_a_button_for_each_reader_and_none_without_one(county, monkeypatch):
    import walkin_readers
    sheet = add(county)
    monkeypatch.setattr(walkin_readers, "READERS", {})
    assert 'data-do="read"' not in county.get(f"/walkin?sheet={sheet}").get_data(as_text=True)
    walkin_readers.register("made-up", "Read it some way", "walkin.boxes", "Where the sheet goes when it is read.")
    page = county.get(f"/walkin?sheet={sheet}").get_data(as_text=True)
    assert page.count('data-do="read"') == 1 and "Read it some way" in page and 'title="Where the sheet goes when it is read."' in page


def test_a_reader_may_fill_boxes_but_never_the_scheduler_only_ones():
    import walkin_readers
    got = walkin_readers.clean({"mrn": {"value": 1234567, "unsure": 1, "seen": "1234567"}, "signed": {"value": "yes"},
                                "interpreter_id": {"value": "77"}, "language": {"value": ""}, "dob": "1/2/1990"})
    assert got == {"mrn": {"value": "1234567", "unsure": True, "seen": "1234567"}}
