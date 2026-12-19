"use strict";
// Sign out: ends the sign-in on this device, then reloads. With the family sign-in on, that lands on the sign-in form.
document.addEventListener("click", async (event) => {
  const button = event.target.closest(".sign-out");
  if (!button) return;
  button.disabled = true;
  try { await fetch("auth/logout", { method: "POST" }); } catch { /* offline: nothing to end */ }
  location.replace("./");
});
