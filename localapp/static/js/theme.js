// IRCO lookup's theme: light or dark.
//
// This is the one script loaded in the <head>, and it is not a module: it must run before the page is drawn, so that
// a dark page never flashes white. All it does is put data-theme="light" or "dark" on <html>, which is what the dark
// theme in site.css waits for, and run the header's switch.
//
// The theme is the one chosen with the switch, kept in this browser (localStorage "irco-theme"), or else what the
// computer is set to. Choosing the theme the computer has anyway forgets the choice, so the page follows the
// computer again. Without this script the page is light.
(function () {
  "use strict";
  var KEY = "irco-theme";
  var root = document.documentElement;
  var computer = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function stored() {
    try {
      var value = window.localStorage.getItem(KEY);
      return value === "dark" || value === "light" ? value : "";
    } catch (e) { return ""; }      // storage switched off: the choice lasts for this page only
  }
  function ofComputer() { return computer && computer.matches ? "dark" : "light"; }

  var picked = stored();
  function show() { root.setAttribute("data-theme", picked || ofComputer()); }
  show();

  function pick(theme) {
    picked = theme === ofComputer() ? "" : theme;
    try {
      if (picked) window.localStorage.setItem(KEY, picked);
      else window.localStorage.removeItem(KEY);
    } catch (e) { picked = theme; }
    root.setAttribute("data-theme", theme);
  }

  document.addEventListener("click", function (event) {
    var button = event.target && event.target.closest ? event.target.closest("[data-theme-switch]") : null;
    if (button) pick(root.getAttribute("data-theme") === "dark" ? "light" : "dark");
  });
  if (computer && computer.addEventListener) computer.addEventListener("change", show);       // the computer's setting changed
  window.addEventListener("storage", function (event) {                                       // switched in another tab
    if (event.key === KEY || event.key === null) { picked = stored(); show(); }
  });
})();
