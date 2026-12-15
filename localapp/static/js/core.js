// IRCO lookup's shared script, loaded on every page as a module.
//
// A page's own script imports what it needs:   import { api, el, busy, statusLine, copyText, poll } from "./core.js";
// (from a script in static/js/pages/:           "../core.js")
// It also runs the HealthTrio pill in the header, on every page.
//
// Addresses never appear in a script: an element carries its own in a data- attribute written by the template.

// Ask the server and get one shape back, whatever happened:
//   { ok: true,  status, data }             the server's JSON
//   { ok: false, status, error, data }      error is one sentence to show the scheduler
// It never throws. `json` sends a JSON body, `form` a form (a <form> element or FormData); with neither, a GET.
export async function api(url, { json, form, method } = {}) {
  const options = { method: method || (json !== undefined || form ? "POST" : "GET"), headers: { Accept: "application/json" }, credentials: "same-origin" };
  if (json !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(json);
  } else if (form) {
    options.body = form instanceof FormData ? form : new FormData(form);
  }
  let resp;
  try {
    resp = await fetch(url, options);
  } catch (e) {
    return { ok: false, status: 0, error: "IRCO lookup isn't answering. Is it still running?", data: null };
  }
  let data = null;
  try { data = await resp.json(); } catch (e) { /* not JSON: an error page */ }
  const said = data && typeof data.error === "string" ? data.error : "";
  if (!resp.ok || said || (data && data.ok === false)) {
    return { ok: false, status: resp.status, error: said || `IRCO lookup answered ${resp.status}.`, data };
  }
  return { ok: true, status: resp.status, data };
}

// Build an element: el("button", { class: "btn small", type: "button", data: { id: 7 }, onclick: fn }, "Save").
// Children are elements or text; text is always added as text, never as markup.
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name === "class") node.className = value;
    else if (name === "data") Object.assign(node.dataset, value);
    else if (name.startsWith("on") && typeof value === "function") node.addEventListener(name.slice(2), value);
    else if (value === true) node.setAttribute(name, "");
    else node.setAttribute(name, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

// Disable a button while something runs, and say so on it. Returns the function that puts it back:
//   const done = busy(button, "Saving…");  try { … } finally { done(); }
export function busy(button, label) {
  if (!button) return () => {};
  const was = { text: button.textContent, disabled: button.disabled };
  button.disabled = true;
  if (label) button.textContent = label;
  return () => { button.disabled = was.disabled; button.textContent = was.text; };
}

// Say what happened in a status line (an element with aria-live). kind: "" (plain), "ok" or "error".
export function statusLine(node, text, kind = "") {
  if (!node) return;
  node.textContent = text || "";
  node.classList.toggle("error-text", kind === "error");
  node.classList.toggle("ok-text", kind === "ok");
}

// Put text on the clipboard. True when it worked.
export async function copyText(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(text); return true; }
  } catch (e) { /* fall through to the old way */ }
  const box = el("textarea", { class: "offscreen", readonly: true });
  box.value = text;
  document.body.append(box);
  box.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  box.remove();
  return ok;
}

// Call step() now and again after each wait it asks for. step() returns the milliseconds until the next call,
// or nothing to stop. Returns a function that stops it.
export function poll(step) {
  let timer = null, stopped = false;
  async function turn() {
    if (stopped) return;
    let wait;
    try { wait = await step(); } catch (e) { wait = 0; }
    if (!stopped && wait > 0) timer = setTimeout(turn, wait);
  }
  turn();
  return () => { stopped = true; clearTimeout(timer); };
}

// --- The HealthTrio pill in the header: signed in (green), signing in (amber), or not (grey) -----------------
// Clicking it opens the HealthTrio Chrome window to sign in. The app keeps a signed-in session alive on its own.
// Other scripts hear each new state as a "healthtrio" event on the document.
function healthTrioPill() {
  const pill = document.getElementById("ht-pill");
  if (!pill || !pill.dataset.url) return;
  const ask = async (body) => {
    const got = await api(pill.dataset.url, { json: body });
    return got.data || { error: "unreachable" };
  };
  function show(s) {
    pill.classList.remove("ht-ok", "ht-wait", "ht-off");
    if (s.signed_in) {
      pill.classList.add("ht-ok");
      pill.textContent = "HealthTrio ✓";
      pill.title = "Signed in to HealthTrio" + (s.verified_ago != null ? `; session checked ${s.verified_ago < 90 ? "just now" : Math.round(s.verified_ago / 60) + " min ago"}` : "") + ". The app keeps the session alive. Click to open the window.";
    } else if (s.signing_in) {
      pill.classList.add("ht-wait");
      pill.textContent = "HealthTrio: sign in";
      pill.title = "The HealthTrio Chrome window is open: sign in there and leave it open.";
    } else {
      pill.classList.add("ht-off");
      pill.textContent = "HealthTrio: off";
      pill.title = (s.error || "Not signed in to HealthTrio; CareOregon coverage can't be checked.") + " Click to open the sign-in window.";
    }
    document.dispatchEvent(new CustomEvent("healthtrio", { detail: s }));
  }
  // A "check" exercises the session from inside the tab (the truth); a plain status only reads the tabs (cheap).
  let stop = null, check = true;
  const watch = () => {
    if (stop) stop();
    stop = poll(async () => {
      const s = await ask(check ? { action: "check" } : {});
      show(s);
      check = Boolean(s.signing_in);   // while signing in, check every few seconds so a fresh sign-in is verified at once
      return s.signing_in ? 3000 : 60000;
    });
  };
  pill.addEventListener("click", async (e) => { e.preventDefault(); show(await ask({ action: "open" })); check = true; watch(); });
  watch();
}

// --- The header's menus (Batch, History): one open at a time, closed again by a click elsewhere or by Escape ----
function headerMenus() {
  const menus = [...document.querySelectorAll(".site-header details.menu")];
  if (!menus.length) return;
  const closeAll = (except) => menus.forEach((m) => { if (m !== except) m.open = false; });
  menus.forEach((m) => m.addEventListener("toggle", () => { if (m.open) closeAll(m); }));
  document.addEventListener("click", (e) => { if (!e.target.closest(".site-header details.menu")) closeAll(null); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const open = menus.find((m) => m.open);
    if (open) { open.open = false; open.querySelector("summary").focus(); }
  });
}

healthTrioPill();
headerMenus();
