// Details: a scheduling call's "Set 15-min billing". The server says first what it would write; "Yes, set it" writes.

import { api, busy, statusLine } from "../core.js";

const box = document.getElementById("billing");
if (box) {
  const url = box.dataset.url, id = Number(box.dataset.id);
  const ask = document.getElementById("billing-ask"), confirmBox = document.getElementById("billing-confirm");
  const confirmText = document.getElementById("billing-confirm-text"), status = document.getElementById("billing-status");
  ask.addEventListener("click", async () => {
    const done = busy(ask, "Checking…");
    const got = await api(url, { json: { id } });   // no confirm: nothing is written
    done();
    if (!got.ok) { statusLine(status, got.error, "error"); return; }
    confirmText.textContent = got.data.text;
    confirmBox.hidden = false;
    ask.disabled = true;
  });
  document.getElementById("billing-no").addEventListener("click", () => { confirmBox.hidden = true; ask.disabled = false; });
  document.getElementById("billing-yes").addEventListener("click", async (e) => {
    const done = busy(e.currentTarget, "Setting…");
    const got = await api(url, { json: { id, confirm: true } });
    done();
    confirmBox.hidden = true;
    ask.disabled = false;
    statusLine(status, got.ok ? got.data.said : got.error, got.ok ? "ok" : "error");
  });
}
