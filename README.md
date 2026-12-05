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
- `.env.example` – template for credentials/config; copy to `.env` (never committed)
- `output/` – files scripts write (ignored by git)

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Then copy `.env.example` to `.env` and fill in the values you have.

## IRCO lookup (on this computer)

Look up a Boostlingo appointment from the number in its "1234567890123 - Created" email, without
copying the email anywhere. Emails stay in Gmail; appointment details are fetched live from
Boostlingo, shown, and not saved.

- **Start**: double-click `Start IRCO tools.bat` (or the IRCO tools desktop shortcut), or run
  `python localapp/run.py`. It serves http://127.0.0.1:8765, answers only this computer, and opens
  the browser. Close the window to stop it.
- **From Gmail**, two ways (the home page has the steps):
  - **IRCO lookup button** (a bookmarklet; works in Edge): selected text (a number, email address or
    name) is looked up as is; a "… - Created" email opens that appointment; any other email opens
    **Who sent this?** for the senders' addresses and other addresses in the conversation (IRCO and
    no-reply addresses are skipped). It shows a message on errors. An **IRCO test** button checks
    whether the browser runs bookmark buttons at all.
  - **Address-bar shortcut**: a site search with keyword `irco` and URL
    `http://127.0.0.1:8765/lookup?n=%s`; copy the number or subject, then `irco` + space + paste + Enter.
- **Login**: `BOOSTLINGO_EMAIL` and `BOOSTLINGO_PASSWORD` from the project's `.env`. The sign-in token
  is kept in memory only.
- **Reads, plus one deliberate write**: the app issues Boostlingo searches and reads; the only writes are
  the New appointment page's **Save to Boostlingo** button and the `/save` page, each after a confirm
  step (plus the broadcast those can send right after a save, when its box is ticked). After a save the
  New appointment page lists each created appointment and gives a copy box of `NUMBER MM/DD/YYYY` lines
  for the reply or the tracker. Everything else accepts only GET requests.
- **Who sent this?** (`/find`): for each email address, the client account(s) and requester profile it
  belongs to (`GET /api/web/clients/client?q={searchString: email}`, then
  `GET /api/web/appointment/clients?q={id: account, searchString: email}`) and their recent
  appointments (`POST /api/web/appointment/appointments {"search": email}`), with links to the details
  here and to Boostlingo, where **Clone** is in the appointment's menu. With no exact match it shows
  accounts and past requesters at the same organization (not for gmail.com and similar), or matching a
  name.
- **Contact search**: type a person's name (e.g. "Jane Example") in the lookup box. It finds requesters
  whose name contains every word, in the accounts that match the name or where that name has booked,
  and shows their email, phone, contact details, account and status, with all their appointments
  (found by both name and email search). Also used when a sender's email address has no exact match.
- **Address search** (`/address?q=…`, or type an address in the lookup box): saved locations at that
  address and which accounts they belong to (`GET /api/web/zones/locations`), plus every booking there
  in the last 12 weeks (4, 26 or 52 selectable) and next 4, grouped by account with requesters.
  Boostlingo's text search ignores locations, so bookings are read a week at a time (its limit) and
  matched here on house number and street, ignoring St/Street, SE/Southeast etc. and city/zip.
  The weeks read are kept in memory for 10 minutes so repeat searches are instant; nothing is saved.
- **Searches** use `POST /api/web/appointment/appointments {"search": …}` without `tabularMode`: about
  10x faster and not capped at 200 results.
