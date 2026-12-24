# IRCO

Python scripts and tools for automating work at IRCO.

## Layout

- `scripts/` – standalone automation scripts, one file per task
  - `boostlingo_test.py` – read-only test of IRCO's Boostlingo scheduling system at
    https://irco.interpretmanager.com: signs in, then reads profile, dictionaries and appointments
  - `fill_model.py` – reads past bookings (reads only) and fits the Day view's risk-of-going-unfilled model
- `localapp/` – **IRCO lookup**: Boostlingo appointment lookup and a New appointment form that runs on
  this computer (see below). `app.py` builds the app, `pages/` has one module per page, `appointments/` what
  the app does with appointments apart from any page, `settings.py` every setting and file location,
  `core/` the helpers all pages share, `templates/` and `static/` what the browser gets
- `Start IRCO tools.bat` – starts IRCO lookup and opens it in the browser
- `tests/` – the tests (`pytest`); a fake Boostlingo answers them, so they never reach the network (see
  Working on the code)
- `CLAUDE.md` – the rules for changing this code with Claude Code, safety rules first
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
- **Light or dark**: every page has a light and a dark theme. Until you choose, the pages follow this
  computer's own setting (Windows: Settings, Personalization, Colors, "Choose your default app mode"). **Dark**
  or **Light** at the right of the header switches to that theme, and the choice is kept in that browser only
  (its own storage for this site, `irco-theme`; nothing is sent anywhere or written to the data folder).
  Choosing the theme the computer has anyway makes the pages follow the computer again. Sheets, report
  pictures and scanned pages are shown as they are in both themes.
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
- **What it writes to Boostlingo**: most of the app only searches and reads. It writes in three ways, each
  started by a button on a page (or, for a broadcast that was queued, by its time coming while the app runs):
  - it **creates appointments**: **Save to Boostlingo** on the New appointment page, the `/save` page and
    **Create** on the MCHD batch, each after a confirm step;
  - for a visit that has already happened it does **five things in a row**: **Create the ready ones** (and
    **Continue**) on Walk-in forms creates the appointment, puts the sheet's interpreter on it, marks it
    Completed, uploads the sheet as its signature and adds the Verified Signature tag, after a confirm step
    (see Walk-in forms);
  - it **broadcasts** them (invites interpreters): right after a save when that box is ticked, later from
    the queue or for an MCHD group (see Broadcast later and MCHD batch), and from **Broadcast** on the Saved
    page and **Send now** on the Broadcasts page;
  - it **edits the subject** of an appointment created from here: **Edit** on the Saved page;
  - it **sets a scheduling call's billing** to 15 minutes: right after the call is saved, and from **Set 15-min
    billing** on its details page once an interpreter has accepted (see Scheduling calls).

  All of it is sent from one function, `Boostlingo._write` in `localapp/boostlingo.py`, and with
  `IRCO_TOOLS_DRY_RUN=1` that function sends nothing (see Working on the code). After a save the New
  appointment page lists each created appointment and gives a copy box of `NUMBER MM/DD/YYYY` lines for
  the reply or the tracker, and an **Add to Watches** step for what it created (see Watches).
