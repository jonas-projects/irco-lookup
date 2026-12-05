// Table from image: send pasted/dropped screenshots and PDFs to /table/scan, show the cells it read
// in an editable grid, show the image of the selected cell to check it, and copy the grid in a
// form Google Sheets pastes into cells (HTML table, with tab-separated text as a fallback).
(function () {
  "use strict";

  const drop = document.getElementById("ts-drop");
  const input = document.getElementById("ts-files");
  const status = document.getElementById("ts-status");
  const results = document.getElementById("ts-results");
  const clear = document.getElementById("ts-clear");
  const tpl = document.getElementById("ts-table-tpl");
  const loupe = document.getElementById("ts-loupe");
  const loupeImg = document.getElementById("ts-loupe-img");
  const loupeLabel = document.getElementById("ts-loupe-label");
  const altsBox = document.getElementById("ts-alts");
  const sources = document.getElementById("ts-sources");
  const pagesBox = document.getElementById("ts-pages");

  const previews = [];   // page images, shared by all tables; boxes point into this
  const tables = [];     // {headers, rows, unsure, alts, boxes, sources, skip: Set, el}
  let busy = false;

  const pref = (key, fallback) => { try { const v = localStorage.getItem(key); return v === null ? fallback : v === "1"; } catch (e) { return fallback; } };
  const setPref = (key, on) => { try { localStorage.setItem(key, on ? "1" : "0"); } catch (e) { /* private window */ } };

  function say(text, bad) {
    status.textContent = text;
    status.classList.toggle("bad", !!bad);
  }

  // --- Getting files in ---------------------------------------------------------------------

  async function scan(files) {
    files = files.filter((f) => f && (f.type.startsWith("image/") || f.type === "application/pdf" || /\.pdf$/i.test(f.name)));
    if (!files.length) { say("That wasn't an image or a PDF.", true); return; }
    if (busy) { say("Still reading the last one…"); return; }
    busy = true;
    drop.classList.add("busy");
    const pages = files.length === 1 ? (files[0].name || "image") : `${files.length} files`;
    say(`Reading ${pages}… (a few seconds per page)`);
    const form = new FormData();
    files.forEach((f, i) => form.append("files", f, f.name || `pasted-${i + 1}.png`));
    try {
      const resp = await fetch("/table/scan", { method: "POST", body: form, credentials: "same-origin" });
      const data = await resp.json().catch(() => ({ error: `The server answered ${resp.status}.` }));
      if (!resp.ok || data.error) throw new Error(data.error || `The server answered ${resp.status}.`);
      add(data);
      const rows = data.tables.reduce((n, t) => n + t.rows.length, 0);
      const extra = data.problems && data.problems.length ? ` Skipped: ${data.problems.join("; ")}` : "";
      say(`Read ${rows} row${rows === 1 ? "" : "s"}.${extra}`, !!extra && !rows);
    } catch (err) {
      say(err.message || String(err), true);
    } finally {
      busy = false;
      drop.classList.remove("busy");
      input.value = "";
    }
  }

  document.addEventListener("paste", (e) => {
    if (e.target.closest && e.target.closest("[contenteditable]")) return;   // pasting into a cell
    const files = Array.from(e.clipboardData ? e.clipboardData.files : []);
    if (files.length) { e.preventDefault(); scan(files); }
  });
  input.addEventListener("change", () => scan(Array.from(input.files)));
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("over")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); scan(Array.from(e.dataTransfer.files)); });
  document.addEventListener("dragover", (e) => e.preventDefault());
  document.addEventListener("drop", (e) => { if (!drop.contains(e.target)) { e.preventDefault(); scan(Array.from(e.dataTransfer.files)); } });
  clear.addEventListener("click", () => {
    tables.length = 0; previews.length = 0;
    results.innerHTML = ""; pagesBox.innerHTML = "";
    sources.hidden = true; clear.hidden = true; loupe.hidden = true;
    say("");
  });

  // --- Results ------------------------------------------------------------------------------

  const norm = (h) => h.toLowerCase().replace(/[^a-z]/g, "").slice(0, 4);
  const sameHeaders = (a, b) => a.length === b.length && a.filter((h, i) => norm(h) === norm(b[i])).length >= 0.6 * a.length;

  function add(data) {
    const offset = previews.length;
    data.previews.forEach((p) => {
      previews.push(p);
      const fig = document.createElement("figure");
      const img = document.createElement("img");
      img.src = p.src; img.alt = p.label; img.loading = "lazy";
      const cap = document.createElement("figcaption");
      cap.textContent = p.label;
      fig.append(img, cap);
      pagesBox.append(fig);
    });
    data.tables.forEach((t) => {
      t.boxes = t.boxes.map((row) => row.map((b) => [b[0] + offset, b[1], b[2], b[3], b[4]]));
      const same = tables.find((o) => sameHeaders(o.headers, t.headers));
      if (same) {
        ["rows", "unsure", "alts", "boxes", "sources"].forEach((k) => { same[k] = same[k].concat(t[k]); });
        render(same);
      } else {
        t.skip = new Set();
        tables.push(t);
        render(t);
      }
    });
    sources.hidden = !previews.length;
    clear.hidden = !tables.length;
  }

  function render(t) {
    if (!t.el) {
      t.el = tpl.content.firstElementChild.cloneNode(true);
      results.append(t.el);
      const withHeaders = t.el.querySelector(".ts-with-headers");
      withHeaders.checked = pref("ts-with-headers", false);
      withHeaders.addEventListener("change", () => setPref("ts-with-headers", withHeaders.checked));
      t.el.querySelector(".ts-copy").addEventListener("click", (e) => copy(t, e.currentTarget));
      t.el.querySelector(".ts-csv").addEventListener("click", () => download(t));
    }
    t.el.querySelector(".ts-title").textContent = tables.length > 1 ? `Table ${tables.indexOf(t) + 1}` : "Table";
    const head = t.el.querySelector("thead");
    const body = t.el.querySelector("tbody");
    head.innerHTML = ""; body.innerHTML = "";
    const hr = document.createElement("tr");
    t.headers.forEach((h, c) => {
      const th = document.createElement("th");
      const b = document.createElement("button");
      b.type = "button"; b.className = "ts-col"; b.textContent = h;
      b.title = "Leave this column out of the copy (click again to put it back)";
      const sync = () => { th.classList.toggle("ts-off", t.skip.has(c)); b.setAttribute("aria-pressed", t.skip.has(c) ? "true" : "false"); body.querySelectorAll(`td[data-c="${c}"]`).forEach((td) => td.classList.toggle("ts-off", t.skip.has(c))); };
      b.addEventListener("click", () => { t.skip.has(c) ? t.skip.delete(c) : t.skip.add(c); sync(); });
      if (t.skip.has(c)) th.classList.add("ts-off");
      th.append(b); hr.append(th);
    });
    head.append(hr);
    t.rows.forEach((row, r) => {
      const tr = document.createElement("tr");
      row.forEach((val, c) => {
        const td = document.createElement("td");
        td.contentEditable = "plaintext-only";
        if (td.contentEditable !== "plaintext-only") td.contentEditable = "true";
        td.spellcheck = false;
        td.dataset.r = r; td.dataset.c = c;
        td.textContent = val;
        if (t.unsure[r][c]) td.classList.add("ts-unsure");
        if (t.skip.has(c)) td.classList.add("ts-off");
        td.addEventListener("focus", () => show(t, r, c, td));
        td.addEventListener("input", () => {
          t.rows[r][c] = td.innerText.replace(/\n$/, "");
          if (t.unsure[r][c]) { t.unsure[r][c] = false; td.classList.remove("ts-unsure"); td.classList.add("ts-checked"); meta(t); }
        });
        td.addEventListener("keydown", (e) => {
          if (e.key === "Enter" && !e.shiftKey) {   // Enter: the cell below (Shift+Enter: a line break)
            e.preventDefault();
            const next = body.querySelector(`td[data-r="${r + 1}"][data-c="${c}"]`);
            if (next) next.focus(); else td.blur();
          } else if (e.key === "Escape") td.blur();
        });
        tr.append(td);
      });
      body.append(tr);
    });
    meta(t);
  }

  function meta(t) {
    const left = t.unsure.reduce((n, row) => n + row.filter(Boolean).length, 0);
    const parts = [`${t.rows.length} row${t.rows.length === 1 ? "" : "s"}`, `${t.headers.length} columns`, `from ${t.sources.join(", ")}`];
    t.el.querySelector(".ts-meta").textContent = parts.join(" · ") + (left ? ` · ${left} cell${left === 1 ? "" : "s"} to check` : " · nothing flagged");
  }

  // --- Checking a cell against the image -------------------------------------------------------

  function show(t, r, c, td) {
    const box = t.boxes[r] && t.boxes[r][c];
    const page = box && previews[box[0]];
    if (!page) { loupe.hidden = true; return; }
    const pad = 6;
    const x0 = Math.max(0, box[1] - pad), y0 = Math.max(0, box[2] - pad);
    const w = Math.min(page.w, box[3] + pad) - x0, h = Math.min(page.h, box[4] + pad) - y0;
    const maxW = Math.min(560, window.innerWidth - 60), maxH = 220;
    const zoom = Math.max(1, Math.min(4, maxW / w, maxH / h));
    loupeImg.style.width = `${Math.round(w * zoom)}px`;
    loupeImg.style.height = `${Math.round(h * zoom)}px`;
    loupeImg.style.backgroundImage = `url("${page.src}")`;
    loupeImg.style.backgroundSize = `${Math.round(page.w * zoom)}px ${Math.round(page.h * zoom)}px`;
    loupeImg.style.backgroundPosition = `${-Math.round(x0 * zoom)}px ${-Math.round(y0 * zoom)}px`;
    loupeLabel.textContent = `${t.headers[c]} · row ${r + 1}`;
    altsBox.innerHTML = "";
    const alts = (t.alts[r] && t.alts[r][c]) || [];
    if (alts.length && t.unsure[r][c]) {
      const p = document.createElement("p");
      p.className = "muted small"; p.textContent = "Other readings:";
      altsBox.append(p);
      alts.forEach((a) => {
        const b = document.createElement("button");
        b.type = "button"; b.className = "pill ts-alt"; b.textContent = a.replace(/\n/g, " ⏎ ");
        b.addEventListener("mousedown", (e) => e.preventDefault());   // keep the cell selected
        b.addEventListener("click", () => {
          td.textContent = a;
          t.rows[r][c] = a;
          t.unsure[r][c] = false;
          td.classList.remove("ts-unsure"); td.classList.add("ts-checked");
          meta(t);
          altsBox.innerHTML = "";
        });
        altsBox.append(b);
      });
    }
    loupe.hidden = false;
    place(td);
  }

  // Beside the cell: under it when there's room, otherwise above it.
  function place(td) {
    const cell = td.getBoundingClientRect();
    const box = loupe.getBoundingClientRect();
    const gap = 8;
    let top = cell.bottom + gap;
    if (top + box.height > window.innerHeight - gap) top = Math.max(gap, cell.top - box.height - gap);
    const left = Math.min(Math.max(gap, cell.left), window.innerWidth - box.width - gap);
    loupe.style.top = `${Math.round(top)}px`;
    loupe.style.left = `${Math.round(left)}px`;
  }
  window.addEventListener("scroll", () => { if (!loupe.hidden && document.activeElement.closest(".ts-grid td")) place(document.activeElement); }, true);
  window.addEventListener("resize", () => { if (!loupe.hidden && document.activeElement.closest(".ts-grid td")) place(document.activeElement); });

  document.addEventListener("focusout", () => setTimeout(() => {
    if (!document.activeElement || !document.activeElement.closest || !document.activeElement.closest(".ts-grid td")) loupe.hidden = true;
  }, 0));

  // --- Copy and download --------------------------------------------------------------------

  function grid(t) {
    const cols = t.headers.map((_, c) => c).filter((c) => !t.skip.has(c));
    const rows = t.rows.map((row) => cols.map((c) => row[c] || ""));
    if (t.el.querySelector(".ts-with-headers").checked) rows.unshift(cols.map((c) => t.headers[c]));
    return rows;
  }

  const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const quoted = (s, sep) => (s.includes(sep) || s.includes("\n") || s.includes('"')) ? `"${s.replace(/"/g, '""')}"` : s;

  async function copy(t, button) {
    const rows = grid(t);
    const html = "<table>" + rows.map((r) => "<tr>" + r.map((v) => `<td>${esc(v).replace(/\n/g, "<br>")}</td>`).join("") + "</tr>").join("") + "</table>";
    const text = rows.map((r) => r.map((v) => quoted(v, "\t")).join("\t")).join("\n");
    const label = button.textContent;
    let ok = false;
    try {
      if (!window.ClipboardItem || !navigator.clipboard || !navigator.clipboard.write) throw new Error("no clipboard API");
      await navigator.clipboard.write([new ClipboardItem({
        "text/html": new Blob([html], { type: "text/html" }),
        "text/plain": new Blob([text], { type: "text/plain" }),
      })]);
      ok = true;
    } catch (err) {
      ok = copyByEvent(html, text);   // older way, allowed where the clipboard API isn't
    }
    button.textContent = ok ? `Copied ${rows.length} row${rows.length === 1 ? "" : "s"}` : "Couldn't copy";
    if (!ok) say("The browser didn't allow copying. Use Download CSV instead.", true);
    setTimeout(() => { button.textContent = label; }, 2200);
  }

  function copyByEvent(html, text) {
    const put = (e) => {
      e.clipboardData.setData("text/html", html);
      e.clipboardData.setData("text/plain", text);
      e.preventDefault();
    };
    document.addEventListener("copy", put, true);
    try { return document.execCommand("copy"); } catch (e) { return false; } finally { document.removeEventListener("copy", put, true); }
  }

  function download(t) {
    const rows = grid(t);
    const csv = "﻿" + rows.map((r) => r.map((v) => quoted(v, ",")).join(",")).join("\r\n") + "\r\n";
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    a.download = `table-${new Date().toISOString().slice(0, 10)}.csv`;
    document.body.append(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  }
})();
