"use strict";
// Light is the default. Dark applies only when the reader picks it; the choice is kept on this device.
(() => {
  const KEY = "jrf-theme";
  const root = document.documentElement;
  root.classList.add("js");
  if (window.matchMedia("(max-width: 720px)").matches) root.classList.add("menu-drawer");   // before first paint, so no flash of the open row           // styles that only make sense when scripts run (the drawer menu) hang off this
  let saved = null;
  try { saved = localStorage.getItem(KEY); } catch { saved = null; }
  root.dataset.theme = saved === "dark" ? "dark" : "light";

  function label(button) {
    button.textContent = root.dataset.theme === "dark" ? "Light theme" : "Dark theme";
  }

  document.addEventListener("DOMContentLoaded", () => {
    for (const button of document.querySelectorAll(".theme-toggle")) {
      label(button);
      button.hidden = false;
      button.addEventListener("click", () => {
        root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
        try { localStorage.setItem(KEY, root.dataset.theme); } catch { /* private mode: not kept */ }
        for (const b of document.querySelectorAll(".theme-toggle")) label(b);
      });
    }
  });
})();