- **Day view** (`/day?date=YYYY-MM-DD`, "Day view" in the header): every booking on one day (Pacific
  time), grouped by hour, with subject line, time and length, language, type, account, place,
  assigned interpreters and status, colour-coded (orange = needs attention: draft, new, broadcasted or
  confirm interpreters; green = scheduled, in progress or completed). Counts double as filters; also
  filter by language, type, account or text. Canceled and archived are hidden unless chosen. Uses
  `POST /api/web/appointment/appointments {start, end}` without `tabularMode` (much faster, and only
  assigned interpreters); Boostlingo matches whole dates, so results are filtered to the chosen day.
  **Duplicate bookings**: two active bookings on the same account that name the same person (the
  consumer) are tagged on each other. Overlapping or starting within an hour is a red "Possible
  duplicate"; an overlapping ASL/CDI pair, or titles that cite each other's number, is a neutral
  "Team booking"; the same person later that day is a muted note. Group names ("Multiple students")
  are ignored, since on the clinic accounts same-language, same-clinic, overlapping bookings for
  different patients are normal. The "Flagged" count filters to tagged bookings, and each tag links to
  the other booking. **Time and mode checks** (`localapp/checks.py`, shared with the New appointment
  page) tag each active booking: under 1 hour, over 5 hours (except whole-day accounts), a start before
  7 AM or at/after 8 PM, a long Simultaneous booked once, a time in the subject that isn't the booking's,
  a meeting link on an onsite booking, a third-party virtual whose subject doesn't say where the link is,
  and a telephonic booking that doesn't say who calls whom. The same rules add to the New appointment
  page's warnings, where the description and PM notes are checked too (a third-party virtual with no
  link at all). **Broadcast checks**: a New or Draft booking that starts within 3 days (warning) or was
  created over 2 days ago (note) is tagged "Not broadcast yet" with its age; a subject that requests an
  interpreter by name ("requesting Tommy Nguyen or Phuc Dam") is checked against who is assigned, and
  while still broadcasted reminds you to check it went only to them. The New appointment page warns when
  the subject names an interpreter but the Requested interpreter box is empty and Broadcast is on.
  **Address and subject checks**: an onsite address with no street number (picked by place name), a
  request that mentions "apt 405" or "#30" while the address's second line is empty, "bonus" twice in
  the subject, and a consumer name under three letters ("CR" is accepted as a placeholder). On the New
  appointment page only, where the description is visible: a school conference without a parking note,
  a Multco Preschool & Early Learning booking without its billing code, an IRCO program booking without
  a project or program name, and a vendor (Propio, Singing Resource) request without a contact number.
  **Late cancellations** (shown under Canceled or Everything): a booking canceled inside the 24-hour
  policy (48 for ASL and CDI) says how long before the start it was canceled and who was assigned, as a
  reminder to close it with fees and send the cancel-with-pay email; canceled after the start is a warning.
  Edits can't be checked this way: the appointment list carries no edit time.
- **Automated or manual**: each appointment page says who created it and when, from
  `GET /api/web/appointment/history/{id}` (the first "Created" or "Created as clone" event). A creator
  name containing "Arvin" or "Automation" (any case) is flagged **Automated booking**; anyone else is
  **Manual booking**.
