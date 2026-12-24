// A box with a list to pick from. Click the box (or tab into it) and pick, or type a few letters to narrow the list:
// the first entry that starts with them is marked, and Enter or Tab takes it. What is typed and starts no entry
// stays as typed, for the server to make sense of (an address typed for a clinic, a time off the list).
//
//   <input type="text" name="language" data-list="w-languages">
//   <datalist id="w-languages"><option value="Spanish" data-find="Spanish - español"></option>…</datalist>
//
//   import { combo } from "../combo.js";
//   combo(input, { onpick: (option) => …, startAt: () => "4:30 PM" });
//
// The list is the template's. Each <option> gives the value to put in the box and may carry data-find (other ways it
// is found, separated by |), data-side (a few words beside it: "2 interpreters"), data-note (a second line),
// data-group (a heading where the group changes) and data-weight (a number: among the entries that fit what was typed,
// those with a weight above 0 come before those without, so the entry in use is offered before a namesake nobody uses). The server may replace the datalist's options: they are read again
// when they are no longer the same elements. `onpick` gets the option's value and
// its data- attributes; `startAt` names the value the list should open just after when the box's own is not on it.
//
// It looks like New appointment's dropdowns (enhanceCombo in static/newform.js), which only take a value from their
// list; those move here when that page's script becomes a module.

import { el } from "./core.js";

const MOST = 120;       // matches shown for what was typed
const plain = (text) => String(text || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "");

