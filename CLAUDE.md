# CLAUDE.md

Rules for working on this repository. Rules marked *(Phase N)* describe where the code is going and hold
once that step of the consolidation has landed; until then, follow the pattern of the file you are in
and do not add a new variant.

## What this is

IRCO lookup is a local Flask app (`localapp/`, started by `Start IRCO tools.bat`, port 8765) that a
scheduler at a language bank runs on their own laptop. It reads and **writes the live, production
Boostlingo scheduling system** and drives a HealthTrio browser session.
Flask, Jinja and plain JavaScript; no build step. The README is the spec of what every page does.

## Safety rules

These come before everything else.

1. **Never write to Boostlingo while developing or testing unless the user tells you to in this
   conversation, for that action.** A write is a create, an edit or a broadcast. In a browser that
   means: never press Save, Create, Broadcast, Send now, Apply, Edit followed by Save, "Yes, ..." or
   "Create anyway" on the real app (port 8765), nor "Continue" on Walk-in forms. In code it means: never POST to `/new/save`, `/save`,
   `/saved/*`, `/broadcasts/*`, `/lookup/billing`, `/mchd/save`, `/walkin/create` or `/walkin/continue` there, and never call `save_appointment`,
   `update_appointment`, `broadcast`, `update_invoice_rate`, `complete`, `set_tags` or `upload_signature` on a
   client that is not dry.