- **Who sent this?** (`/find`): for each email address, the client account(s) and requester profile it
  belongs to (`GET /api/web/clients/client?q={searchString: email}`, then
  `GET /api/web/appointment/clients?q={id: account, searchString: email}`; that requester search often
  misses an email address, so when it finds nobody the account's user list is asked instead,
  `GET /api/web/clients/users-list?q={companyAccountId: account, searchString: email}`, and the
  requester's record is then read by their name) and their recent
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
  time), one line each: the hour (on the first line of each hour), start, language and type, subject and
  account, the interpreters, and at the end the one thing to know (a possible duplicate, the risk of going
  unfilled, a warning or note, or else the state). An orange edge marks a booking that needs attention; on
  today a red "Now" line sits between what has started and what has not. Chips above the list (with their
  counts) choose what is shown; language, type, account and a search narrow it. They act at once, without
  reloading, and the address keeps them, with the booking picked (`&b=<number>`). Picking a line opens it in
  a panel beside the list (over it on a narrow window): times, state, the risk and why, the checks and flags,
  subject, type, account, requester, place, interpreters with their status, and its history (created by
  whom, each broadcast and how many were invited, declines, accepts, confirmations, an interpreter coming
  off it, a cancellation), read when the panel opens from `GET /api/web/appointment/history/{id}` through
  `/day/history/<id>.json`. Keys: ↑ ↓ or j k move, Enter opens the details page, / searches, Esc closes the
  panel, ← → go to the day before or after. Without scripts the chips are links and the filters a form. It opens on Needs attention: every active booking with no interpreter set yet
  (draft, new, broadcasted, confirm interpreters), and every active booking with a "Possible duplicate" tag or a
  check's warning or note below, whatever its state (this was a separate "Flagged" filter; `?show=flagged`
  still works). "Active" adds the rest, and canceled and archived are hidden unless chosen. Uses
  `POST /api/web/appointment/appointments {start, end}` without `tabularMode` (much faster, and only
  assigned interpreters); Boostlingo matches whole dates, so results are filtered to the chosen day.
  **Duplicate bookings**: two active bookings on the same account that name the same person (the
  consumer) are tagged on each other. Overlapping or starting within an hour is a red "Possible
  duplicate"; an overlapping ASL/CDI pair, or titles that cite each other's number, is a neutral
  "Team booking"; the same person later that day is a muted note. Group names ("Multiple students")
  are ignored, since on the clinic accounts same-language, same-clinic, overlapping bookings for
  different patients are normal. A possible duplicate is under Needs attention; a team booking or the
  later note only shows on its line (under Active), since a covered pair is fine. Each tag links to
  the other booking. **Time and mode checks** (`localapp/checks.py`, shared with the New appointment
  page) tag each active booking: under 1 hour, over 5 hours (except whole-day accounts), a start before
  7 AM or at/after 8 PM, a long Simultaneous booked once, a time in the subject that isn't the booking's,
  a meeting link on an onsite booking, a third-party virtual whose subject doesn't say where the link is
  (the team writes `Zoom: **LINK in description** (only use this link)`, or `(link to be provided)` until it comes),
  and a telephonic booking that doesn't say who calls whom. The same rules add to the New appointment
  page's warnings, where the description is checked too (a third-party virtual with no link at all).
  Only the subject and description are read: interpreters never see the PM notes, so a time or a link
  written there raises nothing. **Broadcast checks**: a New or Draft booking that starts within 3 days (warning) or was
  created over 2 days ago (note) is tagged "Not broadcast yet" with its age; a subject that requests an
  interpreter by name ("requesting Tommy Nguyen or Phuc Dam") is checked against who is assigned, and
  while still broadcasted reminds you to check it went to them first. **A first broadcast that stalled**
  (`localapp/appointments/first_wave.py`, today and later days): a booking still Broadcasted with nobody on it, that
  has waited longer than the "requested first" wait for how far ahead it starts (`BOOSTLINGO_REQUESTED_FIRST_STEPS`:
  1 hour the same day … 24 hours a week ahead), with no broadcast waiting for it on the Broadcasts page, is read
  (`GET appointment/appointment` and the eligible roster, `GET appointment/interpreters`, four bookings at a time). If
  fewer than half the eligible interpreters have been invited (who is left is worked out as "send to the rest" does:
  banned ones and, for a gender requirement, the other gender left out), it gets a warning and its line ends "Not sent to all": "Only
  female interpreters were invited (12), 2 days ago, and nobody has accepted. 31 other eligible interpreters haven't
  been invited." It names the preferred gender when the booking has one, the requested interpreter when the subject
  names one, or else how many were invited. It catches a requested-only broadcast whose interpreter never answered,
  a preferred-gender first wave nobody took, and a narrow broadcast made by hand in Boostlingo. The New appointment page warns when
  the subject names an interpreter but the Requested interpreter box is empty and Broadcast is on.
  **Address and subject checks**: an onsite address with no street number (picked by place name), a
  request that mentions "apt 405" or "#30" while the address's second line is empty, "bonus" twice in
  the subject, and a consumer name under three letters ("CR" is accepted as a placeholder). On the New
  appointment page only, where the description is visible: a school conference without a parking note,
  a Multco Preschool & Early Learning booking without its billing code, an IRCO program booking without
  a project or program name, a vendor (Propio, Singing Resource) request without a contact number, and an ODDS form
  note (e.g. "ODHS ODDS Form Required (ILB will email)") on an ODHS account that isn't ODDS: only ODHS ODDS (an ODHS
  account whose name has ODDS or Developmental Disabilities: the ODDS office, its Stabilization & Crisis Unit) needs
  the form, never Child Welfare, Aging & People with Disabilities, the Home Care Commission or other divisions
  (`checks.is_odds_account`). An ODDS account's form instead says the booking needs the ODDS form and that saving
  adds it to Watches (see Watches).
  **Late cancellations** (shown under Canceled or Everything): a booking canceled inside the 24-hour
  policy (48 for ASL and CDI) says how long before the start it was canceled and who was assigned, as a
  reminder to close it with fees and send the cancel-with-pay email; canceled after the start is a warning.
  Edits can't be checked this way: the appointment list carries no edit time.
  **Risk of going unfilled** (today and later days, once a model has been fitted): each booking that has
  been broadcast, has no interpreter and hasn't started ends its line with "High / Medium / Low risk · N%"
  (high from 70%, medium from 40%); its panel says "… risk of going unfilled" with the reasons that raise it
  most, and the summary under the date says how many are high. The chance comes from `localapp/fillrisk.py`, a logistic regression fitted on
  past bookings by `scripts/fill_model.py` and kept in the repository as `localapp/fill-model.json`, so every copy of
  the app (the shared copy included) shows the same estimates. That file holds the weights and how often each
  language went unfilled, by Boostlingo's language id; no names, appointment numbers or people's account ids. Its inputs are what the
  booking's history says as of now: time left before the start, time since the first invite, interpreters
  invited, declines, broadcast waves, interpreters who dropped out, edits; and the booking itself:
  language, account, type, day and hour, length, how far ahead it was made, whether it is a copy. Each
  language and account comes in as how often its past bookings went unfilled. To score, the page reads each such booking's
  `GET /api/web/appointment/history/{id}` (and the full record when the model uses its gender preference,
  city and the like), six at a time; nothing is stored. With no model file, nothing is read and no risk
  is shown.
  To fit or refresh the model, run these from the project folder. They only read, about 3,000 reads per month of
  bookings, three at a time. When Boostlingo answers "too many requests" (it does for full records at six at a time,
  on the same login the app uses), pull waits, and if that goes on it stops; running it again carries on:
  `.venv\Scripts\python.exe scripts\fill_model.py pull 2026-08-15 2026-12-14`
  then `.venv\Scripts\python.exe scripts\fill_model.py fit`. pull keeps what it read, names left out, in `fill-data\`
  in the data folder (it stays on this computer) and only adds what it lacks the next time. fit says how the model
  did on the latest three weeks before writing `localapp/fill-model.json`; commit and push it, and build the shared
  copy, to give everyone the new one. How Boostlingo records an unfilled booking, and what the model counts as one: the
  cancel reason "Declined, Unable to Cover" or the label "Unfilled" (state Archived), or archived by the
  system after its time with nobody on it. That includes bookings whose interpreter dropped out and was
  never replaced. A client's cancellation ("Not necessary now", "Same Day Cancellation") counts as covered
  if an interpreter was on it at the time, and is otherwise left out.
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
  `localapp/static/newform.js`, asks `GET /new.json` for the same form state the server renders) and
  shows the booking as Boostlingo's own preview does, what's still missing, and the exact
  `AppointmentSaveModel` the real form would `POST` to `/api/web/appointment/appointment-edit`.
  What Boostlingo shows or hides depending on other answers is mirrored with the same rules, applied
  by the server and by the script alike: Onsite reveals the onsite type and offers saved locations
  (required); telephonic and video calls add an Invite List and per-call payment options and ask for
  an address or place instead; the Consumer block asks for the consumer type first, then shows the
  details (a search fills them from an existing consumer). "Can Contact?" starts ticked, since the
  interpreter makes the reminder call; untick it when the request says the client must not be
  contacted (picking an existing consumer does not untick it); Daily/Weekly/Monthly recurrence shows
  Boostlingo's restriction, count/until, interval, weekday, day-of-month and week-of-month settings;
  "Override pay" reveals rate, time unit, rounding, direction and minimum; a Special priority reveals
  its text box; only the appointment types Boostlingo offers (New/Initial, Follow-Up) are listed.
  The account's own questions go into the payload's `fieldData`; a one-answer (dropdown) question such
  as "Will this meeting be recorded?" is sent as one option id, which starts at "No this meeting is not
  recorded". (Boostlingo drops a list of ids for such a question without an error, so bookings saved
  before 2026-12-15 showed it unanswered unless they were edited afterwards.)
  **Local notes**, at the end of Options & Notes, are for the scheduler only: they ride in the page's
  address like every other field but are never put in the payload. Saving keeps them with each booking's
  line in `saved.jsonl` (`local_notes`, left out when empty), and **Saved** shows them folded under the subject.
  A pasted request's `notes` (the travel calculation, a CareOregon billing code) fill Local notes;
  Notes for PM, which Boostlingo stores, holds only what is typed into it (or a copied payload's own notes).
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
  subject, language, the form's Local notes and its Don't invite list) and listed, newest first with links, on **Saved** (under History in the header; `/saved`).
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
  **Scheduling calls**: some requests are for a phone call before a meeting, not for the meeting: the interpreter
  calls the family so they can pick one of the offered times (or agree to a new date), then emails or calls IRCO
  with the answer, and the meeting is booked afterwards. Such a call is booked Telephonic for 15 minutes, the one
  exception to the hour minimum, with the fixed subject `***REq. scheduling call 15 mins only*** | Interpreter please
  contact the family to have them select a date/time (location sometimes asked) then call or email IRCO ILB with
  results (see description box for full message)`; that subject is what marks one everywhere
  (`core.text.is_scheduling_call`). The description carries the family's number, an `_Instructions:` paragraph with
  the offered times and the meeting's place, and a `Script:` for the call, naming nobody. The intake skill and the
  Intake page's reading recognise such a request and write it so (no "Interpreter please call requester" line, no
  reminder tag; with no length given the paste gives 15 minutes), and the page raises no under-an-hour warning for
  it. IRCO bills the account and pays the interpreter 15 minutes for it: after it is saved, the account's rate on
  the appointment's invoice gets a 15-minute minimum and rounding of 30 minutes or an hour becomes 15 minutes, the
  rate itself unchanged (`GET /api/web/appointment/invoice/{id}`, then
  `POST /api/web/appointment/invoice/{id}?q=null {rateInvoice, scheduledCall...PaymentOption}` as the Invoice
  tab's rate dialog does; the invoice is read again to check). An interpreter's invoice exists only once someone
  has accepted, so their pay is set later: from Watches, which says when someone confirms (the saved call is
  watched on its own), or from the appointment's details page (`/lookup?n=`): a scheduling call shows a
  **Billing** card whose **Set 15-min billing** says what it will change, then sets the account's and every
  interpreter's rate (`POST /lookup/billing`, the interpreter's at `appointment/invoice/{id}/{appointmentInterpreterId}`).
  Boostlingo's history shows each change as "Rate has been changed". Nothing is kept on disk beyond a line in the
  lookup log.
  **Requester's phone**: the account's phone question ("Requester Tel #") takes a phone number and nothing
  else, although Boostlingo itself accepts any text there: ten digits with an area code written any usual
  way, an extension as `x12`, a foreign number with `+` and its country code, and two numbers separated by
  "or". Anything else is not sent, shows as still needed in the preview, and Save refuses it. Under the box
  the page lists the numbers the chosen requester gave on their latest appointments, one click to use one
  (`GET /new/requester-phones.json`: a search by the requester's name,
  `POST /api/web/appointment/appointments {"search": name}`, then `GET /api/web/appointment/appointment` for
  each of their latest 12, because the list does not carry the answers). It is looked up when the requester is
  chosen, never while typing.
  **Apartment, unit, suite or room**: the Apt/Suite/Room # box is saved as the address's second line
  (`location.addressLine2`), which is where Boostlingo's own form puts it and the only place Boostlingo keeps
  it. A location's `suite` property is not stored; this app sent the box there until 2026-12-08, so a unit
  typed before then was not saved. An address is matched to a place on the map and the place has no apartment,
  so a unit written with the street is moved into the box rather than lost: one typed into the address box
  (when the suggestion is picked), one inside a pasted request's `address`, and, on the Intake page, one the
  email writes right after the address when the reading left the box empty. The page says so each time.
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
  **Broadcast after creating** (a box next to the Save button, also on `/save`) does what you would
  otherwise do in Boostlingo's Add interpreter dialog. On the New appointment page the box is ticked to start
  with, on a fresh form, a pasted request and a link alike; untick it to save without broadcasting
  (`broadcast: false` in the intake skill's request unticks it). The box's state always travels with the form,
  so a save never broadcasts on a default alone. On `/save` and in the MCHD batch nothing changed. Ticked,
  right after each appointment is created it reads the dialog's roster
  (`GET /api/web/appointment/interpreters?q={appointmentId, pageSize: null}`), drops every interpreter
  flagged `blacklisted` (banned for that account), keeps only the `whitelisted` ones when the account
  has a broadcast-only rule, and invites the rest with `POST /api/web/appointment/action`
  `{appointmentId, action: 2, actionInterpreterIds}` (action 2 = InterpretersAssigned, the dialog's
  Broadcast button; 43 would be Quick schedule). Interpreters with a conflict at that time are invited
  as Boostlingo's own "select all" does. The result line says how many were invited and how many
  banned were skipped (hover for the names); the Saved page keeps the count.
  **How many, before saving**: "Save N to Boostlingo" opens the confirm step, which also says about how many
  interpreters the broadcast would invite (`GET /new/broadcast-preview.json`, reads only; nothing is created to count
  them). Boostlingo lists who is eligible only for an appointment that exists (its own form shows nobody before
  saving), so a booking in the same language and translation type within 14 days either side of today stands in
  (`POST /api/web/appointment/appointments {start, end}`): the latest on the same account, else the latest on any
  account, with that account's bans and broadcast-only rule left aside and the line saying this account's aren't
  known. Its roster is read as above, plus the interpreters already on it (the roster leaves those out;
  `GET /api/web/appointment/appointment`), and the same rules applied: banned left out, a broadcast-only rule, the
  placeholder below, the gender preference, a requested interpreter and what everyone else gets. The line names the
  booking it went by. Nothing like it at all: it says how many interpreters Boostlingo lists for the language instead. Several dates of one kind share a line;
  rows that differ in account, language, type or gender preference get one each. Conflicts at the time aren't
  counted (they are invited anyway), and the count can differ from the real one when interpreters change.
  **On-demand Reservations** is a placeholder, not a person (`PLACEHOLDERS` in `interpreter_names.py`). It is
  never in a broadcast to everyone eligible, in any step: a save's broadcast, a queued or "rest" one, Saved's and
  Intake's Broadcast, the MCHD batch's groups (a group whose first appointment it took is not offered to it; the
  rest go to everyone). It is invited only when you name it in full in Requested interpreter; a near spelling or
  part of the name never finds it, there or in the picker. When it is the only one eligible (or the only one left
  for "everyone else"), nobody is invited and the result says so in red, "Created, but not broadcast: Nobody is
  eligible but On-demand Reservations...", so you can invite it in Boostlingo if it is one of its special cases.
  A broadcast-only rule that names it alone is flagged the same way rather than widened to everyone.
  **Gender preference**: with nobody requested by name, the appointment's gender preference shapes who is
  invited. **Male Only** or **Female Only**: Boostlingo's eligible list is narrowed further to drop anyone whose
  profile names the other gender (one whose profile names none stays), here and in the later step after a
  requested interpreter. **Male Preferred** or **Female Preferred**: that gender is invited first, and everyone else
  eligible later, on the same wait as a requested interpreter's below (a queued "rest" broadcast on the Broadcasts
  page, dropped once someone takes it). When nobody of that gender is eligible, or everyone is, all are invited at
  once. The eligible list doesn't carry gender, so each interpreter's profile is read
  (`GET /api/web/profile/profile-details/{id}`, a few at a time) and kept in memory while the app runs; when
  profiles can't be read, everyone eligible is invited and the result says so. A requested interpreter takes the
  place of the gender step: they are invited first, then everyone else (of the required gender, if one is).
  **Broadcast later**: next to the box, "Later, at" with a time (default the next 8:00 AM Pacific;
  `BOOSTLINGO_BROADCAST_HOUR` in `.env` changes the hour) queues the broadcast instead of sending it.
  Between 6:00 PM and 8:00 AM Pacific a new form starts with "Later, at" chosen, so nobody is invited at
  night unless you pick "Right after saving" (`BOOSTLINGO_BROADCAST_EVENING_HOUR` changes the 6:00 PM).
  Boostlingo has no delayed start of its own (its auto-broadcast only has a batch size and interval), so
  the queue lives in `%USERPROFILE%\.irco-tools\broadcasts.json` and IRCO lookup sends each one at its
  time while it is running; closed at the time, it sends as soon as it is started again, after
  checking the appointment is still New (one broadcast by hand or scheduled meanwhile is skipped, not
  doubled). **Broadcasts** (under History in the header) lists what is waiting, with Send now and Cancel, and what went
  out. **Requested interpreter**: a full name in that box (or `requested_interpreter` in the skill's
  request; several names separated by "or", "and" or commas) is matched to Boostlingo's own interpreters as
  soon as it is there (`GET /new/interpreters.json`): under the box, each name shows the active interpreter it
  means, or a choice of the closest ones, with "Picked", "Choose one" or "Not in Boostlingo". Names are
  compared word by word without accents or case, a near spelling counting ("Shaima" finds "Shayma Example",
  "Sofia Exampel" finds "Sophia Binh Example"); a name is picked only when one interpreter fits clearly better,
  or when only one of several equally close is listed for the booking's language, and otherwise left for you
  to choose. **A first name that fits several** ("Ana" fits every Ana) is settled by the requester's own past
  bookings when the form has a requester: the interpreters the appointment list shows on each of their bookings in
  this account (one search by the requester's name, `POST /api/web/appointment/appointments {search}`, kept for 10
  minutes; no other reads) are counted, and among the equally close names the one who was on them is picked, or the
  one on at least twice as many as the next. Beside the pick: "picked Ana Example, who was on 50 of this requester's
  bookings, the latest Mon, Dec 14", and each choice in the list says how many of theirs it was on. About as many
  for two of them: left for you to choose. History never outweighs a closer name ("Ana Two" still picks Ana Two).
  The Don't invite box doesn't use it. The intake skill's check does the same:
  `intake.py --interpreter "Ana" --language Spanish --account "<account>" --requester "<email>"` prints the pick and
  how many of the requester's bookings each choice was on. The list is IRCO's active interpreters (`GET /api/web/account/data` for IRCO's company, then
  `GET /api/web/company-users/users/{company}` in pages of 1000, all and for the language; locked accounts
  left out), kept in memory for 6 hours. The picks (Boostlingo ids) go with the form as `requested_ids`, are
  kept with a queued broadcast (`requested_ids` in `broadcasts.json`) and in the Saved record, and the
  broadcast invites exactly them; a picked interpreter who isn't on the appointment's eligible list is named
  as not found. Without picks (an Intake broadcast, an older saved entry, a name nobody picked), the name is
  matched against the appointment's eligible list: every word of the name a word of theirs or the start of
  one ("Jose" finds "José Pérez"), else the one interpreter whose name is clearly closest, which the result
  names as "matched by a close spelling". The matching interpreters are invited whether or
  not they are banned for the account, because the requester asked for them; if Boostlingo itself refuses
  a banned one, the others requested are still invited and the result says so. What everyone else gets is
  one of two things. **First** (the usual): the requested interpreter is invited now, and everyone else
  eligible (banned skipped, a broadcast-only rule kept, the ones already invited left out) later. How much later
  depends on how far ahead the appointment is, in calendar days from the first broadcast to the appointment's
  day in its own zone: 1 hour the same day, 3 hours the next day, 6 hours 2–3 days ahead, 12 hours 4–6 days
  ahead, a full day a week or more ahead (`BOOSTLINGO_REQUESTED_FIRST_STEPS`, "days:hours" pairs,
  `0:1, 1:3, 2:6, 4:12, 7:24`). A time that falls at night (the same hours as above: from 6:00 PM until 8:00 AM
  Pacific) waits for 8:00 AM, unless that is less than 2 hours before the appointment starts, when the night time
  stands. The form's "First" choice and its summary say the wait for the bookings on it, and the summary says when
  one is held to the morning; hover the choice for the whole rule. That second step is a queued broadcast on the Broadcasts page, where it
  can be sent now or canceled; when its time comes it goes out only while nobody has taken the appointment
  (still New or Broadcasted), and an appointment that starts before then gets everyone at once. **Only**:
  nobody else is invited. Which one applies is set by the appointment's language: every language is First
  except those listed in `BOOSTLINGO_REQUESTED_ONLY_LANGUAGES` in `.env` (names as Boostlingo lists them,
  comma-separated). The form shows which is usual for the chosen language and lets you pick the other for
  this booking. A name nobody matches invites nobody at first and says so, so you can sort it out in
  Boostlingo; with First the others still follow at their time. **Don't invite**: the box under Requested
  interpreter takes the names a request says must never get the job (a conflict of interest; the request block's
  `excluded_interpreters`, a name or a list, fills it, and Intake's reading of an email does too). Each name is
  matched like a requested one, with the Boostlingo interpreter it means shown under the box ("Not in Boostlingo"
  when nobody active has it). Those interpreters, by the ids picked and by the names (a close spelling counts, so
  one too few is invited rather than the wrong one), are left out of every broadcast of the booking: the one right
  after saving, one set for later, the "everyone else" step, the Saved page's Broadcast, and the count before
  saving; a requested interpreter on the list isn't invited either. The list is kept with the booking's line in
  `saved.jsonl` (`excluded`, `excluded_ids`), which every later broadcast reads, and Saved shows it; the result line
  says who was left out. The Day view's "Not sent to all" check doesn't count them as still to invite. Bookings
  made elsewhere (a requester's own on Intake, the MCHD batch) have no list. The Saved page's **Broadcast** and the
  Intake page's broadcast of a requester's own appointment follow the same rule, going by the name given when
  the appointment was saved or, failing that, the names after "Requested:" in its subject. A subject names a
  requested interpreter by first name only ("Requested: Shayma"); a pasted request whose subject carries a
  full name has it shortened, and the full name kept in the box.
  **The requester's phone in the description**: the description's Requester line carries the same phone as
  the phone question. A pasted request that gives the number in only one of the two has the other filled
  (the page says so), and when a number is typed or picked on the form later, the preview warns that it is
  not in the description and **Add it** under the phone box puts it on the Requester line.
  **Telephonic: who calls whom**: a telephonic appointment says it in the subject and in the description,
  with the same sentence, `Interpreter please call requester at <phone> upon start time`, unless the requester
  asked for something else (they will call the interpreter, a dial-in or conference line), which then stands
  and nothing is added. In the subject it is a part of its own before "Requested:" and the reminder tag; in
  the description a line under the Requester line. A pasted request gets it when the requester's phone is
  known (the page says so, and says when there is no number to put in); on the form the preview warns and
  **Add it** under the phone box puts it in both; the subject and description proposed for an appointment a
  requester entered themselves carry it too.
  **The team's subject wording**: a pasted request's subject gets the reminder tag the team agreed on, a bare
  "Reminder Call Needed" becoming `Reminder Call Needed 1 day before meeting` (and an in-person request with no phone
  for the client or family, none on the consumer and no "Family Contact:" line, losing the tag: there is nobody to
  call; emailed requests prepared on the Intake page get the same), and a third-party virtual's subject
  gets `**LINK in description** (only use this link)` right after the platform ("Zoom for a parent meeting" becomes
  "Zoom: **LINK in description** (only use this link) | a parent meeting"), so interpreters use the requester's
  link and not Boostlingo's own join button. A subject that already says where the link is, or that it is still
  to come, or names no platform, is left as it is. The page says what it changed. The rest of the wording (short
  subjects; every MECP home visit `In person MECP home visit`) is the intake skill's and the Intake page's.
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
- **CareOregon coverage for the command line**: `python localapp/intake.py --coverage --ohp <OHP id> --date YYYY-MM-DD`
  (or `--last <last name> --dob YYYY-MM-DD` instead of `--ohp`, and `--dental` for a dental visit) prints a client's
  coverage on that date: status, how it was found, member name, birth date and ID, benefit plan and plan dates.
  By last name and date of birth it is given no first name, so check the member name it prints: siblings born the
  same day share both. It
  asks the running app (`POST /new/coverage`, the client's details in the body), which reads the HealthTrio window you
  are signed in to, the same lookup the paste box makes. Read only: it never starts the app, opens the HealthTrio
  window or signs in; when the app isn't running or HealthTrio isn't signed in it says so. Each check is a line in
  `lookups.log` (`skill:careoregon` and the status, no names).
- The site's content-security policy allows scripts only from the app itself (`script-src 'self'`);
  no inline code and nothing from third parties.
- **What's kept on this computer**, all in `%USERPROFILE%\.irco-tools` (`IRCO_TOOLS_HOME` moves it) and
  never in the repository. Several of these files hold names or appointment details:
  - `lookups.log`: one line per lookup or action (time, appointment number or the email addresses searched,
    outcome). A save that Boostlingo refused is logged with the payload it refused, which holds that
    appointment's details; a broadcast to a requested interpreter is logged with the name asked for. A
    HealthTrio session check that fails is logged once with its reason.
  - `saved.jsonl`: the appointments created from here (see the Saved page above), each with the requested
    interpreter's name, the Boostlingo interpreters picked for it (`requested_ids`), and whether they were to be
    invited first or only, when there was one; and the Don't invite list (`excluded`, the names as written, and
    `excluded_ids`, the interpreters picked for them), which every later broadcast of it reads.
  - `broadcasts.json`, `groups.json`: broadcasts waiting for their time (a broadcast for later, or everyone
    else's turn after a requested interpreter was invited first), and the MCHD batch's groups.
  - `watches.json`: the watched appointments (see Watches), with what happened to each; once an interpreter
    confirms, their name and email, and for a scheduling call the appointment's description (which carries the
    family's phone). Settled watches are dropped after two weeks.
  - `ohp-check\`: OHP check jobs and their workbooks, with member IDs and names, until deleted on that page.
  - `walk-ins\`: the walk-in sheets being entered, each with its file and the patient's details, until its
    appointment is finished; then only a line without the patient stays (see Walk-in forms).
  - `healthtrio-chrome\`: the browser profile of the HealthTrio window.
  - `dry-run.jsonl`: only in a dry run, what would have been sent to Boostlingo (see Working on the code).
  - `fill-data\`: the past bookings `scripts/fill_model.py` fitted the unfilled-risk model on (the model itself is in
    the repository). They hold event times, cancel reasons, labels, languages, accounts and cities, but no names,
    contacts or notes, and stay on this computer.
- **How it finds an appointment**: `POST /api/web/appointment/appointments {"search": <number>}`
  matches `accountUniqueId`, then `GET /api/web/appointment/appointment?q={"appointmentId": <id>}`
  returns the full record. The record leaves invited interpreters unnamed; their names are taken from
  the search's own row, which lists everyone. "Open in Boostlingo" links to
  `/ng/#/app/interpreter/viewer/appointment/<number>` (set `BOOSTLINGO_APP_ROLE` if your role's path differs).

