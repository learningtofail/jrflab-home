"use strict";
// Sign out, plus two small things about being signed in:
//  - shows who is signed in on this device (from the plain home_who cookie the server sets at sign-in);
//  - once per visit, asks the server to renew the session, so a device that keeps visiting stays signed in.
(() => {
  const who = () => {
    const match = document.cookie.split("; ").find((c) => c.startsWith("home_who="));
    if (!match) return null;
    try {
      const [name, device] = decodeURIComponent(match.slice("home_who=".length)).split("|");
      return name ? { name, device: device || "" } : null;
    } catch { return null; }
  };

  document.addEventListener("DOMContentLoaded", () => {
    const person = who();
    if (!person) return;
    const label = person.device ? `Signed in as ${person.name} on ${person.device}` : `Signed in as ${person.name}`;
    for (const button of document.querySelectorAll(".sign-out")) button.title = label;
    const foot = document.querySelector(".foot p");
    if (foot) foot.append(document.createTextNode(` ${label}.`));
    let done = false;
    try { done = sessionStorage.getItem("jrf-renewed") === "1"; } catch { done = false; }
    if (!done) {
      fetch("auth/renew", { method: "POST" }).catch(() => {});
      try { sessionStorage.setItem("jrf-renewed", "1"); } catch { /* not kept: renews on every page instead */ }
    }
  });

  // Reports that changed since this device last looked: a count on the menu link and on the app icon.
  document.addEventListener("DOMContentLoaded", async () => {
    const link = document.querySelector('a[href="tickets.html"]');
    if (!link || !who()) return;
    try {
      const reply = await fetch("push/tickets/unread", { cache: "no-store" });
      if (!reply.ok) return;
      const { unread } = await reply.json();
      if (unread > 0 && !location.pathname.endsWith("tickets.html")) {
        link.textContent = `What\u2019s going on (${unread} new)`;
        if (navigator.setAppBadge) navigator.setAppBadge(unread).catch(() => {});
      } else if (navigator.clearAppBadge) navigator.clearAppBadge().catch(() => {});
    } catch { /* offline: no count */ }
  });

  document.addEventListener("click", async (event) => {
    const button = event.target.closest(".sign-out");
    if (!button) return;
    button.disabled = true;
    try { await fetch("auth/logout", { method: "POST" }); } catch { /* offline: nothing to end */ }
    try { sessionStorage.removeItem("jrf-renewed"); } catch { /* fine */ }
    location.replace("./");
  });
})();