- **Subject lines** (the appointment title staff see) are shown on lookups, sender results and the day view.
- **New appointment (mirror)** (`/new`, "New appointment" in the header): Boostlingo's *New Appointment*
  form rebuilt here, section for section (Account, Communication Type, Language, Client & Account,
  Consumer, Date & Time, Location, Rates, Options & Notes, Preview), from the same reads the real form
  makes: the account's settings (`GET /api/web/appointment/client-company/{id}`: timezone, native
  language, default service type, auto-broadcast/confirm), its form definition
  (`GET /api/web/forms/form/appointment/{id}`: which sections show, what's required, and the account's
  own questions such as MRN or Billing Code), its allowed service types and communication types
  (`GET /api/web/list-policy/company-policy/1` and `/2`), requesters (`GET /api/web/appointment/clients`),
  consumers (`GET /api/web/consumers/consumer`, by name), saved locations and the dictionaries.
  Pick the account and fill the form: the Preview card updates as you type (the page's own script,
  `webapp/static/newform.js`, asks `GET /new.json` for the same form state the server renders) and
  shows the booking as Boostlingo's own preview does, what's still missing, and the exact
  `AppointmentSaveModel` the real form would `POST` to `/api/web/appointment/appointment-edit`.
  What Boostlingo shows or hides depending on other answers is mirrored with the same rules, applied
  by the server and by the script alike: Onsite reveals the onsite type and offers saved locations
  (required); telephonic and video calls add an Invite List and per-call payment options and ask for
  an address or place instead; the Consumer block asks for the consumer type first, then shows the
  details (a search fills them from an existing consumer); Daily/Weekly/Monthly recurrence shows
  Boostlingo's restriction, count/until, interval, weekday, day-of-month and week-of-month settings;
  "Override pay" reveals rate, time unit, rounding, direction and minimum; a Special priority reveals
  its text box; only the appointment types Boostlingo offers (New/Initial, Follow-Up) are listed.
  **Several dates and more bookings** make many appointments at once, something Boostlingo's own
  form can't do. The Dates box takes one or more dates (shown as chips; the date picker adds one,
  **+1 week** adds the week after the latest), one appointment per date. Each **More bookings** row
  shares everything on the page except its dates, time or language (blank cells mean "same as the
  first booking"), and also takes several dates. **Copy** on the first block or on a row starts a new
  row with the same times and language and no dates. **Copies** on the first block or a row makes that
  many identical appointments per date (nine interpreters for one session = Copies 9); the preview
  shows one line with "× 9" and the Save button counts every appointment. The preview lists every booking and the payload
  becomes a list, one `AppointmentSaveModel` per appointment. **Save N to Boostlingo** (in the Preview
  card, enabled once nothing is missing) asks you to confirm, then creates each appointment with
  `POST /api/web/appointment/appointment-edit` and lists what was created, with links to Boostlingo and
  to the lookup here. Copied a payload earlier? `/save` takes the pasted JSON (one appointment or a
  list), shows a summary, and creates it after you confirm. Every appointment created from here is
  recorded in `%USERPROFILE%\.irco-tools\saved.jsonl` (time, Boostlingo number, account, start,
  subject, language) and listed, newest first with links, on **Saved** in the header (`/saved`).
  A saved booking that wasn't broadcast at the time has a **Broadcast** button there (`POST /saved/broadcast`):
  it first reads the appointment in Boostlingo and sends only when it is still New (or Draft approval),
  nobody has been invited and it hasn't started; one already broadcast there by hand, scheduled,
  confirmed or canceled is left alone and the row says what Boostlingo shows. Otherwise it invites the
  eligible interpreters the way the box next to Save does, and the count is written to the record.
  **Edit** next to a subject on the same page changes it in Boostlingo (`POST /saved/subject`), with a
  one-click `+$1hr Travel Pay | ` prefix for the forgotten travel pay. It saves exactly what Boostlingo's
  Update Appointment form posts: `GET appointment-edit` trimmed to the form's shape (`edit_payload` in
  `boostlingo.py`; posting the loaded object back as it is gets a bare HTTP 500), with the suggested priorities
  from `matching-priority` and the required custom field "Will this meeting be recorded?" defaulting to
  "No this meeting is not recorded" when unset. Interpreters and invitees are not part of that payload; the
  appointment is read again afterwards and the row says what Boostlingo has, flagging any other field that moved.
  **Under 1 hour**: a booking shorter than IRCO's one-hour minimum gets a red warning in the preview,
  on its line in the bookings list and on the confirm step (it still saves as is). The intake skill
  and the pasted-request path book an hour from the start time instead (7:30–8:00 PM becomes
  7:30–8:30 PM) and say so. Two more red warnings follow the same pattern: a **Simultaneous** booking
  (onsite type Simultaneous, or "simultaneous" in the subject for Zoom work) longer than 1.5 hours
  takes two interpreters, booked as Copies 2 with "(2 interpreters)" in the subject, so the page warns
  when Copies is 1 or the subject lacks it; and **Number of interpreters** set to anything but 1 warns
  to use Copies instead, since IRCO books one appointment per interpreter. A missing **Requestor** is
  a warning of the same kind rather than a block: Boostlingo saves without one, and rare bookings have none.
  **Possible duplicates**: as the account, dates or times change, the page asks Boostlingo for the
  account's other appointments on each new appointment's day (canceled ones aside) and lists them in
  an amber box above the Save button, with time, language, requester, status, assigned interpreters,
  subject and a link; a match in the same language that overlaps or starts within 2 hours is marked as
  likely (others fold away under "N other appointments that day"), same-requester ones first. Saving while
  that box shows means saving anyway; if the check only completes at save time, the save stops once
  with the list and asks again. The `/save` page runs the same check on its confirm step. This is for
  the case where a requester sends the same job twice, perhaps at a slightly different time.
  A failed save logs Boostlingo's answer and the payload to `lookups.log`. Consumer first and last
  names are limited to 45 characters each in Boostlingo (a longer one gets a bare HTTP 500); a combined
  name that's too long for First name alone continues in Last name at a word break, with a notice.
  **Broadcast after creating** (a box next to the Save button, also on `/save`, and `broadcast: true` in
  the intake skill's request) does what you would otherwise do in Boostlingo's Add interpreter dialog:
  right after each appointment is created it reads the dialog's roster
  (`GET /api/web/appointment/interpreters?q={appointmentId, pageSize: null}`), drops every interpreter
  flagged `blacklisted` (banned for that account), keeps only the `whitelisted` ones when the account
  has a broadcast-only rule, and invites the rest with `POST /api/web/appointment/action`
  `{appointmentId, action: 2, actionInterpreterIds}` (action 2 = InterpretersAssigned, the dialog's
  Broadcast button; 43 would be Quick schedule). Interpreters with a conflict at that time are invited
  as Boostlingo's own "select all" does. The result line says how many were invited and how many
  banned were skipped (hover for the names); the Saved page keeps the count.
  **Broadcast later**: next to the box, "Later, at" with a time (default the next 8:00 AM Pacific;
  `BOOSTLINGO_BROADCAST_HOUR` in `.env` changes the hour) queues the broadcast instead of sending it.
  Boostlingo has no delayed start of its own (its auto-broadcast only has a batch size and interval), so
  the queue lives in `%USERPROFILE%\.irco-toolsroadcasts.json` and IRCO lookup sends each one at its
  time while it is running; closed at the time, it sends as soon as it is started again, after
  checking the appointment is still New (one broadcast by hand or scheduled meanwhile is skipped, not
  doubled). **Broadcasts** in the header lists what is waiting, with Send now and Cancel, and what went
  out. A name in **Requested
  interpreter** (or `requested_interpreter` in the skill's request) narrows the broadcast to the
  roster entries matching it, several names separated by "or", "and" or commas, matched word by word
  without accents or case ("Jose" finds "José Pérez"); a name nobody matches, or only a banned
  interpreter, invites nobody and says so, so you can sort it out in Boostlingo.
  The service type refills its classifications and the consumer box searches as you type. Start and
  end times are dropdowns in 5-minute steps written like "9:05 PM" (type to filter; "Other time…"
  opens an exact time box); end time and duration follow each other, whichever was edited last
  winning. Long lists (languages, timezones, requesters, times) are comboboxes: one field to type in,
  with the matching entries listed beneath it. Rates show one choice per party (standard, daily or
  override) and reveal the override details only when override is chosen. The fields the scheduler
  always fills in (Language To, Requestor, Subject, Consumer, Dates, Start and End, Location, Requester
  Tel # and Description) carry an amber edge that turns green once filled; "Scheduler's Initial" is
  prefilled from `BOOSTLINGO_SCHEDULER_INITIALS` (default JB).
  **Location** works like Boostlingo's: type, then pick from the suggestions (the account's saved
  locations first for onsite work, then real addresses); typed text alone is never used as an address.
  Addresses come from Google Places when `GOOGLE_MAPS_API_KEY` is in `.env` (the same lookup, place
  ids and coordinates Boostlingo uses; needs "Places API (New)" enabled on the key) and otherwise from
  the free US Census geocoder (complete US street addresses; a street without a city is tried in
  `BOOSTLINGO_PLACES_CITY`, default Portland, OR). The lookup runs on the server, so no key reaches
  the page. Without scripts the same page works with an **Update preview** button. The address bar always holds the current field values, so a filled-in
  form can be bookmarked as a template. Nothing is sent until you press Save and confirm. Not mirrored yet: recurring series, rate overrides, "Save to
  Locations for Account", Google-Places geocoding of a typed address.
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
   Extended Duration, gender, Next Day Request, Requesting …), a description that names nobody (a "Provider:" line
   and a bare "Family Contact:" number for the reminder call; the patient's name, birth date and MRN go in the
   form's Consumer only) and the sheet's checks: interpreter start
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

