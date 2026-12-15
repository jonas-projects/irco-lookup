// Saved bookings: "Broadcast" on a booking that wasn't broadcast at save time, and "Edit" on a subject,
// both without leaving the page. IRCO lookup reads the appointment in Boostlingo first: a broadcast goes
// only when it is still New with nobody invited; a subject edit is saved the way Boostlingo's own Update
// Appointment form saves it, and the cell then shows what Boostlingo has.
(function () {
  "use strict";

  function noteIn(cell, cls, text) {
    let note = cell.querySelector(".broadcast-note");
    if (!note) { note = document.createElement("span"); note.className = "small broadcast-note"; cell.appendChild(document.createElement("br")); cell.appendChild(note); }
    note.className = "small broadcast-note " + cls;
    note.textContent = text;
  }

  document.querySelectorAll("form.saved-broadcast").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const cell = form.closest("td");
      const button = form.querySelector("button[type=submit]");
      button.disabled = true;
      button.textContent = "Checking…";
      let data;
      try {
        const resp = await fetch(form.action, { method: "POST", body: new FormData(form), headers: { Accept: "application/json" }, credentials: "same-origin" });
        data = await resp.json();
      } catch (err) { data = { ok: false, error: "IRCO lookup didn't answer." }; }
      if (data.ok) {
        const n = data.sent || 0;
        form.replaceWith(Object.assign(document.createElement("span"), { textContent: n + " interpreter" + (n === 1 ? "" : "s"), title: (data.names || []).join(", ") }));
        noteIn(cell, "muted", data.said || ("sent just now" + (data.banned ? ", " + data.banned + " banned skipped" : "") + (data.broadcast_only ? ", broadcast-only rule" : "")));
        return;
      }
      if (data.already) {
        // Boostlingo has it already: the button goes, what it shows stays
        form.replaceWith(Object.assign(document.createElement("span"), { textContent: data.state || "Handled" }));
        noteIn(cell, "muted", data.error || "Already handled in Boostlingo.");
        return;
      }
      button.disabled = false;
      button.textContent = "Broadcast";
      noteIn(cell, "error", data.said || data.error || "Couldn't broadcast.");
    });
  });

  document.querySelectorAll("form.saved-subject").forEach((form) => {
    const text = form.querySelector(".subject-text");
    const edit = form.querySelector(".subject-edit");
    const box = form.querySelector(".subject-box");
    const input = form.querySelector(".subject-input");
    const save = form.querySelector("button[type=submit]");
    const prefix = form.getAttribute("data-prefix") || "";
    let note = null;
    const say = (cls, msg) => {
      if (!note) { note = document.createElement("span"); form.appendChild(note); }
      note.className = "small subject-note " + cls;
      note.textContent = msg;
    };
    const open = (on) => { box.hidden = !on; edit.hidden = on; if (on) { input.value = text.textContent; input.focus(); } };
    edit.addEventListener("click", () => open(true));
    form.querySelector(".subject-cancel").addEventListener("click", () => { open(false); if (note) note.textContent = ""; });
    form.querySelector(".subject-travel").addEventListener("click", () => {
      if (!/travel pay/i.test(input.value)) input.value = prefix + input.value.trim();
      input.focus();
      input.setSelectionRange(2, 3);   // the hours, in case it isn't 1
    });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const wanted = input.value.replace(/\s+/g, " ").trim();
      if (!wanted) { say("error", "The subject can't be empty."); return; }
      save.disabled = true;
      save.textContent = "Saving…";
      let data;
      try {
        const resp = await fetch(form.action, { method: "POST", body: new FormData(form), headers: { Accept: "application/json" }, credentials: "same-origin" });
        data = await resp.json();
      } catch (err) { data = { ok: false, error: "IRCO lookup didn't answer." }; }
      save.disabled = false;
      save.textContent = "Save";
      if (!data.ok) { say("error", data.error || "Couldn't change the subject."); return; }
      text.textContent = data.subject || wanted;
      open(false);
      say(data.warning ? "error" : "muted", data.unchanged ? "no change" : "changed in Boostlingo" + (data.state ? " · " + data.state : "")
        + (data.interpreters ? " · " + data.interpreters + " interpreter" + (data.interpreters === 1 ? "" : "s") + " on it" : "") + (data.warning ? " · " + data.warning : ""));
    });
  });
})();