### Watches

**Watches** in the header lists appointments being followed until something happens to them, so nobody has to keep
looking: an **interpreter confirms** it (it is Scheduled, with a Confirmed interpreter), it is **still unfilled** a
given number of hours before the start (24 by default), it is **canceled**, or **its status changes** from the one
it had when the watch was added (any change: broadcast, confirmed, canceled). Any watch can also carry a **reminder**,
a date and time (Pacific): if its event has not come by then, it moves to Needs you anyway, saying nothing has
happened yet and what the status is. "Nothing: just remind me" is a reminder alone, for an appointment someone else is
handling or a requester waiting for an update; it fires at its time whatever became of the appointment, and an
appointment can have several. A watch is added from the form near the top of the page (any appointment number,
what to watch for, the reminder, and a note to yourself of a few lines on what you are waiting for and what to do
then, up to 1,000 characters; the details page's **Watch** button fills in the number), from the New appointment page right after a save (**Add to Watches** under
the created numbers: what to watch for, the hours and the note, for every appointment that save created at once; in
a dry run nothing was created, so there is nothing to find), and a scheduling call (see New appointment) is watched
on its own once it is saved. So is an **ODHS ODDS booking**, for its ODDS form, which you email the interpreter: saving
one from the New appointment page adds a reminder (the New appointment page says so before saving, and the save's
result line says when) for 9:00 AM Pacific on the last weekday before the booking's day (the Friday for a Monday;
at once when that has passed). When it comes up it names the interpreter who confirmed, reads their email from their
profile and drafts the email ("ODDS form for appointment …", "Attached is the ODDS form for this appointment.";
attach the form in the mail window). Nobody confirmed yet: it says so, and **Edit or remind me later** puts it off. A
canceled booking ends it. While IRCO lookup runs, a timer reads every watched appointment in one request every 5 minutes
(`IRCO_TOOLS_WATCH_MINUTES`; 0 turns it off; `POST /api/web/appointment/appointments {"appointmentIds": [...]}`),
and **Check now** does the same at once (`POST /watches/check`). It only reads: nothing is written to Boostlingo
by a watch; the status names come from Boostlingo's dictionaries (`GET /api/web/dictionary/dictionaries` and `appointment-dictionaries`, cached). When the
event comes, the watch moves to **Needs you** with what happened and when, and your note; for a confirmed
interpreter it also reads their profile for the email address (`GET /api/web/profile/profile-details/{id}`). A
scheduling call there carries the email to send that interpreter (the call's instructions, the family's number and
the script from the description, without the requester's line; "Thank you," at the end, your signature to follow),
with Open in mail and Copy buttons, and **Set the interpreter's pay to 15 min**, the same confirmed write as the
details page's (see Scheduling calls). **Done** settles it. A watch whose appointment ends, is canceled or disappears
without its event moves to Settled lately as ended; **Stop watching** drops one. **Edit** (on a watch being watched,
and on one in Needs you) changes the note and the reminder, or takes the reminder off; a reminder that has come up
can be given a later time (**Edit or remind me later**), which puts it back on the watch list until then, while a
watch whose event came keeps it and only its note changes (`POST /watches/edit` with `id`, `note`, `remind_at`).
Adding, editing and settling watches
(`POST /watches/add` with `number`, or `numbers` for several, each read first so that a wrong one adds none, and
`remind_at` as `YYYY-MM-DDTHH:MM` Pacific; `POST /watches/settle`) write only `watches.json`, where a watch with a
reminder keeps it as `remind_at` (UTC) and a status-change watch the status it started from (`state`, `state_name`).

### Table from image

**Table from image** (`/table`, under Batch in the header) turns a screenshot or PDF of a spreadsheet (such as Epic's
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

**OHP check** (under Batch in the header; `/ohp`, `localapp/ohpcheck.py`) takes the team's workbook of CareOregon member IDs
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
(`localapp/mchd.py`, `localapp/healthtrio.py`, `localapp/static/mchd.js`).

1. **Drop the county's Interpreter Scheduling report** (screenshots or PDFs). It's read like Table from
   image, and each row gets a planned booking. The interpreter's times are 15 minutes before the visit,
   for at least 75 minutes (the visit's length + 15). The plan also carries the clinic's details
   (department, cost code, address, phone, requester), the subject flags (Reminder Call Needed,
   Extended Duration, gender, Next Day Request, Requesting …), a description that names nobody (a "Provider:" line
   and a bare "Family Contact:" number for the reminder call; the patient's name, birth date and MRN go in the
   form's Consumer only, which also gets that number, with "Can Contact?" on) and the sheet's checks: interpreter start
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
   clinic needs a dental plan. A search by last name and birth date finds everyone who shares them, such
   as siblings born the same day, so the patient's first name says whose plan is opened. When HealthTrio
   found someone, but nobody of that first name (or two people it fits), the row is held and nothing is
   taken from the answer, neither the name nor the member ID: write the first name as HealthTrio has it if
   it is the same person, or choose the account under "Book on". A middle name left out on one side, and
   spacing or capitals, do not count as a difference; one different letter does. An answer found by
   Medicaid ID is not doubted. When HealthTrio's session ends, sign in again in the same window, or
   close it and open a new one: the app connects to whichever is open. Edge can't be used: IRCO's Edge policy (RemoteDebuggingAllowed = 0) forbids it.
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

### Walk-in forms

`/walkin` (under Batch) is for the sheets clinics send for visits an interpreter worked without a booking
(`localapp/pages/walkin.py`, `localapp/walkin.py`, `localapp/appointments/walkins.py`,
`localapp/static/js/pages/walkin.js`, `localapp/static/js/combo.js`). Each sheet becomes one appointment in Boostlingo, entered afterwards.

1. **Add the sheets**: photos (JPEG, PNG) or PDFs, several at once, with the button or by dropping the files on
   the page. A PDF of several pages becomes one sheet per page. Nothing reads them: this page shows the sheet
   beside its boxes and you enter what it says. Only files dragged in from outside the page are added; dragging
   the sheet's picture, a link or text within the page adds nothing.

   **The sheet** stays beside the boxes (above them in a narrow window) and moves like a map
   (`localapp/static/js/sheetview.js`): the wheel zooms where the pointer is, dragging moves it, a double click
   zooms in and back. **+**, **−**, **Width**, **Whole** and **Turn** do the same, as do `+` `-` `0` `W` `R` and
   the arrow keys while the sheet has the focus. Moving it does not take the cursor out of the box you are typing
   in. With **Follow the boxes** ticked, the sheet goes back to where you last had it for the box the cursor
   enters, on this sheet or an earlier one, so after the first sheet each line comes up as you tab to its box.
2. **Fill the boxes**, which follow the sheet's own lines from top to bottom. Most are lists to pick from, as
   on New appointment: click a box (or tab into it) and pick, or type a few letters to narrow the list; the
   first entry that starts with them is marked, and Enter or Tab takes it.
   - **Interpreter**: Boostlingo's interpreters, those it lists for the sheet's language first. One taken from
     the list is that very person, also among namesakes.
   - **Language**: the most booked first, then every language Boostlingo has, under IRCO's own name where it has
     one (Boostlingo's entry is shown beneath where the name differs). Beside each is how many interpreters
     worked in that entry over the last year (from `localapp/languages.json`, as on Intake). Boostlingo lists
     some languages twice: the number tells the entry in use from its namesake, and entries nobody worked in
     come last when you type. A language taken from the list is booked as exactly that entry, and the line
     under the box names it; a language typed or read from the sheet is booked as the rules read its name.
   - **Date** and **Date of birth**: date pickers.
   - **Arrived at** and **Ended at**: every minute of the day, from 7:00 AM; type `43` to see 4:30 to 4:39 PM,
     `432` for 4:32 PM. "Ended at" opens just after the arrival. These two say how long the visit was: the
     sheet's Duration and Total time Onsite lines have no box, and a sheet without an end time waits for one.
   - **Location**: the clinics, found by name, address or code.
   - **Provider**: typed, when the sheet names one (a sticker's "Pr", or written by hand). It may stay empty.

   A list box also takes what is typed without a pick (`1632`, a clinic's address as the sheet gives it, a
   name as written): it is read as before and shown back under the box. A name that fits several
   interpreters, or an address two clinics share, is asked about below. The clinic is not asked about when
   the box says which of the two it was: "Dental", "Medical" or "Primary Care" with the address
   (`600 NE 8th St (Dental)`), or a floor the clinic is known by (`600 NE 8th St, 2nd Floor`). What will be
   created then says which clinic was taken and why. A name typed as `Last, First` in the
   last-name box is split. The names, MRN and Medicaid ID are typed.
3. **Coverage** is looked up in HealthTrio as of the day of the visit, by the Medicaid ID or by last name and
   birth date, as soon as those boxes are in and HealthTrio is signed in (or with **Check coverage**). The
   clinic says which plan is asked for, as in the MCHD batch: the dental plan at a dental clinic, the medical
   one anywhere else. So nothing is looked up until the clinic is settled, a change of clinic looks it up
   again, and the answer names the plan it asked for. An
   active CareOregon plan books the visit on **CareOregon Networks**, none on **Multco Health Division**. You
   can also choose the account yourself, and look the names up swapped. As in the MCHD batch, the first name
   says which of several people with that last name and birth date is meant: a sibling HealthTrio also found
   is named beside the answer, and an answer under another first name holds the sheet ("Someone else?") until
   the First name box has HealthTrio's spelling or you choose the account.
4. **What is booked** (the rules are in `localapp/walkin.py`):
   - the start is when the interpreter arrived, with no 15 minutes before it; a visit of 1 hr 15 min or less is
     booked for 1 hr 15 min, a longer one to the end the sheet gives;
   - CareOregon Networks is never CareOregon Priority: it is Medical. Multco Health Division is Multco
     Priority with the interpreter priority Special and your initials, except for simultaneous work and for
     Tigrinya, Chin, Haitian Creole, Zomi, Akateco and Chuukese, which are Medical with the priority Regular;
   - the subject is `<cost code> | <clinic> | Walk-in`; nobody is invited and auto-broadcasting is off;
   - the description is one line: `Provider: <name>` as the Provider box has it, or `Provider: Not listed`.
5. **A sheet is held back**, and not created, while something stands in the way: no coverage answer, a
   requester who did not sign (a signature beside the clinic's stamp counts), a missing start or end time, a
   clinic or interpreter that is not settled, a booked time that is not over yet.
   If the patient already has a booking that day, it is shown and you say whether this is a second visit.
6. **Create the ready ones** shows what would be written; **Yes** then does five steps for each sheet and
   reads the appointment back after every one:
   1. create it (the same request New appointment sends); Boostlingo must file it as Archived;
   2. put the sheet's interpreter on it, only if Boostlingo lists them for that appointment;
   3. mark it Completed;
   4. upload the sheet to its Signature section as `CON_12.15.2026_16.30&<number>.pdf` (`MCHD_` on Multco):
      the day and the start of the visit, then the appointment's number;
   5. add the **Verified Signature** tag, beside any tags it has.

   A step that does not read back stops that sheet and says why. **Continue** starts again at that step and
   never creates a second appointment: the new appointment is found by the number Boostlingo answered with,
   and a create that may or may not have arrived is not repeated until you have looked in Boostlingo. An
   interpreter who is not listed under Medical stops the sheet with the type to change it to (Medical
   (non-certified)); change it in Boostlingo, then Continue.


Boostlingo endpoints: `POST appointment/appointment-edit` (create), `POST appointment/action` with action 2
(the interpreter) and 38 (Completed), `POST appointment/file` (the sheet, file type 2), `POST appointment/tags`;
reads of `appointment/appointment`, `appointment/interpreters`, `appointment/files/<id>`, `appointment/tags`
and the day's appointment list.

**Kept on this computer**: `%USERPROFILE%\.irco-tools\walk-ins\` holds each sheet being entered (its file,
a picture of it, its boxes, HealthTrio's answer and where its steps got to) until its appointment is finished.
Then the sheet's folder is deleted, with the file and the patient's details, and one line stays in
`walk-ins\done.jsonl`: the appointment's number, the day, the account, the file's name and when. Each line
can be deleted from the page. The created appointment is also listed on Saved, like any other.

The browser remembers, for this page only, where the sheet was shown for each box (a position and a zoom,
nothing of the sheet itself), which open sheets were turned, and whether Follow the boxes is on.

`walk-ins\created.jsonl` gets a line the moment a sheet's appointment has its number (the sheet's id, the
appointment's id and number, the time; no patient). It is only ever added to, which Windows allows even while
it refuses to replace a file that is open elsewhere. So a sheet whose own file could not be saved at that moment
still counts as created: it is not offered for Create again, and Continue picks it up from that line.

## Working on the code

- **Dry run.** With `IRCO_TOOLS_DRY_RUN=1` in the environment, IRCO lookup sends nothing to Boostlingo. A
  save, an edit or a broadcast is written to `dry-run.jsonl` in the data folder instead and answered as a
  success, and the header says **Dry run** beside the app's name (the real app says This computer at the right instead). An appointment "created"
  that way gets a made-up number starting with `DRY`; it does not exist in Boostlingo, so broadcasting or
  opening it afterwards says so. Reads still go to the real Boostlingo.
- **A development copy** runs beside the real app without disturbing it: another port, its own data folder,
  no timers, and a dry run.

  ```powershell
  $env:IRCO_TOOLS_PORT='8766'; $env:IRCO_TOOLS_NO_BROWSER='1'; $env:IRCO_TOOLS_NO_SCHEDULER='1'; $env:IRCO_TOOLS_DRY_RUN='1'; $env:IRCO_TOOLS_HOME="$PWD\output\dev-home"; .venv\Scripts\python.exe localapp\run.py
  ```

  `IRCO_TOOLS_NO_SCHEDULER` matters as much as the dry run: without it a second copy runs its own timers,
  and both copies would act on a broadcast that comes due.
- **Tests.** `pip install -r requirements-dev.txt` once, then `.venv\Scripts\python.exe -m pytest`. They take a
  few seconds and never reach the network or the real data folder: Boostlingo is replaced by a fake
  (`tests/fakes.py`) that answers from `tests/fixtures/boostlingo/replies.json` and keeps every write
  instead of sending it. That file holds real answers for one account, captured by
  `tests/capture_fixtures.py` (reads only) and scrubbed: the account is renamed, the requesters and the
  account's notes are made up, and the long lookup lists are cut down.
- **Golden files.** `tests/golden/` holds, for a set of pasted requests, the form's query string and the
  payload it would send to Boostlingo. Restructuring the code must leave them unchanged. A change that is
  meant to alter a payload regenerates them (`$env:IRCO_UPDATE_GOLDEN='1'` before `pytest`), and the diff
  shows exactly what changed.
- **Changing the code without changing a page.** `.venv\Scripts\python.exe tests\page_snapshot.py <folder>`
  writes what every page answers with the fake clients. Take a snapshot before a restructuring and one
  after, on the same day, and compare the folders (`diff -r`): no difference means no page changed.
- `CLAUDE.md` holds the rules for changing this code, safety rules first.