2. **Work in the development copy, and check that it is dry.** Start it with the `irco-lookup-preview`
   entry (or the command in the README's "Working on the code"). It sets `IRCO_TOOLS_DRY_RUN=1`,
   `IRCO_TOOLS_NO_SCHEDULER=1` and its own `IRCO_TOOLS_HOME` (`output/dev-home`). Before exercising a
   save, an edit or a broadcast there, look at the header: it must say **Dry run**. If it says "This
   computer", stop: that copy would write to Boostlingo. Reads in the development copy still go to
   the real Boostlingo and show real people's data.
3. **Never start a copy of the app without `IRCO_TOOLS_NO_SCHEDULER=1`.** `run.py` calls
   `app.start_jobs()`, which starts the broadcast scheduler (it sends due broadcasts) and the other
   timers unless that variable is set. Two copies with timers act twice. Importing `app` or calling
   `create_app()` starts nothing; never call `start_jobs()` from a test or a script.
4. **Leave HealthTrio alone.** Do not start an MCHD coverage check or an OHP check, and do not sign
   in. The header pill's own status check is fine.
   The one exception: the intake skill runs `intake.py --coverage` on a real request, a read-only
   lookup through the sign-in the user already has in the running app. Never run it while developing
   or testing, and never start the app or open the HealthTrio window for it.
5. **No personal data in the repository.** No names, phone numbers, birth dates, MRNs, member IDs or
   email addresses of clients, patients, requesters or interpreters in code, fixtures, golden files,
   documents, screenshots or commit messages. Files in `~/.irco-tools` and `output/` hold such data:
   read what the task needs, copy nothing. Never print `.env` or `google-oauth-client.json`.
6. **Tests never touch the network or the real `~/.irco-tools`.** `tests/conftest.py` enforces both;
   do not work around it. A test needs Boostlingo to say something new: add the answer to the fake.
7. **Do not commit or push unless asked.** The working tree often holds the user's uncommitted
   work; leave it alone, and stage only your own changes.

## Interfaces that must not change without the user's say

- URLs the Gmail buttons and the address-bar shortcut use: `/lookup?n=`,
  `/find?from=&name=&also=&q=`, `/email#...`.
- The New appointment query string (`/new?account=...&...`): the MCHD batch, `intake.py`, stored links
  and bookmarked templates all build it.
- The two paste formats of the New appointment page: the request block of
  `.claude/skills/interpreter-request-intake/SKILL.md` and a copied payload. Parsed by `paste.py`
  and `intake.build`; pinned by `tests/test_new_appointment.py`.
- `intake.py`'s command line (`--account-info`, `--travel`, `--interpreter`, `--coverage`), which the skill runs and reads.
- The files in `~/.irco-tools` (`saved.jsonl`, `broadcasts.json`, `groups.json`, `watches.json`, `ohp-check/`):
  names and formats.
- The copy box of `NUMBER MM/DD/YYYY` lines after a save.
- What is sent to Boostlingo. `tests/golden/` holds the payload for a set of requests: restructuring
  must leave those files unchanged.

## The README

`README.md` describes every page's behaviour and the Boostlingo endpoints it uses. A change to what
a page does, reads, writes or stores updates its README section in the same commit. Statements about
what writes to Boostlingo and what is kept on disk must stay true.

## Tests

- `.venv/Scripts/python.exe -m pytest` (a few seconds). Run it before saying a change is done.
- `tests/fakes.py`: `FakeBoostlingo` is the real client with the HTTP taken out. Reads are answered
  from `tests/fixtures/boostlingo/replies.json` or from `answer(...)`; a read nobody recorded fails
  the test and names the request. Writes are kept in `.writes`. `FakePlaces` and `FakeHealthTrio`
  stand in for the address search and HealthTrio.
- The `web` fixture is the app's test client on the fakes, with the app's files in a temporary folder.
- `tests/golden/*.json` record today's behaviour of the paste box and the form. A refactoring leaves
  them unchanged. For a deliberate change, regenerate with `IRCO_UPDATE_GOLDEN=1` and read the diff
  before keeping it.
- `tests/capture_fixtures.py` re-captures the recorded answers from the live system (reads only) and
  scrubs them. Run it only when asked, and read its output before it is committed.
- Every person, address, phone number and email address in a test is made up (`Requester One`,
  `requester1@example.org`, `503-555-01xx`, `100 Example St`). `tests/test_fixtures_clean.py` checks
  the stored files.
- A new page gets a line in `PAGES` in `tests/test_pages.py`. A bug fix gets a test that fails
  without it.
- **Restructuring without changing a page:** `python tests/page_snapshot.py <folder>` writes what
  every page answers (fake clients, made-up data). Take one before and one after, on the same day,
  and `diff -r` the two folders: no difference means no page changed. Say in your report what the
  diff showed.

## Where code goes

| Layer | Where | May import |
|---|---|---|
| The app: the guard, the headers, the navigation, which pages exist | `localapp/app.py` (`create_app`, `start_jobs`) | pages, `services`, `core/` |
| Page: routes, and shaping results for the template | `localapp/pages/<name>.py`, one Blueprint each | everything below |
| Appointment logic, apart from any page | `localapp/appointments/`: `view`, `duplicates`, `writes`, `saved`, `queue`, `groups`, `jobs` | domain, `core/`, `services` |
| Domain: one topic or one outside service per module | `checks.py`, `newform.py`, `mchd.py`, `paste.py`, `careoregon.py`, `healthtrio.py`, ... | `core/`, `boostlingo`, `services` |
| Shared helpers | `localapp/core/`, `localapp/settings.py`, `localapp/services.py` | nothing of ours |

Names that are easy to mix up: `mchd.py` is the report's rules and `pages/mchd.py` its page;
`intake.py` turns a request into form fields (the paste box and the skill use it) and
`pages/intake_todo.py` is the Intake page.

What the shared layer holds, so nothing is written a second time:

- `settings.py`: the data folder and its files, the port, Boostlingo's address and login, every
  switch. It loads `.env`. A new setting goes here, with a comment saying what it does.
- `core/timefmt.py`: `parse_utc`, `zone`, `PACIFIC`, `clock` (`7:25 AM`), `day_label`, `fmt_time`,
  `fmt_duration`. Never write `strftime("%I:%M %p")` or `"America/Los_Angeles"` again.
- `core/text.py`: `text` (a Boostlingo value as text), `plural`, `name_tokens`, `address_tokens`,
  `is_sign_language`, `first_name_fit` (whether two first names are one person's).
- `core/ids.py`: Boostlingo's appointment states, history events and translation types by name.
- `core/store.py`: JSON files replaced in one step, and files of one JSON object per line.
- `core/audit.py`: `log_lookup`. `core/web.py`: `same_origin_only`. `core/jinja.py`: the template
  filters `clock`, `day`, `duration`, `plural`.
- `settings.appointment_url(number)`: the appointment's page in Boostlingo.

Rules:

- Only `app.py` and pages import Flask (and `core/web.py`, which holds request checks).
  `appointments/` and the domain modules never import Flask or a page.
- The clients are in `services.py`: `services.client` (Boostlingo), `services.places`,
  `services.healthtrio`. `create_app()` sets them; code reads them at the moment of use, never at
  import. A test puts fakes there (the `web` fixture does).
- `boostlingo.py` is the only module that makes HTTP calls to Boostlingo. Never call `_request`
  from outside the class; add a method (`appointment(id)` and `appointments_by_id(ids)` exist).
- Every write goes through `Boostlingo._write`, which is where the dry run stops it. Never send a
  write any other way. Its callers (`save_appointment`, `update_appointment`, `broadcast`, `update_invoice_rate`, and
  for a visit entered afterwards `complete`, `set_tags`, `upload_signature`) are called only from
  `appointments/writes.py`, and from `appointments/groups.py` for a group's offer to one interpreter. A page that
  writes calls `save_all`, `send_broadcast`, `broadcast_if_new`, `edit_fields`, `edit_unit` or `short_call_billing`
  from `appointments/writes.py`; a walk-in sheet's five steps are run by `run` in `appointments/walkins.py`.
- Nothing connects or starts a thread at import. Timers start in `app.start_jobs()`: the ones in
  `appointments/jobs.py`, and a page's own if its module has a `start_jobs()`.
- An `os.environ` read belongs in `settings.py`. (A few remain elsewhere: the Intake page's own
  settings, `intake.py`'s command line, and the dry-run switch, which `boostlingo.py` reads itself
  so that no client can be made without it.)
- No name starting with an underscore is used from another module. `newform` publishes `to_int`,
  `to_str`, `label_of` and `local_datetime` for that reason. (Still to tidy: three pages import
  `home` from `pages/lookup.py` to show an error on the home page, and two import the scan lock from
  `pages/table.py`. A page showing its own errors, Phases 4 to 7, ends the first.)
- Errors are exceptions carrying one sentence the scheduler can read (`BoostlingoError`,
  `PasteError`, `IntakeError`, ...). No `SystemExit` or `sys.exit` outside a command-line `main`.
- Boostlingo's numbers are named constants in `core/ids.py`. No bare state number anywhere else.
- Before writing a helper for dates, times, names, addresses or JSON files, look in `core/`.

## Adding or changing a page

1. `pages/<name>.py` with `bp = Blueprint("<name>", __name__)` and its routes:
   `@bp.get("/<name>", endpoint="page")`. Add the module's name to `PAGES` in `app.py`, and a
   `_page("Label", "<name>.page")` line to `NAV` there, on its own or inside the `_menu(...)` it
   belongs to (Batch, History). An endpoint is `<blueprint>.<route>`: `url_for("day.view")`,
   `url_for("saved.subject")`. URLs themselves never change (see the interfaces above).
2. `templates/<name>.html` extends `base.html` and fills `title`, `header`, `content` and, if
   needed, `notice` and `scripts`. The header is one `page_header` call: the title, a line of help,
   the page's main actions. A page whose header needs more (a search box under it) writes the same
   `page-head` markup itself; `index.html` shows how.
3. Build the page from the macros in `templates/_ui.html`: `page_header`, `pill`, `state_pill`,
   `notice`, `fold`, `empty`. *(Phases 3 and 4 add `appointment_row`, `field`, `status_line`,
   `confirm_panel`, `broadcast_options` and `dropzone`.)* If a component is missing, add it there
   and to the components part of `site.css`; do not style one page on its own.
4. A test that the page answers with the fake client, and a README section.

Server behaviour:

- A GET changes nothing but the lookup log, and starts nothing. *(True today for every page; keep it so.)*
- The same-origin check is made once, in `app.only_this_computer`: for every request that is not a
  GET, and for every GET whose path ends in `.json` (or is listed in `JSON_READS`). A route does not
  repeat it. Name a new GET that answers a script's question `<something>.json`.
- A page that hits an error renders itself with the message in its notice slot, not the home page.
- A POST answers JSON: `{"ok": true, ...}` or `{"ok": false, "error": "one sentence", "code": "..."}`.
  Status 4xx for the caller's mistake, 409 when a sign-in is needed, 502 when Boostlingo, HealthTrio
  or Google failed.
- Anything a template already draws is sent to scripts as an HTML fragment rendered from the same
  partial (`{"html": {...}}`), not rebuilt in JavaScript.
- **Every write to Boostlingo uses the confirm protocol.** The first POST, without `confirm`,
  returns `needs_confirm` and the sentence describing what will be written; the second, with
  `confirm: true`, writes. The server refuses a write without it. Results are drawn by
  `fragments/write_results.html`. A single-field edit whose new value is in a text box on screen may
  send `confirm: true` directly; a broadcast never may.

## Styles

- One stylesheet, `static/site.css`, in five parts: tokens, base, layout, components,
  page-specific. New rules go into components. Part 5 holds what single pages still carry from
  before; it shrinks as each page is rebuilt from the components, and nothing new goes there.
- **No `style` attribute, ever.** The app's content-security policy blocks it, silently. A test
  checks the templates. For spacing there are helper classes at the end of `site.css` (`mt`, `mt-s`,
  `tight`).
- No colour outside the two token blocks at the top: the light theme's (`:root`) and the dark
  theme's (`:root[data-theme="dark"]`). The tokens are IRCO's own palette, read from irco.org, plus
  a few made to sit beside it. A token is named for what it is for (`--surface`, `--field`, `--ink`),
  never for how it looks, so one rule serves both themes.
- **A new colour gets a value in both blocks**, and a rule never mentions a theme: no
  `prefers-color-scheme` rule and no `[data-theme]` selector outside the token block (the switch's
  own two words are the one exception). `static/js/theme.js` puts `data-theme` on `<html>` before
  the page is drawn: the header's switch if it was used (kept in the browser), else the computer's
  setting. `tests/test_theme.py` checks all of this; a new pairing of text and background is added
  to its lists.
- Text must reach a contrast of 4.5 to 1 on what it stands on, in both themes; an edge that says
  something (a field, a focus ring) 3 to 1. White on IRCO's brand blue (`--blue`) does not, so that
  blue is for marks and edges only; the primary button takes its colours from `--btn-bg` and
  `--btn-ink` (white on a darker blue in the light theme, dark on the brand blue in the dark one),
  a link is `--link`.
- Buttons: a plain `.btn` is the primary one, and there is one per card or page header; the rest are
  `.ghost` (an edge) or `.quiet` (text only). Buttons on every row of a list are `.quiet`. A
  disabled button must look disabled; `.btn:disabled` does that.
- A state is never shown by colour alone: a `.pill` always carries the word. `state_pill` gives an
  appointment's state its colour.
- Check a changed page at 1440 px and 900 px wide, in the light and in the dark theme: the document
  must not be wider than the window, and nothing may be hard to read in either.

## Scripts

- `static/js/theme.js` is the one script in the `<head>`, and the one that is not a module: it picks
  the theme before anything is drawn and runs the header's switch. Nothing else goes into it.
- `static/js/core.js` is an ES module loaded on every page; it also runs the HealthTrio pill. A
  page script that is a module imports from it: `api` (one answer shape, never throws), `el`,
  `busy`, `statusLine`, `copyText`, `poll`. Do not write another fetch wrapper, clipboard routine
  or poller. The older page scripts in `static/` are not modules yet and still carry their own;
  each moves over when its page is rebuilt.
- *(Phase 3)* `swap`, `confirmStep` and `dropzone` join `core.js` with the confirm protocol, and a
  form with `data-action` (and `data-confirm` for a write) then needs no script of its own.
- A page gets `static/js/pages/<name>.js` only when it keeps state in the page (the New appointment
  preview, the scan grids).
- URLs reach scripts through `data-` attributes written with `url_for`. No path is typed in a
  script.

## Formatting

- Clock `7:25 AM`; range `7:25 AM – 8:40 AM`; day `Fri, Dec 4`, with the year only when it is not
  this year; durations `1 hr 15 min`. In a template use the filters (`| clock`, `| day`,
  `| duration`, `| plural("booking")`), never `strftime`. (Older templates still call `strftime`;
  change it when you touch the page.)
- Times are shown in the appointment's zone. Stored and sent times are UTC with a `Z`.
- Text the scheduler reads is plain and specific: say what happened and what to do next.

## Before you say a change is done

1. `pytest` passes, and the golden files are unchanged or their diff is what you meant.
2. Each page you touched was opened in the development copy (header: **Dry run**) at both widths
   and in both themes, and the browser console shows no error.
3. The README section is current.
5. You wrote nothing to Boostlingo, or the user asked for exactly that write.
