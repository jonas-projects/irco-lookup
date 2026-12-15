// OHP check: a running check's progress is refreshed in place every few seconds.
(function () {
  "use strict";
  const running = [...document.querySelectorAll(".ohp-job")].filter((s) => s.dataset.state === "running");
  if (!running.length) return;
  async function tick() {
    let anyRunning = false;
    for (const box of running) {
      let d;
      try {
        const resp = await fetch("/ohp/status?job=" + encodeURIComponent(box.dataset.job), { credentials: "same-origin" });
        d = await resp.json();
      } catch (e) { continue; }
      if (!d || d.error) continue;
      box.querySelector(".ohp-state").textContent = d.state;
      box.querySelector(".ohp-progress").textContent = d.done + " of " + d.total + " checked";
      const a = box.querySelector(".ohp-active"); if (a) a.textContent = d.active + " active";
      box.querySelector(".ohp-note").textContent = d.note || "";
      const bar = box.querySelector("progress"); if (bar) { bar.max = d.total || 1; bar.value = d.total ? d.done : 0; }
      if (d.state === "running") anyRunning = true;
      else if (box.dataset.state === "running") { box.dataset.state = d.state; location.reload(); return; }
    }
    if (anyRunning) setTimeout(tick, 4000);
  }
  setTimeout(tick, 4000);
})();
