// Family sign-in. The password goes to /auth/login on this site; the server answers with a session cookie.
// Nothing is stored in the page, and the password is never put in an address.
const form = document.getElementById("login-form");
const note = document.getElementById("login-note");
const send = document.getElementById("login-send");

const target = () => {
  const next = new URLSearchParams(location.search).get("next") || "";
  const safe = next.startsWith("/") && !next.startsWith("//") && !next.includes("\\") && !next.startsWith("/login.html");
  return safe ? next : "./";
};

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const password = form.elements.password.value;
  if (!password) return;
  send.disabled = true;
  note.textContent = "";
  try {
    const reply = await fetch("auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password }),
    });
    let doc = {};
    try { doc = await reply.json(); } catch { /* handled below */ }
    if (!reply.ok) {
      note.dataset.kind = "error";
      note.textContent = doc.error || "That did not work. Try again.";
      form.elements.password.select();
    } else {
      note.dataset.kind = "ok";
      note.textContent = "Signed in.";
      location.replace(target());
      return;
    }
  } catch {
    note.dataset.kind = "error";
    note.textContent = "Cannot reach the home server. Check your connection and try again.";
  }
  send.disabled = false;
});
