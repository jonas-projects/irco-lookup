// Day view: the filters act at once (no reload), a line picked opens in the panel beside the list (its history is read
// then), and the keys move through the day. Without this script the chips and the form are plain links and a GET form.
//
// Keys: ↑ ↓ or j k move, Enter opens the details page, / searches, Esc closes the panel, ← → go to the day before or after.
// The address keeps the filters and the line picked (?b=<number>), so a reload or a link opens the same view.

import { api } from "../core.js";

const list = document.getElementById("day-lines");
if (list) {
  const form = document.getElementById("day-filters");
  const panel = document.getElementById("day-panel");
  const empty = document.getElementById("day-empty");
  const count = document.getElementById("day-count");
  const clear = document.querySelector(".day-clear");
  const showInput = document.getElementById("day-show");
  const chips = Array.from(form.querySelectorAll(".chip[data-show]"));
  const lines = Array.from(list.querySelectorAll(".line"));
  const groups = JSON.parse(list.dataset.groups);
  const defaultShow = list.dataset.defaultShow;
  const panelHint = panel.innerHTML;
  const histories = new Map();   // number -> the history fragment, read once per page
  let picked = null;

  form.querySelector(".day-filter-go").hidden = true;   // the filters act as they change

  const state = () => ({
    show: showInput.value || defaultShow,
    lang: form.elements.lang.value, type: form.elements.type.value, account: form.elements.account.value,
    q: form.elements.q.value.trim().toLowerCase(),
  });

  const matches = (line, s) =>
    groups[s.show].includes(line.dataset.group) && (s.show !== "needs" || line.dataset.needs === "1")
    && (!s.lang || line.dataset.lang === s.lang) && (!s.type || line.dataset.type === s.type)
    && (!s.account || line.dataset.account === s.account) && (!s.q || line.dataset.text.includes(s.q));

  function apply() {
    const s = state();
    let shown = 0, lastHour = null;
    for (const line of lines) {
      const on = matches(line, s);
      line.hidden = !on;
      if (!on) continue;
      shown += 1;
      line.querySelector(".line-hour").textContent = line.dataset.hour !== lastHour ? line.dataset.hour : "";
      lastHour = line.dataset.hour;
    }
    empty.hidden = shown > 0;
    count.textContent = `Showing ${shown} of ${lines.length}.`;
    for (const chip of chips) {
      if (chip.dataset.show === s.show) chip.setAttribute("aria-current", "true"); else chip.removeAttribute("aria-current");
    }
    const filtered = s.show !== defaultShow || s.lang || s.type || s.account || s.q;
    if (clear) clear.hidden = !filtered;
    if (picked && picked.hidden) pick(null);
    remember();
  }

  function remember() {   // the address says what is on screen, so a reload or a copied link opens the same
    const url = new URL(window.location.href);
    const s = state();
    for (const [key, value] of [["show", s.show === defaultShow ? "" : s.show], ["lang", s.lang], ["type", s.type],
                                ["account", s.account], ["q", form.elements.q.value.trim()], ["b", picked ? picked.dataset.number : ""]]) {
      if (value) url.searchParams.set(key, value); else url.searchParams.delete(key);
    }
    url.hash = "";
    history.replaceState(null, "", url);
  }

  async function pick(line, { scroll = false } = {}) {
    if (picked) picked.classList.remove("is-picked");
    picked = line;
    if (!line) {
      panel.innerHTML = panelHint;
      panel.classList.remove("is-open");
      remember();
      return;
    }
    line.classList.add("is-picked");
    if (scroll) line.scrollIntoView({ block: "nearest" });
    const template = document.getElementById(`d-${line.dataset.number}`);
    panel.replaceChildren(template.content.cloneNode(true));
    panel.classList.add("is-open");
    remember();
    const slot = panel.querySelector("[data-slot=history]");
    if (!slot || !line.dataset.history) return;
    const number = line.dataset.number;
    let html = histories.get(number);
    if (html === undefined) {
      const got = await api(line.dataset.history);
      if (got.ok) histories.set(number, (html = got.data.html.history));   // a failure is tried again the next time
      else html = "";
      if (!got.ok && picked === line) { slot.replaceChildren(Object.assign(document.createElement("p"), { className: "small t-bad", textContent: got.error })); return; }
    }
    if (picked === line) slot.innerHTML = html;   // rendered by the server from fragments/day_history.html
  }

  // --- the filters -------------------------------------------------------------------------------
  for (const chip of chips) {
    chip.addEventListener("click", (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return;
      event.preventDefault();
      showInput.value = chip.dataset.show === defaultShow ? "" : chip.dataset.show;
      apply();
    });
  }
  form.addEventListener("change", apply);
  form.elements.q.addEventListener("input", apply);
  form.addEventListener("submit", (event) => { event.preventDefault(); apply(); });
  if (clear) clear.addEventListener("click", (event) => {
    event.preventDefault();
    showInput.value = "";
    for (const name of ["lang", "type", "account", "q"]) form.elements[name].value = "";
    apply();
  });

  // --- picking a line ----------------------------------------------------------------------------
  list.addEventListener("click", (event) => {
    const line = event.target.closest(".line");
    if (!line || event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return;   // a new tab: let the link work
    event.preventDefault();
    pick(line === picked ? null : line);
  });
  panel.addEventListener("click", (event) => {
    if (event.target.closest("[data-close]")) { pick(null); return; }
    const flag = event.target.closest("a[data-number]");   // a flag naming another booking: go to its line
    const other = flag && document.getElementById(`b-${flag.dataset.number}`);
    if (!other || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    if (other.hidden) { showInput.value = "all"; apply(); }
    pick(other, { scroll: true });
  });

  // --- keys --------------------------------------------------------------------------------------
  document.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.target instanceof Element && event.target.closest("input, select, textarea")) {
      if (event.key === "Escape") event.target.blur();
      return;
    }
    const visible = lines.filter((line) => !line.hidden);
    const at = visible.indexOf(picked);
    if (event.key === "ArrowDown" || event.key === "j") {
      event.preventDefault();
      pick(visible[Math.min(visible.length - 1, at + 1)] || null, { scroll: true });
    } else if (event.key === "ArrowUp" || event.key === "k") {
      event.preventDefault();
      pick(visible[Math.max(0, at - 1)] || null, { scroll: true });
    } else if (event.key === "Enter" && picked) {
      window.location.href = picked.querySelector(".line-what").href;
    } else if (event.key === "/") {
      event.preventDefault();
      form.elements.q.focus();
    } else if (event.key === "Escape" && picked) {
      pick(null);
    } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      const go = document.querySelector(`[data-day=${event.key === "ArrowLeft" ? "prev" : "next"}]`);
      if (go) window.location.href = go.href;
    }
  });

  // --- on load: the line the address names, or the one a link points at -----------------------------
  const asked = new URLSearchParams(window.location.search).get("b") || (window.location.hash.match(/^#b-(\d+)$/) || [])[1];
  const start = asked && document.getElementById(`b-${asked}`);
  if (start) {
    if (start.hidden) { showInput.value = "all"; apply(); }
    pick(start, { scroll: true });
  }
}
