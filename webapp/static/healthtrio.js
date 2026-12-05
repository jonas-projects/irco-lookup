// The HealthTrio pill in the header, on every page: signed in (green), signing in (amber), or not (grey).
// Clicking it opens the HealthTrio Chrome window to sign in. The app keeps a signed-in session alive on its own.
(function () {
  "use strict";
  const pill = document.getElementById("ht-pill");
  if (!pill) return;
  let timer = null;
  async function post(body) {
    try {
      const resp = await fetch("/mchd/healthtrio", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      return await resp.json();
    } catch (e) { return { error: "unreachable" }; }
  }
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
  async function poll(check) {
    const s = await post(check ? { action: "check" } : {});
    show(s);
    clearTimeout(timer);
    // while signing in, check every few seconds so a fresh sign-in is verified at once; otherwise read the status each minute
    timer = setTimeout(() => poll(s.signing_in), s.signing_in ? 3000 : 60000);
  }
  pill.addEventListener("click", async (e) => { e.preventDefault(); show(await post({ action: "open" })); poll(true); });
  poll(true);
})();
