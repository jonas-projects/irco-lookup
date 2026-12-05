# IRCO

Python scripts and tools for automating work at IRCO.

## Layout

- `scripts/` – standalone automation scripts, one file per task
  - `boostlingo_test.py` – read-only test of IRCO's Boostlingo scheduling system at
    https://irco.interpretmanager.com: signs in, then reads profile, dictionaries and appointments
- `localapp/` – **IRCO lookup**: Boostlingo appointment lookup and a New appointment form that runs on
  this computer (see below)
- `Start IRCO tools.bat` – starts IRCO lookup and opens it in the browser
- `scripts/export_shared.py` – builds the shared copy of IRCO lookup for coworkers (everything except the
  Intake work, the retired server and internal notes) and pushes it to its own GitHub repo; the regions it
- The site's content-security policy allows scripts only from the app itself (`script-src 'self'`);
  no inline code and nothing from third parties.
- **What's written to disk**: `%USERPROFILE%\.irco-tools\lookups.log`, one line per lookup (time,
  appointment number or the email addresses searched, outcome). No names or appointment details.
- **How it finds an appointment**: `POST /api/web/appointment/appointments {"search": <number>}`
  matches `accountUniqueId`, then `GET /api/web/appointment/appointment?q={"appointmentId": <id>}`
  returns the full record. "Open in Boostlingo" links to
  `/ng/#/app/interpreter/viewer/appointment/<number>` (set `BOOSTLINGO_APP_ROLE` if your role's path differs).

### Table from image

**Table from image** (`/table`, in the header) turns a screenshot or PDF of a spreadsheet (such as Epic's
"Interpreter Scheduling" report) into text in the same rows and columns, to paste into Google Sheets.

- **In**: paste a screenshot (Ctrl+V anywhere on the page), drop PNG/JPG/PDF files, or choose them; several at
  once. Pages whose columns match go into one table, and pasting more screenshots adds their rows to it.
- **Out**: an editable grid. **Copy for Google Sheets** puts it on the clipboard as an HTML table (one value
  per cell, line breaks kept inside cells) with tab-separated text as a fallback; **Download CSV** saves it.
  "Include headings" adds the heading row; clicking a heading leaves that column out.
- **Checking**: cells where the readings disagreed are amber. Selecting a cell shows that part of the image
  beside it and the other readings to pick from; editing a cell marks it checked (green).
- **How it reads** (`localapp/tablescan.py`): PDFs are rendered to images (the sample reports have no text
  in them, only drawn letters). Row lines and shading give the rows; the heading row gives the columns.
  Each cell is read with Windows' built-in OCR (`Windows.Media.Ocr`) at several zooms, plus once with its
  wrapped lines laid end to end, and the readings vote. Then wrapped text is rejoined ("11/17/202" + "6"
  → "11/17/2026", "Cantones" + "e" → "Cantonese") and column rules fix common slips: Medicaid ID
  letter/digit pattern, `[18]` read as `1181`, "Hrn:" for "Hm:", the Medicaid ID quoted in Appt Notes.
- **Layouts it handles** (tested on 36 reports from Jun 2025 to Nov 2026): screenshots in Epic's older and newer
  looks (bold or light headings, sort arrows and filter icons, a purple or blue selected row, one row or many,
  right column cut off), and "Microsoft Print to PDF" reports of 1–5 pages, including a landscape report
  printed onto a portrait page (squeezed sideways: such pages are redrawn wider) and prints cut off on the
  left. Column sets vary (16–19 columns; "Appointment …", "Permanent Comments", "Interp Status") and are
  taken from each page's headings; headings that run together are split on known heading names.
- **What still needs a look**: about 5% of cells come back amber. Most often: Medicaid IDs whose 6th
  character could be a letter or a digit (both ID formats exist, e.g. `WK801I2I` / `WK80112I`), long notes,
  and the odd misread code. In a check of 14 rows cell by cell against the image, one unflagged cell
  was wrong (that ID case, now flagged).
- **Privacy**: everything runs on this computer; the files are read in memory and nothing is saved or logged.
- Speed: about 1–2 s per screenshot and 3–6 s per PDF page. Needs Windows 10/11 with the English OCR
  language (installed with English Windows).

### OHP check

**OHP check** in the header (`/ohp`, `localapp/ohpcheck.py`) takes the team's workbook of CareOregon member IDs
(column A of the first sheet, a header such as "OHP #" on top) or pasted IDs, and looks each one up in HealthTrio
the way the MCHD batch does (`healthtrio.check_member`: the member-ID search, then the plan page), as of the date
given; of several plan rows for one member, the non-dental one whose effective dates include that date is read (an
expired BRG row beside a current Medicaid row must not win). The answers go on the workbook's second sheet under
the headers Name, Start, End, Birth Date, Member ID (as HealthTrio writes it, plan suffix and all: EN701G1H_BRG),
Product (the benefit plan, e.g. "HSO OHP Plus CCOA - HealthShare (CCOA)"), Code (the member ID without the suffix) and Note (empty when active; "No eligibility", "Not found in HealthTrio",
"Listed more than once", "Also listed: ..." for another non-dental plan, or an error), dates as real dates; pasted
IDs get a fresh workbook. The
check runs in the background with its progress on the page, pauses when HealthTrio wants a sign-in (Continue
picks it up where it stopped, after a restart too), and Stop, Download the workbook and Delete sit on each check.
Jobs and their workbooks are kept in `%USERPROFILE%\.irco-tools\ohp-check\` until deleted here, since they hold
member IDs and names. Needs `openpyxl` (in requirements.txt).

### MCHD batch

`/mchd` replaces the "MCHD Appointment Creation" Google Sheet and its Katalon Recorder scripts
(`localapp/mchd.py`, `localapp/healthtrio.py`, `webapp/static/mchd.js`).

1. **Drop the county's Interpreter Scheduling report** (screenshots or PDFs). It's read like Table from
   image, and each row gets a planned booking. The interpreter's times are 15 minutes before the visit,
   for at least 75 minutes (the visit's length + 15). The plan also carries the clinic's details
   (department, cost code, address, phone, requester), the subject flags (Reminder Call Needed,
   Extended Duration, gender, Next Day Request, Requesting …) and the sheet's checks: interpreter start
   between 6:45 AM and 6:45 PM, a 7-digit MRN, the language is one IRCO covers, and the Medicaid ID's shape.
   A field the scan wasn't sure of shows in the row's details with its piece of the report image. Click
   "Looks right" to clear the flag, pick one of the scan's other readings, or fix it in its box. Clicking
   any field in the details shows its piece of the report too. "Report as text", under the table, shows
   every column as read, including Appt Notes and Permanent Comments, for copying names into a row's
   Requested interpreter box. "Copy all for Google Sheets" copies it.
2. **Check coverage in HealthTrio.** "Sign in to HealthTrio" starts your installed Chrome as an ordinary
   window with its own profile (`%USERPROFILE%\.irco-tools\healthtrio-chrome`) and a local debugging port.
   Sign in there (password and two-factor code), then leave the window open. HealthTrio is behind
   Cloudflare, which turns away python `requests` and browsers started by automation tools, so the app
   connects to that window only after you've signed in. Each lookup is then a few plain page requests
   made from inside the HealthTrio tab: its own Eligibility search, by Medicaid ID as of the visit date,
   else by last name and birth date, then the chosen plan's detail page. That takes about 2 s. A dental
   clinic needs a dental plan. When HealthTrio's session ends, sign in again in the same window. Edge
   can't be used: IRCO's Edge policy (RemoteDebuggingAllowed = 0) forbids it.
3. **Create the ready ones.** Rows with an active plan go on CareOregon Networks (CareOregon Priority,
   or Medical (non-certified) for the languages the old script listed); the rest go on Multco Health
   Division (Multco Priority), billed to the clinic's cost code. Each row goes through New appointment's
   own build: the same payload, the same duplicate check (shown first) and the same broadcast. ASL is
   created but not broadcast. A row with a problem can be fixed in its details, or opened in New
   appointment.

**Groups** (the sheet's old "Group" column) give back-to-back appointments to one interpreter. "Suggest
groups" puts together visits on one day, at one address, in one language, with the same gender need,
where each visit starts after the one before ends and no more than 60 minutes later. ASL rows and rows
with a requested interpreter aren't grouped. You can change any row's group in its details. On Create, a
group's first appointment is broadcast and the rest are created held back, with Boostlingo's
auto-broadcast off. While it runs, IRCO lookup checks every 30 seconds:
- once the first is Scheduled, the rest are offered to that interpreter only;
- if nobody takes the first within 10 minutes (`IRCO_GROUP_LEAD_MINUTES`), the rest go to everyone;
- if that interpreter turns one down, or doesn't take it within 10 minutes (`IRCO_GROUP_OFFER_MINUTES`),
  that one goes to everyone.

Groups are listed on the Broadcasts page, with "Broadcast the rest now". They're kept in
`%USERPROFILE%\.irco-tools\groups.json`: appointment numbers, days, times, clinics and languages, but no
patient details.

Nothing else about appointments is stored: the rows live in the page. HealthTrio's cookies stay in that
Chrome window's profile, as in any browser. Needs `playwright` (in requirements), which connects to the
installed Chrome, with no browser download.

