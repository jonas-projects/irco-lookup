// Watches: check now, add a watch, mark one done or stop it, copy the drafted email to the interpreter, and set a
// scheduling call's interpreter pay to 15 minutes (the server says first what it would write; "Yes, set it" writes).

import { api, busy, copyText, statusLine } from "../core.js";

const page = document.getElementById("watches");
if (page) {
  const status = document.getElementById("watch-status");
  const reloadSoon = () => setTimeout(() => window.location.reload(), 900);

  const check = document.querySelector(".watch-check");
  if (check) check.addEventListener("click", async () => {
    const done = busy(check, "Checking…");
    const got = await api(check.dataset.url, { json: {} });
    done();
    statusLine(status, got.ok ? got.data.said : got.error, got.ok ? "ok" : "error");
    if (got.ok && (got.data.fired || got.data.ended)) reloadSoon();
  });

  const add = page.querySelector("form.watch-add");
  // The hours count only for "still unfilled"; a reminder alone needs its time
  const kind = document.getElementById("watch-kind"), hours = document.getElementById("watch-hours");
  const remind = document.getElementById("watch-remind"), optional = document.getElementById("watch-remind-optional");
  const syncKind = () => {
    if (!kind) return;
    if (hours) hours.disabled = kind.value !== "unfilled";
    if (remind) remind.required = kind.value === "reminder";
    if (optional) optional.hidden = kind.value === "reminder";
  };
  if (kind) { kind.addEventListener("change", syncKind); syncKind(); }
  if (add) add.addEventListener("submit", async (e) => {
    e.preventDefault();
    const button = add.querySelector("button[type=submit]"), note = add.querySelector(".add-status");
    const done = busy(button, "Adding…");
    const got = await api(add.getAttribute("action"), { json: Object.fromEntries(new FormData(add)) });
    done();
    statusLine(note, got.ok ? got.data.said : got.error, got.ok ? "ok" : "error");
    if (got.ok) reloadSoon();
  });

  // Edit: the note and the reminder, in a form under the watch
  page.addEventListener("submit", async (e) => {
    const form = e.target.closest(".watch-edit-form");
    if (!form) return;
    e.preventDefault();
    const id = form.closest(".watch-edit").dataset.for, note = form.querySelector(".edit-status"), button = form.querySelector("button[type=submit]");
    const done = busy(button, "Saving…");
    const got = await api(page.dataset.edit, { json: { id, ...Object.fromEntries(new FormData(form)) } });
    done();
    statusLine(note, got.ok ? got.data.said : got.error, got.ok ? "ok" : "error");
    if (got.ok) reloadSoon();
  });

  page.addEventListener("click", async (e) => {
    const editBtn = e.target.closest(".watch-edit-open, .watch-edit-cancel");
    if (editBtn) {
      // the form sits under the watch (its own table row in the list), found by the watch's id
      const opening = editBtn.classList.contains("watch-edit-open");
      const id = opening ? editBtn.closest("[data-id]").dataset.id : editBtn.closest(".watch-edit").dataset.for;
      const box = [...page.querySelectorAll(".watch-edit")].find((b) => b.dataset.for === id);
      const open = [...page.querySelectorAll("[data-id]")].find((i) => i.dataset.id === id).querySelector(".watch-edit-open");
      box.hidden = !opening;
      open.hidden = opening;
      if (opening) {
        const text = box.querySelector("textarea");
        text.focus();
        text.setSelectionRange(text.value.length, text.value.length);
      }
      return;
    }
    const settleBtn = e.target.closest(".watch-settle");
    if (settleBtn) {
      const item = settleBtn.closest("[data-id]"), note = item.querySelector(".settle-status");
      const done = busy(settleBtn, "Saving…");
      const got = await api(page.dataset.settle, { json: { id: item.dataset.id, status: settleBtn.dataset.status } });
      done();
      if (!got.ok) { statusLine(note, got.error, "error"); return; }
      page.querySelectorAll(".watch-edit").forEach((b) => { if (b.dataset.for === item.dataset.id) b.remove(); });
      item.remove();
      return;
    }
    const billing = e.target.closest(".watch-billing, .billing-yes, .billing-no");
    if (billing) {
      const item = billing.closest("[data-appointment]"), id = Number(item.dataset.appointment);
      const confirmBox = item.querySelector(".billing-confirm"), note = item.querySelector(".billing-status");
      const ask = item.querySelector(".watch-billing");
      if (billing.classList.contains("billing-no")) { confirmBox.hidden = true; ask.disabled = false; return; }
      const confirm = billing.classList.contains("billing-yes");
      const done = busy(billing, confirm ? "Setting…" : "Checking…");
      const got = await api(page.dataset.billing, { json: confirm ? { id, confirm: true } : { id } });
      done();
      if (!got.ok) { statusLine(note, got.error, "error"); return; }
      if (!confirm) {
        item.querySelector(".billing-text").textContent = got.data.text;
        confirmBox.hidden = false;
        ask.disabled = true;
        return;
      }
      confirmBox.hidden = true;
      ask.disabled = false;
      statusLine(note, got.data.said, "ok");
      return;
    }
    const copy = e.target.closest(".copy-to, .copy-subject, .copy-body");
    if (copy) {
      const box = copy.closest(".mail-draft"), note = box.querySelector(".copy-note");
      const [value, label] = copy.classList.contains("copy-to") ? [box.dataset.to, "Address"]
        : copy.classList.contains("copy-subject") ? [box.querySelector(".draft-subject").value, "Subject"] : [box.querySelector(".draft-body").value, "Body"];
      statusLine(note, (await copyText(value)) ? label + " copied" : "Couldn't copy; select it and copy by hand");
    }
  });

  // "Open in mail" carries the subject and body as they stand in the boxes
  page.querySelectorAll(".mail-draft").forEach((box) => {
    const link = box.querySelector(".mail-link");
    if (!link) return;
    const refresh = () => {
      link.href = "mailto:" + encodeURIComponent(box.dataset.to) + "?subject=" + encodeURIComponent(box.querySelector(".draft-subject").value)
        + "&body=" + encodeURIComponent(box.querySelector(".draft-body").value);
    };
    refresh();
    box.addEventListener("input", refresh);
  });
}
