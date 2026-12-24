// Walk-in forms: the page keeps the open sheet's boxes in step with the server. Every change to a box is sent, and
// the parts that follow from the boxes (coverage, what will be created) come back drawn by the server.
// Nothing here decides what is booked, and no address is typed here: the page's root element carries them.

import { api, el, busy, statusLine, copyText } from "../core.js";
import { sheetView } from "../sheetview.js";
import { combo } from "../combo.js";

const page = document.getElementById("w-page");
const form = document.getElementById("w-form");
const status = document.getElementById("w-status");
const BOXES = ["interpreter", "language", "date", "start", "end", "clinic", "last", "first", "dob", "mrn", "medicaid", "provider"];
const TICKS = ["signed", "simultaneous"];
const CHOICES = ["same_day", "coverage_override", "interpreter_id", "language_id", "clinic_pick"];
let htSignedIn = false;
let askedFor = "";          // the boxes HealthTrio was last asked about, so it is asked once for each
const taken = { interpreter: "", language: "" };    // the id of what was just taken from a box's list, until the server has it
let understood = {};        // how the server read the boxes last (the times as "4:30 PM")

// --- The sheet beside the boxes ---------------------------------------------------------------------------------
// It zooms and moves like a map (sheetview.js). "Follow the boxes": wherever the sheet is left while a box has the
// cursor is remembered for that box, in this browser, and the sheet goes back there when the box is next entered, on
// this sheet or a later one. Sheets are photographed much alike, so after the first one the right line comes up by itself.
const kept = (key) => { try { return JSON.parse(localStorage.getItem(key) || "{}") || {}; } catch (e) { return {}; } };
const keep = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* a full or closed store: nothing is remembered */ } };
const PLACES = "irco-walkin-places", TURNS = "irco-walkin-turns", FOLLOW = "irco-walkin-follow";
const frame = document.getElementById("w-picture");
const follow = document.getElementById("w-follow");
const zoomLabel = document.getElementById("w-zoom");
let view = null, inBox = "";

if (frame) {
  view = sheetView(frame, { turned: kept(TURNS)[page.dataset.sheet] || 0 });
  if (follow) {
    try { follow.checked = localStorage.getItem(FOLLOW) !== "0"; } catch (e) { /* stays on */ }
    follow.addEventListener("change", () => { try { localStorage.setItem(FOLLOW, follow.checked ? "1" : "0"); } catch (e) { /* not remembered */ } });
  }
  view.onchange = (v, own) => {
    if (zoomLabel) zoomLabel.textContent = `${frame.dataset.zoom}%`;
    if (own && inBox) { const places = kept(PLACES); places[inBox] = v.place(); keep(PLACES, places); }
  };
  // Its buttons are pressed without taking the cursor out of the box being typed in
  const tools = frame.closest(".card").querySelector(".sheet-tools");
  if (tools) tools.addEventListener("mousedown", (e) => { if (document.activeElement && document.activeElement.matches("input, textarea, select")) e.preventDefault(); });
  // Turns of sheets that are no longer here are forgotten
  const here = new Set([...document.querySelectorAll("[data-do=delete][data-sheet]")].map((b) => b.dataset.sheet));
  const turned = kept(TURNS), still = Object.fromEntries(Object.entries(turned).filter(([id]) => here.has(id)));
  if (Object.keys(still).length !== Object.keys(turned).length) keep(TURNS, still);
  // The sheet stays in view below the header, however many rows the header takes at this width. In a narrow window
  // it stays above the boxes, so a box that gets the cursor must come to rest below it, not underneath it.
  const header = document.querySelector(".site-header");
  const side = frame.closest(".sheet-side");
  const below = () => {
    const top = header ? header.offsetHeight : 54;
    const above = side && getComputedStyle(side).position === "sticky"
      && side.getBoundingClientRect().width > frame.closest(".sheet-layout").getBoundingClientRect().width * 0.9;   // one column, the sheet kept on top
    page.style.setProperty("--sheet-top", `${top}px`);
    page.style.setProperty("--sheet-under", `${top + (above ? side.offsetHeight : 0) + 12}px`);
  };
  below();
  const watch = new ResizeObserver(below);
  if (header) watch.observe(header);
  if (side) watch.observe(side);
}

