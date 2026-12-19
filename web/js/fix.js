// "Something not working?": show the app's live status and the steps to try, then tell the admin.
// The message goes to /push/help on this site; nothing is stored in the page.
import { startStatus, stateOf } from "./status.js";
import { who } from "./who.js";
import { h } from "./dom.js";
startStatus();

// Signed in: the name box starts filled in, and the admin is told which device this is.
const me = who();
if (me) document.getElementById("fix-name").value = me.name;

const form = document.getElementById("fix-form");
const note = document.getElementById("fix-note");
const send = document.getElementById("fix-send");
const messageLabel = document.getElementById("fix-message-label");
const LABELS = { access: "Anything the admin should know, such as the name you want on the account (optional, up to 300 characters)" };
const DEFAULT_LABEL = messageLabel.textContent;
const syncLabel = () => { messageLabel.textContent = LABELS[form.elements.kind.value] || DEFAULT_LABEL; };
form.addEventListener("change", syncLabel);
const say = (text, kind = "info") => { note.textContent = text; note.dataset.kind = kind; };

function show(id) {
  for (const section of document.querySelectorAll("[data-fix]")) section.hidden = section.dataset.fix !== id;
  form.hidden = false;
  note.textContent = "";
  refreshDown();
}

function refreshDown() {
  const picked = document.querySelector('input[name="app"]:checked');
  for (const section of document.querySelectorAll("[data-fix]")) {
    const down = !section.hidden && stateOf(section.dataset.fix) === "down";
    section.querySelector(".fix-down").hidden = !down;
  }
  return picked;
}
setInterval(refreshDown, 5000);

for (const radio of document.querySelectorAll('input[name="app"]')) radio.addEventListener("change", () => show(radio.value));

const params = new URLSearchParams(location.search);
const kindParam = params.get("kind");
const kindBox = kindParam && document.querySelector(`input[name="kind"][value="${CSS.escape(kindParam)}"]`);
if (kindBox) kindBox.checked = true;
const fromLink = params.get("app");
const preset = fromLink && document.querySelector(`input[name="app"][value="${CSS.escape(fromLink)}"]`);
if (preset) { preset.checked = true; show(preset.value); }
syncLabel();

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const app = document.querySelector('input[name="app"]:checked');
  if (!app) return say("Pick which app has the problem.", "error");
  send.disabled = true;
  try {
    const reply = await fetch("push/help", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ app: app.value, kind: form.elements.kind.value, message: form.elements.message.value, name: form.elements.name.value, device: me ? me.device : "", contact: form.elements.contact.value }),
    });
    let doc = {};
    try { doc = await reply.json(); } catch { /* handled below */ }
    if (!reply.ok) throw new Error(doc.error || "That did not go through. Try again in a few minutes.");
    form.elements.message.value = "";
    const told = doc.delivered > 0 ? "The admin has been told." : "The admin will see it the next time they check.";
    if (doc.outcome === "joined") say(`That app already has an open report (number ${doc.ticket}). Yours was added to it. ${told}`, "ok");
    else if (doc.outcome === "reopened") say(`That app was fixed earlier today, so report number ${doc.ticket} is open again. ${told}`, "ok");
    else say(`Sent as report number ${doc.ticket}. ${told}`, "ok");
    note.append(" ", h("a", { href: "tickets.html" }, "See what is going on"));
  } catch (error) {
    say(error.message || "Cannot reach the home server. Check your connection and try again.", "error");
  }
  send.disabled = false;
});
