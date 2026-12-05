/* Copied email page: the bookmarklet puts the email text in the address's hash (never sent to the
   server); show it in the box and offer a Copy button. */
(function () {
  "use strict";
  var box = document.getElementById("email_text"), btn = document.getElementById("copy_btn"), status = document.getElementById("copy_status");
  if (!box) return;
  var raw = location.hash ? location.hash.slice(1) : "";
  if (raw) {
    try { box.value = decodeURIComponent(raw); } catch (e) { box.value = raw; }
    // keep the text out of the browser history / address bar once shown
    if (window.history && window.history.replaceState) window.history.replaceState(null, "", location.pathname);
  }
  function say(text) { if (status) status.textContent = text; }
  function copy() {
    var text = box.value;
    if (!text) { say("Nothing to copy."); return; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { say("Copied. Paste it into Claude Code."); }, function () { fallback(text); });
    } else fallback(text);
  }
  function fallback() {
    box.focus();
    box.select();
    try { document.execCommand("copy"); say("Copied. Paste it into Claude Code."); } catch (e) { say("Press Ctrl+C to copy the selected text."); }
  }
  btn.addEventListener("click", copy);
  if (box.value) { box.focus(); box.select(); }
})();