function turnSheet() {
  view.turn();
  const turns = kept(TURNS);
  if (view.turns()) turns[page.dataset.sheet] = view.turns(); else delete turns[page.dataset.sheet];
  keep(TURNS, turns);
}

function swap(html) {
  for (const [part, markup] of Object.entries(html || {})) {
    const target = document.getElementById(`w-${part}`);
    if (target) target.innerHTML = markup;
  }
}

// A date picker shows only a whole date. A date that was read from the sheet and could not be made out is kept
// beside it (data-kept) until one is picked, so it is not lost to the next save.
function values() {
  const sent = {};
  for (const name of BOXES) {
    const box = form.elements[name];
    if (box) sent[name] = box.value || box.dataset.kept || "";
  }
  for (const name of TICKS) if (form.elements[name]) sent[name] = form.elements[name].checked;
  sent.swap = form.elements.swap && form.elements.swap.checked ? "1" : "";
  for (const name of CHOICES) {
    const picked = form.querySelector(`input[name="${name}"]:checked`) || form.querySelector(`input[type="hidden"][name="${name}"]`);
    if (picked) sent[name] = picked.value;
  }
  for (const [box, id] of Object.entries(taken)) if (id) sent[`${box}_id`] = id;
  return sent;
}

// Under each box: how it was understood, where that is not what the box itself shows. `sent` is what the answer was
// worked out from: a date picker is only ever filled from the written date it still keeps, never over a date picked since.
function readBack(read, set, dates, sent) {
  understood = read || understood;
  for (const [box, value] of Object.entries(set || {})) {
    if (form.elements[box] && document.activeElement !== form.elements[box]) form.elements[box].value = value;
  }
  for (const [box, iso] of Object.entries(dates || {})) {
    const picker = form.elements[box];
    if (!picker || !iso || !picker.dataset.kept || !sent || sent[box] !== picker.dataset.kept) continue;
    picker.value = iso;
    delete picker.dataset.kept;
  }
  for (const [box, said] of Object.entries(read || {})) {
    const line = form.querySelector(`[data-read="${box}"]`), input = form.elements[box];
    if (!line || !input) continue;
    if (input.type === "date") line.textContent = input.dataset.kept ? `Written "${input.dataset.kept}": pick the date` : (box === "date" ? said : "");
    else if (box === "interpreter" || box === "language") line.textContent = said;
    else if (!said || said.toLowerCase() === input.value.trim().toLowerCase()) line.textContent = "";
    else line.textContent = box === "start" || box === "end" ? `Read as ${said}` : said;
  }
}

// One save at a time. A change made while one is under way is sent in a round of its own straight after it, and
// whoever waits for save() waits for that round too, so what they changed has reached the server.
let saving = null, again = false, timer = null;
function save() {
  if (!form || form.dataset.locked) return Promise.resolve();
  if (saving) { again = true; return saving; }
  saving = (async () => {
    do {
      again = false;
      statusLine(status, "Working out what follows from the boxes…");     // the first time it reads Boostlingo's lists, which takes a few seconds
      const sent = values();
      const got = await api(page.dataset.boxes, { json: { sheet: page.dataset.sheet, form: sent } });
      if (got.ok) {
        for (const box of Object.keys(taken)) if (sent[`${box}_id`] === taken[box]) taken[box] = "";     // the server's now: it comes back with the plan
        swap(got.data.html);
        readBack(got.data.read, got.data.set, got.data.dates, sent);
        statusLine(status, "");
        maybeCheckCoverage();
      } else {
        statusLine(status, got.error, "error");
      }
    } while (again);
    saving = null;
  })();
  return saving;
}
const saveSoon = () => { clearTimeout(timer); timer = setTimeout(save, 600); };

