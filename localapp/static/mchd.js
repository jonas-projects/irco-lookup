// MCHD batch: report scan -> HealthTrio coverage -> Boostlingo. The rows live here; the server plans them.
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const drop = $("mb-drop"), files = $("mb-files"), status = $("mb-status"), stepStatus = $("mb-step-status");
  const tbody = $("mb-rows");
  let rows = [];            // each: report fields + booking (from the server) + _on (ticked) + _open (details shown)
  let busy = false;
  let previews = [];        // the report's page images ({src, w, h}); rows' boxes ([page, x0, y0, x1, y1]) point into them
  let report = [];          // the report as read ({headers, rows, sources}), shown as text to copy from
  const UNSURE = /^The scan wasn't sure of (.+?):/;

  const EDITABLE = [["date", "Visit date"], ["time", "Time"], ["duration", "Minutes"], ["dept", "Dept"], ["patient", "Patient (LAST, FIRST)"],
    ["dob", "DOB"], ["mrn", "MRN"], ["phone", "Phone"], ["language", "Language"], ["medicaid", "Medicaid ID"], ["csn", "Appt CSN"], ["provider", "Provider"]];
  const GENDERS = ["", "Female Preferred", "Female Only", "Male Preferred", "Male Only"];

  function el(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "class") e.className = v; else if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : document.createTextNode(String(k)));
    return e;
  }

  async function post(url, body, isForm) {
    const resp = await fetch(url, isForm ? { method: "POST", body } : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    let data = {};
    try { data = await resp.json(); } catch (e) { data = { error: `The app answered HTTP ${resp.status}.` }; }
    if (!resp.ok && !data.error) data.error = `The app answered HTTP ${resp.status}.`;
    data._status = resp.status;
    return data;
  }

  const plain = (r) => { const o = {}; for (const [k, v] of Object.entries(r)) if (!k.startsWith("_") && k !== "booking") o[k] = v; return o; };
  const ready = (r) => r.booking && !r.booking.problems.length && r.booking.query && Object.keys(r.booking.query).length;
  // "Coverage not checked" is every row's state before step 1, not something to deal with in its details.
  const troubled = (r) => !!(r.booking && r.booking.problems.some((p) => !/^Coverage not checked/.test(p)));
  // A row with problems starts open so they can be dealt with; once they're gone it closes, and a
  // problem that turns up later (after the coverage check, say) opens it again.
  const carry = (old, fresh) => ({ ...fresh, _on: old._on, _open: troubled(fresh) !== troubled(old) ? troubled(fresh) : old._open });

  // --- scanning -----------------------------------------------------------------------------
  async function scan(list) {
    if (busy || !list.length) return;
    busy = true; drop.classList.add("busy");
    status.textContent = `Reading ${list.length} file${list.length > 1 ? "s" : ""}…`;
    const fd = new FormData();
    list.forEach((f, i) => fd.append("files", f, f.name || `pasted-${i + 1}.png`));
    const data = await post("/mchd/scan", fd, true);
    busy = false; drop.classList.remove("busy");
    if (data.error) { status.textContent = data.error; return; }
    const offset = previews.length;   // this scan's pages go after the ones already here
    previews = previews.concat(data.previews || []);
    for (const r of data.rows) for (const k of Object.keys(r.boxes || {})) r.boxes[k] = [r.boxes[k][0] + offset, ...r.boxes[k].slice(1)];
    report = report.concat(data.report || []);
    renderReport();
    const added = data.rows.map((r) => ({ ...r, _on: true, _open: troubled(r) }));
    rows = rows.concat(added);
    status.textContent = `${added.length} appointment${added.length === 1 ? "" : "s"} read.` + ((data.problems || []).length ? " " + data.problems.join(" ") : "");
    $("mb-clear").hidden = false;
    render();
  }
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); scan([...e.dataTransfer.files]); });
  files.addEventListener("change", () => { scan([...files.files]); files.value = ""; });
  document.addEventListener("paste", (e) => {
    if (e.target.closest && e.target.closest("input, textarea, select")) return;
    const list = [...(e.clipboardData?.files || [])];
    if (list.length) { e.preventDefault(); scan(list); }
  });
  $("mb-clear").addEventListener("click", () => {
    rows = []; previews = []; report = []; renderReport(); render(); status.textContent = ""; stepStatus.textContent = ""; $("mb-results").replaceChildren(); $("mb-dupes").replaceChildren(); $("mb-clear").hidden = true;
  });

  // --- the report as text (to copy names from) ------------------------------------------------
  function renderReport() {
    $("mb-report").hidden = !report.length;
    $("mb-report-tables").replaceChildren(...report.map((t) => el("div", { class: "mb-report-table" },
      el("p", { class: "muted small", text: `From ${t.sources.join(", ")} · ${t.rows.length} rows` }),
      el("div", { class: "table-wrap" }, el("table", { class: "mb-report-grid" },
        el("thead", {}, el("tr", {}, t.headers.map((h) => el("th", { text: h })))),
        el("tbody", {}, t.rows.map((r) => el("tr", {}, r.map((c) => el("td", { text: c }))))))))));
  }

  function asTsv() {   // Google Sheets: tabs between cells; a cell with a line break, tab or quote in quotes
    const cell = (c) => (/[\t\n"]/.test(c) ? `"${String(c).replace(/"/g, '""')}"` : String(c));
    return report.map((t) => [t.headers, ...t.rows].map((r) => r.map(cell).join("\t")).join("\n")).join("\n\n");
  }

  $("mb-report-copy").addEventListener("click", async () => {
    const text = asTsv();
    let ok = false;
    try { await navigator.clipboard.writeText(text); ok = true; } catch (e) { ok = false; }
    if (!ok) {   // the clipboard API can be refused; a copy event works from a click
      const put = (e) => { e.clipboardData.setData("text/plain", text); e.preventDefault(); };
      document.addEventListener("copy", put, { once: true });
      ok = document.execCommand("copy");
      document.removeEventListener("copy", put);
    }
    $("mb-report-copy").textContent = ok ? "Copied" : "Couldn't copy: select the table instead";
    setTimeout(() => { $("mb-report-copy").textContent = "Copy all for Google Sheets"; }, 2500);
  });

  // --- the table ----------------------------------------------------------------------------
  function coverageCell(r) {
    const b = r.booking, c = r.coverage;
    if (!b.kind) return el("span", { class: "muted", text: "Not checked" });
    const label = b.kind === "COA" ? "CareOregon" : "MCHD";
    const why = r.coverage_override ? "chosen by hand" : c ? (c.status === "active" ? c.plan || c.product : c.status === "expired" ? "no eligibility that day" : "not found in HealthTrio") : "";
    return el("span", {}, el("span", { class: `pill ${b.kind === "COA" ? "mb-coa" : "mb-mchd"}`, text: label }), why ? el("span", { class: "muted small", text: " " + why }) : null);
  }

  function render() {
    $("mb-steps").hidden = $("mb-table-card").hidden = !rows.length;
    tbody.replaceChildren();
    rows.forEach((r, i) => {
      const b = r.booking;
      const ok = ready(r);
      const tr = el("tr", { class: `mb-row${ok ? "" : " mb-problem"}`, title: r._open ? "Click to hide the details" : "Click to see the details",
        onclick: (e) => {
          if (e.target.closest("input, button, a, select, label") || String(window.getSelection && window.getSelection()).length) return;
          r._open = !r._open; render();
        } },
        el("td", {}, el("input", { type: "checkbox", checked: r._on, "aria-label": "Include this row", onchange: (e) => { r._on = e.target.checked; summary(); } })),
        el("td", {}, el("button", { type: "button", class: "mb-toggle", "aria-expanded": String(r._open), text: r._open ? "▾" : "▸", onclick: () => { r._open = !r._open; render(); } })),
        el("td", {}, `${b.weekday} ${b.date}`, el("br"), el("span", { class: "muted small", text: `${b.appt_time} · ${b.minutes ?? "?"} min` })),
        el("td", {}, b.start ? `${b.start} – ${b.end}` : "—",
          b.group ? el("div", {}, el("span", { class: "pill mb-group-pill", title: b.group_role === "next" ? "Held, then offered to whoever takes the group's first appointment" : "Broadcast; whoever takes it is offered the rest of the group",
            text: `Group ${b.group}${b.group_role === "first" ? " · first" : b.group_role === "next" ? " · next" : ""}` })) : null),
        el("td", {}, b.clinic || r.dept || "?", b.dental ? el("span", { class: "muted small", text: " dental" }) : null),
        el("td", {}, `${b.last}, ${b.first}`, el("br"), el("span", { class: "muted small", text: `DOB ${b.dob || "?"} · MRN ${b.mrn || "?"}` })),
        el("td", {}, b.language || "?", b.gender ? el("span", { class: "muted small", text: ` · ${b.gender}` }) : null,
          b.requested ? el("span", { class: "muted small", text: ` · wants ${b.requested}` }) : null),
        el("td", {}, coverageCell(r)),
        el("td", {}, ok ? el("span", { class: "mb-ok", text: "Ready" }) : el("span", { class: "mb-bad", text: b.problems[0] + (b.problems.length > 1 ? ` (+${b.problems.length - 1})` : "") })));
      tbody.append(tr);
      if (r._open) tbody.append(el("tr", { class: "mb-detail" }, el("td", { colspan: "9" }, details(r, i))));
    });
    summary();
  }

  function summary() {
    const on = rows.filter((r) => r._on);
    const ok = on.filter(ready).length;
    const kinds = { COA: 0, MCHD: 0, "": 0 };
    rows.forEach((r) => { kinds[r.booking.kind] = (kinds[r.booking.kind] || 0) + 1; });
    $("mb-summary").textContent = `${rows.length} appointments · ${kinds.COA} CareOregon, ${kinds.MCHD} MCHD, ${kinds[""]} not checked · ${ok} of ${on.length} ticked are ready`;
    $("mb-all").checked = rows.length > 0 && on.length === rows.length;
  }
  $("mb-all").addEventListener("change", (e) => { rows.forEach((r) => { r._on = e.target.checked; }); render(); });

  // A cell cut out of the report's page image, as the Table from image page shows it
  function snippet(box, maxW, maxH) {
    const page = box && previews[box[0]];
    if (!page) return null;
    const pad = 6;
    const x0 = Math.max(0, box[1] - pad), y0 = Math.max(0, box[2] - pad);
    const w = Math.min(page.w, box[3] + pad) - x0, h = Math.min(page.h, box[4] + pad) - y0;
    if (w <= 0 || h <= 0) return null;
    const zoom = Math.max(1, Math.min(3, (maxW || 420) / w, (maxH || 90) / h));
    const d = el("div", { class: "mb-snippet", role: "img", "aria-label": "From the report" });
    d.style.width = `${Math.round(w * zoom)}px`;
    d.style.height = `${Math.round(h * zoom)}px`;
    d.style.backgroundImage = `url("${page.src}")`;
    d.style.backgroundSize = `${Math.round(page.w * zoom)}px ${Math.round(page.h * zoom)}px`;
    d.style.backgroundPosition = `${-Math.round(x0 * zoom)}px ${-Math.round(y0 * zoom)}px`;
    return d;
  }
  const labelOf = (key) => (EDITABLE.find(([k]) => k === key) || [key, key])[1];

  function details(r, i) {
    const b = r.booking;
    const box = el("div", { class: "mb-details" });
    // The scan's doubts first: each with its piece of the report, "Looks right", and the other readings
    const doubts = b.problems.map((p) => (p.match(UNSURE) || [])[1]).filter(Boolean).map((f) => f.replace(/ /g, "_"));
    const others = b.problems.filter((p) => !UNSURE.test(p));
    if (others.length) box.append(el("ul", { class: "mb-problems" }, others.map((p) => el("li", { text: p }))));
    if (doubts.length) {
      box.append(el("div", { class: "mb-checks" }, el("p", { class: "small" }, el("strong", { text: "Check against the report" })),
        doubts.map((key) => el("div", { class: "mb-check" },
          el("div", { class: "mb-check-head" }, el("span", { class: "small", text: `${labelOf(key)}: ` }), el("strong", { text: r[key] || "(blank)" })),
          snippet((r.boxes || {})[key]) || el("p", { class: "muted small", text: "No image for this one." }),
          el("div", { class: "actions" },
            el("button", { type: "button", class: "btn small", text: "Looks right", onclick: () => { r.unsure = (r.unsure || []).filter((u) => u !== key); replan(i); } }),
            ((r.alts || {})[key] || []).map((a) => el("button", { type: "button", class: "btn ghost small", title: "Use this reading instead", text: a,
              onclick: () => { r[key] = a; r.unsure = (r.unsure || []).filter((u) => u !== key); replan(i); } })),
            el("span", { class: "muted small", text: "or fix it in the box below" }))))));
    }
    const peek = el("div", { class: "mb-peek", hidden: true });   // the focused field's piece of the report
    box.append(peek);
    const grid = el("div", { class: "mb-fields" });
    for (const [key, label] of EDITABLE) {
      const unsure = (r.unsure || []).includes(key);
      grid.append(el("label", { class: unsure ? "mb-unsure" : "" }, el("span", { text: label + (unsure ? " (check)" : "") }),
        el("input", { type: "text", value: r[key] || "",
          onfocus: () => { const s = snippet((r.boxes || {})[key], 560, 70); peek.replaceChildren(...(s ? [el("span", { class: "muted small", text: `${label} in the report:` }), s] : [])); peek.hidden = !s; },
          onchange: (e) => { r[key] = e.target.value; r.unsure = (r.unsure || []).filter((u) => u !== key); replan(i); } })));
    }
    const gsel = el("select", { onchange: (e) => { r.gender = e.target.value; replan(i); } }, GENDERS.map((g) => el("option", { value: g, text: g || "No preference", selected: (b.gender || "") === g })));
    grid.append(el("label", {}, el("span", { text: "Gender" }), gsel));
    grid.append(el("label", {}, el("span", { text: "Requested interpreter" }),
      el("input", { type: "text", value: r.requested || "", placeholder: "Full name: offered to them first, or only (by language)", onchange: (e) => { r.requested = e.target.value; replan(i); } })));
    const csel = el("select", { onchange: (e) => { r.coverage_override = e.target.value; replan(i); } },
      [["", "From HealthTrio"], ["COA", "CareOregon Networks"], ["MCHD", "Multco Health Division"]].map(([v, t]) => el("option", { value: v, text: t, selected: (r.coverage_override || "") === v })));
    grid.append(el("label", {}, el("span", { text: "Book on" }), csel));
    grid.append(el("label", {}, el("span", { text: "Group (back-to-back, one interpreter)" }),
      el("input", { type: "text", value: r.group || "", maxlength: "3", placeholder: "e.g. A; blank for none", onchange: (e) => { r.group = e.target.value.trim().toUpperCase(); replan(i); } })));
    box.append(grid);
    if (b.gender_note) box.append(el("p", { class: "muted small", text: `Gender from the notes: “${b.gender_note}”` }));
    for (const [k, label] of [["notes", "Appt notes"], ["comments", "Permanent comments"], ["visit_type", "Visit type"], ["plan", "Benefit plan (Epic)"]])
      if (r[k]) box.append(el("p", { class: "small" }, el("strong", { text: label + ": " }), r[k]));
    const c = r.coverage;
    if (c) box.append(el("p", { class: "small" }, el("strong", { text: "HealthTrio: " }),
      c.status === "active" ? `${c.first} ${c.last} · DOB ${c.dob} · ${c.member_id} · ${c.plan} (found by ${c.how})` : `${c.status} (searched by ${c.how})`));
    if (b.subject) box.append(el("p", { class: "small" }, el("strong", { text: "Subject: " }), b.subject));
    if (b.new_url) box.append(el("p", {}, el("a", { href: b.new_url, target: "_blank", rel: "noopener", text: "Open in New appointment" })));
    return box;
  }

  // Plans every row again (a group's checks need all its rows); keeps what's ticked and open.
  async function replanAll(extra) {
    const data = await post("/mchd/plan", { rows: rows.map(plain), ...(extra || {}) });
    if (data.error) { stepStatus.textContent = data.error; return false; }
    rows = data.rows.map((r, k) => carry(rows[k], r));
    render();
    return true;
  }
  const replan = () => replanAll();

  $("mb-groups").addEventListener("click", async () => {
    if (busy || !rows.length) return;
    busy = true; stepStatus.textContent = "Finding back-to-back appointments…";
    const ok = await replanAll({ suggest_groups: true });
    busy = false;
    if (ok) {
      const n = new Set(rows.map((r) => r.booking.group).filter(Boolean)).size;
      stepStatus.textContent = n ? `${n} group${n > 1 ? "s" : ""} suggested. Change a row's group in its details.` : "No back-to-back appointments found.";
    }
  });

  // --- HealthTrio ---------------------------------------------------------------------------
  let signedIn = false;
  function showHealthTrio(s) {
    signedIn = !!s.signed_in;
    $("mb-ht-state").textContent = s.signed_in ? "HealthTrio: signed in." : s.signing_in ? "HealthTrio: sign in in the HealthTrio Chrome window, and leave it open." : `HealthTrio: not signed in.${s.error ? " " + s.error : ""}`;
    $("mb-ht-open").hidden = !!s.signed_in;
  }
  async function pollHealthTrio() {
    const s = await post("/mchd/healthtrio", {});
    showHealthTrio(s);
    if (s.signing_in) setTimeout(pollHealthTrio, 2000);
  }
  $("mb-ht-open").addEventListener("click", async () => { showHealthTrio(await post("/mchd/healthtrio", { action: "open" })); setTimeout(pollHealthTrio, 2000); });
  pollHealthTrio();

  $("mb-check").addEventListener("click", async () => {
    if (busy) return;
    if (!signedIn) { stepStatus.textContent = "Sign in to HealthTrio first."; return; }
    busy = true;
    const todo = rows.map((r, i) => i).filter((i) => rows[i]._on && !rows[i].coverage);
    let n = 0;
    for (const i of todo) {
      stepStatus.textContent = `Checking coverage ${++n} of ${todo.length}…`;
      const data = await post("/mchd/coverage", { rows: [plain(rows[i])] });
      if (data.signed_out) { stepStatus.textContent = data.error; showHealthTrio({ signed_in: false }); break; }
      if (data.error) { rows[i].booking.problems = [data.error, ...rows[i].booking.problems]; continue; }
      rows[i] = carry(rows[i], data.rows[0]);
      render();
    }
    if (n === todo.length) stepStatus.textContent = todo.length ? `Checked ${todo.length}.` : "Every ticked row is checked already.";
    busy = false;
    await replanAll();   // groups are checked across rows
  });

  // --- saving -------------------------------------------------------------------------------
  // Broadcast right after creating, or later at a time (queued by the app, as on New appointment).
  const broadcastAt = $("mb-broadcast-at");
  const broadcastLater = () => document.querySelector("[name=mb_broadcast_when]:checked")?.value === "later";
  broadcastAt.addEventListener("input", () => { document.querySelector("[name=mb_broadcast_when][value=later]").checked = true; });
  const whenText = () => (broadcastLater() && broadcastAt.value ? ` at ${broadcastAt.value.replace("T", " ")}` : "");

  async function save(acknowledge) {
    const chosen = rows.filter((r) => r._on && ready(r));
    if (!chosen.length) { stepStatus.textContent = "No ticked row is ready."; return; }
    if (!acknowledge && !confirm(`Create ${chosen.length} appointment${chosen.length > 1 ? "s" : ""} in Boostlingo and broadcast them${whenText()}?`)) return;
    busy = true; stepStatus.textContent = acknowledge ? "Creating…" : "Checking Boostlingo for duplicates…";
    const data = await post("/mchd/save", { rows: chosen.map(plain), acknowledge: !!acknowledge,
      broadcast_when: broadcastLater() ? "later" : "now", broadcast_at: broadcastLater() ? broadcastAt.value : "" });
    busy = false;
    if (data.error) { stepStatus.textContent = data.error; return; }
    const dupes = $("mb-dupes"); dupes.replaceChildren();
    if (data.needs_ack) {
      stepStatus.textContent = "Some are already in Boostlingo: same MRN, same start and end. Untick those, then create.";
      dupes.append(el("section", { class: "card pad mb-dupe-card" }, el("h2", { text: "Possible duplicates" }), el("p", { class: "muted small", text: "Appointments on any account with the same MRN and the same start and end time." }),
        data.duplicates.map((g) => el("div", { class: "mb-dupe" }, el("p", {}, el("strong", { text: g.label })),
          el("ul", {}, g.matches.slice(0, 6).map((m) => el("li", { class: m.likely ? "mb-bad" : "" },
            el("a", { href: m.boostlingo_url, target: "_blank", rel: "noopener", text: `#${m.number}` }), ` ${m.time}–${m.end_time} · ${m.account} · ${m.language} · ${m.subject} · ${m.status}`))))),
        el("div", { class: "actions" }, el("button", { type: "button", class: "btn small", text: "Create anyway", onclick: () => { dupes.replaceChildren(); save(true); } }))));
      return;
    }
    const out = $("mb-results");
    out.replaceChildren(el("section", { class: "card pad" }, el("h2", { text: "Created" }),
      el("ul", {}, (data.results || []).map((r) => el("li", { class: r.ok ? "" : "mb-bad" }, r.ok ? el("a", { href: r.boostlingo_url, target: "_blank", rel: "noopener", text: `#${r.number || r.id}` }) : "Not created",
        ` ${r.label}`, r.ok && r.broadcast ? ` · ${r.broadcast.said ? r.broadcast.said : !r.broadcast.ok ? r.broadcast.error : r.broadcast.scheduled ? `broadcast scheduled for ${r.broadcast.due} (see Broadcasts)` : `broadcast to ${r.broadcast.sent}`}` : "",
        r.ok && r.held ? ` · group ${r.group}: held for whoever takes the first (see Broadcasts)` : "", r.ok ? "" : ` · ${r.error}`))),
      (data.skipped || []).length ? el("p", { class: "muted small", text: `Skipped ${data.skipped.length}: ${data.skipped.map((s) => s.label + " (" + s.error + ")").join("; ")}` }) : null));
    const done = new Set((data.results || []).filter((r) => r.ok).map((r) => r.label));
    rows.forEach((r) => { const b = r.booking; if (done.has(`${b.date} ${b.appt_time} · ${b.clinic} · ${b.first} ${b.last} · ${b.language}`)) r._on = false; });
    stepStatus.textContent = `Created ${done.size}.`;
    render();
  }
  $("mb-save").addEventListener("click", () => save(false));
})();