export function combo(input, { onpick = null, startAt = null } = {}) {
  if (input.dataset.combo) return;
  input.dataset.combo = "1";
  const source = document.getElementById(input.dataset.list);
  const list = el("ul", { class: "suggestions", role: "listbox", id: `${input.id || input.name}-list`, hidden: true });
  const wrap = el("div", { class: "combo-ui" });
  input.parentNode.insertBefore(wrap, input);
  wrap.append(input, list);
  input.classList.add("combo-input");
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-expanded", "false");
  input.setAttribute("aria-controls", list.id);

  let shown = [], active = -1, anchor = -1, choosing = false;      // anchor: the entry the arrow keys start from

  let read = { first: null, count: -1, all: [] };       // the list as last read from the datalist
  const options = () => {
    if (!source) return [];
    if (source.firstElementChild !== read.first || source.childElementCount !== read.count) {
      read = { first: source.firstElementChild, count: source.childElementCount, all: [...source.querySelectorAll("option")].map((o) => ({
        value: o.value, side: o.dataset.side || "", note: o.dataset.note || "", group: o.dataset.group || "", data: { ...o.dataset },
        weighed: "weight" in o.dataset, weight: Number(o.dataset.weight) || 0,
        keys: [o.value, ...(o.dataset.find || "").split("|")].map(plain).filter(Boolean),
      })) };
    }
    return read.all;
  };

  function close() {
    list.hidden = true;
    list.replaceChildren();
    active = -1;
    input.setAttribute("aria-expanded", "false");
  }

  // The list scrolls by itself: the page behind it stays where it is
  const bring = (li, top) => {
    if (!li) return;
    if (top) list.scrollTop = Math.max(0, li.offsetTop - 4);
    else if (li.offsetTop < list.scrollTop) list.scrollTop = li.offsetTop - 4;
    else if (li.offsetTop + li.offsetHeight > list.scrollTop + list.clientHeight) list.scrollTop = li.offsetTop + li.offsetHeight - list.clientHeight + 4;
  };

  function highlight() {
    const rows = list.querySelectorAll("li[role=option]");
    rows.forEach((li, i) => li.classList.toggle("active", i === active));
    bring(rows[active]);
  }

  function render(text) {
    const q = plain(text), all = options();
    shown = all;
    if (q) {      // each entry once; those that start with what was typed first, then those found by another start
      const seen = new Set();
      const fits = all.filter((o) => {
        const id = `${o.value}|${o.data.id || ""}`;
        if (seen.has(id) || !o.keys.some((k) => k.includes(q))) return false;
        seen.add(id);
        return true;
      });
      const rank = (o) => (o.weighed && !o.weight ? 3 : 0) + (o.keys[0].startsWith(q) ? 0 : o.keys.some((k) => k.startsWith(q)) ? 1 : 2);
      shown = [0, 1, 2, 3, 4, 5].flatMap((r) => fits.filter((o) => rank(o) === r)).slice(0, MOST);
    }
    list.replaceChildren();
    if (!shown.length) list.append(el("li", { class: "note" }, all.length ? "Not on the list. It is kept as typed." : "Nothing to pick from: type it."));
    const mine = plain(input.value);
    let group = null;
    const rows = [];
    shown.forEach((o, i) => {
      if (!q && o.group && o.group !== group) { rows.push(el("li", { class: "group" }, o.group)); group = o.group; }
      rows.push(el("li", { role: "option", class: o.keys[0] === mine ? "selected" : null, data: { at: i } },
        o.value, o.side ? el("span", { class: "side" }, o.side) : null, o.note ? el("small", {}, o.note) : null));
    });
    list.append(...rows);
    // The first entry is marked when it starts with what was typed; in a weighed list also when another of its names does
    const first = shown[0];
    active = q && first && (first.keys[0].startsWith(q) || (first.weighed && first.keys.some((k) => k.startsWith(q)))) ? 0 : -1;
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    const entries = [...list.querySelectorAll("li[role=option]")];
    if (active === 0) entries[0].classList.add("active");
    const own = entries.findIndex((li) => li.classList.contains("selected"));
    const after = !q && own < 0 && startAt ? shown.findIndex((o) => o.keys[0] === plain(startAt())) : -1;
    anchor = own >= 0 ? own : after;
    if (own >= 0) bring(entries[own], true);
    else if (after >= 0) bring(entries[Math.min(after + 1, entries.length - 1)], true);
    else list.scrollTop = 0;
    // The whole list is in the window: the page moves up for it, as far as the box itself stays in view
    const over = list.getBoundingClientRect().bottom + 8 - window.innerHeight;
    const room = input.getBoundingClientRect().top - (parseFloat(getComputedStyle(input).scrollMarginTop) || 0);
    if (over > 0 && room > 0) window.scrollBy(0, Math.min(over, room));
  }

  function choose(o) {
    input.value = o.value;
    close();
    if (onpick) onpick({ value: o.value, ...o.data });
    choosing = true;      // the page hears of it as of any change to the box
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    choosing = false;
  }

  list.addEventListener("mousedown", (e) => {       // a press on an entry takes it, and the cursor stays in the box
    e.preventDefault();
    const li = e.target.closest("li[role=option]");
    if (li) choose(shown[Number(li.dataset.at)]);
  });
  input.addEventListener("focus", () => { input.select(); render(""); });
  input.addEventListener("click", () => { if (list.hidden) render(""); });
  input.addEventListener("input", () => { if (!choosing) render(input.value); });
  input.addEventListener("keydown", (e) => {
    const rows = list.querySelectorAll("li[role=option]");
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (list.hidden) render(input.value);
      const count = list.querySelectorAll("li[role=option]").length;
      const at = active < 0 ? anchor : active;
      active = e.key === "ArrowDown" ? Math.min(at + 1, count - 1) : Math.max(at - 1, 0);
      highlight();
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (list.hidden) return;
      if (active >= 0 && rows[active]) choose(shown[active]);
      else if (shown.length && input.value.trim()) choose(shown[0]);
    } else if (e.key === "Escape") {
      close();
    } else if (e.key === "Tab" && !list.hidden) {     // moving on takes the marked one
      if (active >= 0 && shown[active] && shown[active].value !== input.value) choose(shown[active]);
      close();
    }
  });
  input.addEventListener("blur", () => setTimeout(close, 120));
}