async function coverage(button) {
  const line = document.getElementById("w-coverage-status");
  const done = busy(button, "Asking HealthTrio…");
  statusLine(line, "Asking HealthTrio…");
  await save();
  const got = await api(page.dataset.coverage, { json: { sheet: page.dataset.sheet } });
  done();
  if (got.ok) { swap(got.data.html); readBack(got.data.read); return; }
  statusLine(document.getElementById("w-coverage-status"), got.status === 409 ? `${got.error} Sign in from the HealthTrio button at the top of the page; it is looked up once you are in.` : got.error, "error");
}

// Coverage is looked up by itself once the boxes it needs are in, HealthTrio is signed in, and it was not asked for these boxes yet.
function maybeCheckCoverage() {
  const plan = document.querySelector("#w-plan > [data-check]");
  if (!plan || !plan.dataset.check || !htSignedIn || askedFor === plan.dataset.key) return;
  askedFor = plan.dataset.key;
  coverage(document.querySelector('[data-do="coverage"]'));
}

async function addFiles(files) {
  if (!files || !files.length) return;
  const sending = new FormData();
  for (const f of files) sending.append("files", f, f.name);
  statusLine(status, `Adding ${files.length === 1 ? "the sheet" : files.length + " sheets"}…`);
  const got = await api(page.dataset.add, { form: sending });
  if (!got.ok) { statusLine(status, got.error, "error"); return; }
  window.location.assign(got.data.open);
}

async function create(button, confirm) {
  const done = busy(button, confirm ? "Creating…" : "Checking…");
  if (form) await save();
  const got = await api(page.dataset.create, { json: confirm ? { confirm: true } : {} });
  done();
  if (!got.ok) { statusLine(status, got.error, "error"); return; }
  statusLine(status, "");
  if (got.data.needs_confirm) {
    swap(got.data.html);
    const panel = document.getElementById("w-confirm-panel");
    if (panel) { panel.scrollIntoView({ block: "center" }); panel.focus(); }
    return;
  }
  document.getElementById("w-confirm").innerHTML = "";
  swap(got.data.html);
  if (form) { form.hidden = true; form.dataset.locked = "1"; }      // its sheet has moved on: the list above says where to
  document.getElementById("w-results").scrollIntoView({ block: "start" });
}

async function carryOn(button) {
  const body = { sheet: button.dataset.sheet };
  if (button.dataset.numberBox) body.number = document.getElementById(button.dataset.numberBox).value;
  if (button.dataset.notThere) body.not_there = true;
  const first = await api(page.dataset.continue, { json: body });
  if (!first.ok) { statusLine(status, first.error, "error"); return; }
  const holder = button.closest("li") || button.parentElement;
  holder.querySelectorAll(".confirm-panel").forEach((n) => n.remove());
  const yes = el("button", { type: "button", class: "btn small" }, "Yes, continue");
  const back = el("button", { type: "button", class: "btn ghost small" }, "Back");
  const panel = el("div", { class: "confirm-panel mt" }, el("p", {}, `Carry on in Boostlingo with ${first.data.said.join("; ")}?`), el("div", { class: "actions" }, yes, back));
  back.addEventListener("click", () => panel.remove());
  yes.addEventListener("click", async () => {
    const done = busy(yes, "Working…");
    const got = await api(page.dataset.continue, { json: { ...body, confirm: true } });
    done();
    if (!got.ok) { statusLine(status, got.error, "error"); return; }
    swap(got.data.html);
  });
  holder.append(panel);
}

async function remove(button) {
  const body = button.dataset.number ? { number: button.dataset.number } : { sheet: button.dataset.sheet };
  if (button.dataset.sheet && button.dataset.asked !== "1") {       // a second press removes it: the sheet's file goes with it
    button.dataset.asked = "1";
    button.textContent = "Remove it and its file?";
    return;
  }
  const got = await api(page.dataset.delete, { json: body });
  if (!got.ok) { statusLine(status, got.error, "error"); return; }
  window.location.assign(page.dataset.page);
}

