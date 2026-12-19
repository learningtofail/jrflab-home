"use strict";
// Small screens: the site menu becomes a drawer opened by a Menu button.
// - The button says what it does ("Menu") and reports whether the drawer is open (aria-expanded).
// - While open, the rest of the page is inert, Tab stays inside the drawer, Escape or a tap outside closes it,
//   and focus goes back to the button.
// - Without scripts (or on wide screens) the menu is just a row of links, so nothing depends on this file.
(() => {
  const button = document.querySelector(".menu-toggle");
  const menu = document.getElementById("site-menu");
  if (!button || !menu) return;
  const narrow = window.matchMedia("(max-width: 720px)");
  const outside = () => [...document.querySelectorAll("main, footer")];
  const backdrop = document.createElement("div");
  backdrop.className = "menu-backdrop";
  backdrop.hidden = true;
  document.body.append(backdrop);

  const focusable = () => [...document.querySelectorAll(".wordmark"), button, ...menu.querySelectorAll("a[href], button:not([hidden]):not([disabled])")];
  const isOpen = () => button.getAttribute("aria-expanded") === "true";

  function setOpen(open, { restoreFocus = true } = {}) {
    button.setAttribute("aria-expanded", String(open));
    document.documentElement.classList.toggle("menu-open", open);
    backdrop.hidden = !open;
    for (const part of outside()) part.inert = open;
    if (open) menu.querySelector("a, button")?.focus();
    else if (restoreFocus) button.focus();
  }

  function sync() {
    const small = narrow.matches;
    button.hidden = !small;
    document.documentElement.classList.toggle("menu-drawer", small);
    if (!small && isOpen()) setOpen(false, { restoreFocus: false });
    if (!small) for (const part of outside()) part.inert = false;
  }

  button.addEventListener("click", () => setOpen(!isOpen()));
  backdrop.addEventListener("click", () => setOpen(false));
  menu.addEventListener("click", (event) => { if (event.target.closest("a[href]")) setOpen(false, { restoreFocus: false }); });
  document.addEventListener("keydown", (event) => {
    if (!isOpen()) return;
    if (event.key === "Escape") { event.preventDefault(); setOpen(false); return; }
    if (event.key !== "Tab") return;
    const items = focusable();
    const first = items[0], last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  });
  narrow.addEventListener("change", sync);
  document.addEventListener("DOMContentLoaded", sync);
  sync();
})();