async function read(button) {
  const done = busy(button, "Reading the sheet…");
  const got = await api(button.dataset.url, { json: { sheet: page.dataset.sheet } });
  done();
  if (!got.ok) { statusLine(status, got.error, "error"); return; }
  for (const [box, found] of Object.entries(got.data.values || {})) {
    const input = form.elements[box];
    if (!input || input.type === "checkbox") continue;
    if (input.type === "date") { input.value = ""; input.dataset.kept = found.value; }      // the server makes the date of it
    else input.value = found.value;
    input.closest(".field").classList.toggle("unsure", Boolean(found.unsure));
    input.title = found.seen ? `Read from: ${found.seen}` : "";
  }
  await save();       // the boxes are kept and what follows from them is worked out, which has its own status line
  if (!status.classList.contains("error-text")) statusLine(status, got.data.note || "Read. Check every box against the sheet.", "ok");
}

page.addEventListener("click", (e) => {
  const button = e.target.closest("[data-do]");
  if (!button) return;
  const what = button.dataset.do;
  if (what === "create") create(button, false);
  else if (what === "confirm-create") create(button, true);
  else if (what === "back") document.getElementById("w-confirm").innerHTML = "";
  else if (what === "coverage") { askedFor = (document.querySelector("#w-plan > [data-check]") || { dataset: {} }).dataset.key || ""; coverage(button); }
  else if (what === "continue") carryOn(button);
  else if (what === "delete" || what === "forget") remove(button);
  else if (what === "read") read(button);
  else if (what === "copy") copyText(button.dataset.from ? document.getElementById(button.dataset.from).value : button.dataset.text).then((ok) => statusLine(status, ok ? "Copied." : "Couldn't copy.", ok ? "ok" : "error"));
  else if (what === "zoom-in") view.zoomBy(1.35);
  else if (what === "zoom-out") view.zoomBy(1 / 1.35);
  else if (what === "fit-width") view.width();
  else if (what === "fit-whole") view.whole();
  else if (what === "turn") turnSheet();
});

if (form) {
  form.addEventListener("submit", (e) => e.preventDefault());
  // The boxes with a list to pick from. An interpreter or a language taken from the list is that very one, also
  // among namesakes; "Ended at" opens just after the time the interpreter arrived.
  for (const box of form.querySelectorAll("input[data-list]")) {
    combo(box, {
      onpick: box.name in taken ? (o) => { taken[box.name] = o.id || ""; } : null,
      startAt: box.name === "end" ? () => understood.start || form.elements.start.value : null,
    });
  }
  form.addEventListener("input", (e) => {
    if (e.target.name in taken && e.isTrusted) taken[e.target.name] = "";      // typed over: it is matched by name again
    if (e.target.type === "date") { delete e.target.dataset.kept; e.target.closest(".field").classList.remove("unsure"); }
    if (e.target.type === "text") { e.target.closest(".field").classList.remove("unsure"); saveSoon(); }
  });
  form.addEventListener("change", () => { clearTimeout(timer); save(); });
  // Which box has the cursor, for "Follow the boxes": only the boxes that stand for a line of the sheet
  form.addEventListener("focusin", (e) => {
    const box = e.target.closest(".sheet-form") && e.target.name ? e.target.name : "";
    if (!box || box === inBox) { inBox = box; return; }
    inBox = box;
    if (view && follow && follow.checked) view.go(kept(PLACES)[box]);
  });
}

document.getElementById("w-files").addEventListener("change", (e) => addFiles([...e.target.files]));
// Sheets are added by dropping files from outside the page, anywhere on it. Something dragged from the page itself
// (the picture, a link, a piece of text) is never taken for a file to add.
let ownDrag = false;
document.addEventListener("dragstart", () => { ownDrag = true; });
document.addEventListener("dragend", () => { ownDrag = false; });
const filesFromOutside = (e) => !ownDrag && e.dataTransfer && [...e.dataTransfer.types].includes("Files");
document.addEventListener("dragover", (e) => {
  if (!filesFromOutside(e)) return;
  e.preventDefault();
  page.classList.add("is-dropping");
});
document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) page.classList.remove("is-dropping"); });
document.addEventListener("drop", (e) => {
  page.classList.remove("is-dropping");
  if (!filesFromOutside(e)) return;
  e.preventDefault();
  addFiles([...e.dataTransfer.files]);
});
document.addEventListener("healthtrio", (e) => { htSignedIn = Boolean(e.detail && e.detail.signed_in); maybeCheckCoverage(); });
