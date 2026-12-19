// "What's going on": every report, who is affected, and what the admin said. Anyone signed in sees all of it
// except account requests (the server only sends those to the person who asked). Text goes in as text, never HTML.
import { h, ago } from "./dom.js";

const open = document.getElementById("tickets-open");
const done = document.getElementById("tickets-done");
const note = document.getElementById("tickets-note");
const say = (text, kind) => { note.dataset.kind = kind || ""; note.textContent = text; };

async function call(path, body) {
  const reply = await fetch(path, body === undefined ? { cache: "no-store" } : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  let doc = {};
  try { doc = await reply.json(); } catch { /* handled below */ }
  if (!reply.ok) throw new Error(doc.error || "That did not go through. Try again in a few minutes.");
  return doc;
}

function card(ticket) {
  const closed = ticket.status === "fixed" || ticket.status === "wontfix";
  const vote = ticket.kind === "report" && !closed ? h("button", {
    class: "btn", type: "button", "aria-pressed": String(ticket.voted),
    onclick: async () => {
      try { await call("push/tickets/vote", { id: ticket.id }); await load(); } catch (error) { say(error.message, "error"); }
    },
  }, ticket.voted ? "I have this too (on)" : "I have this too", ` · ${ticket.votes}`) : null;
  const comments = ticket.comments.map((c) => h("li", { class: c.admin ? "from-admin" : "" },
    h("strong", null, c.who), ": ", c.body, " ", h("span", { class: "when" }, ago(c.when))));
  const form = ticket.kind === "report" && !closed ? h("form", {
    class: "ticket-comment",
    onsubmit: async (event) => {
      event.preventDefault();
      const input = event.target.elements.body;
      if (!input.value.trim()) return;
      try { await call("push/tickets/comment", { id: ticket.id, body: input.value }); await load(); } catch (error) { say(error.message, "error"); }
    },
  }, h("label", { for: `c-${ticket.id}` }, "Add a comment"),
    h("input", { id: `c-${ticket.id}`, name: "body", type: "text", maxlength: "500", autocomplete: "off" }),
    h("button", { class: "btn", type: "submit" }, "Send")) : null;
  return h("li", { class: "ticket", dataset: { status: ticket.status } },
    h("h3", null, `#${ticket.id} ${ticket.title}`, ticket.mine ? h("span", { class: "tag" }, "Yours") : null, ticket.unread ? h("span", { class: "tag" }, "New") : null),
    h("p", { class: "ticket-status" }, h("strong", null, ticket.label), `  ·  opened ${ago(ticket.created)}, last change ${ago(ticket.changed)}`),
    ticket.message ? h("p", { class: "yours" }, `You wrote: ${ticket.message}`) : null,
    comments.length ? h("ul", { class: "ticket-thread", "aria-label": "Comments" }, comments) : null,
    h("div", { class: "ticket-actions" }, vote, form));
}

async function load() {
  const { tickets, unread } = await call("push/tickets");
  const active = tickets.filter((t) => !["fixed", "wontfix"].includes(t.status));
  open.replaceChildren(...(active.length ? active.map(card) : [h("li", null, "Nothing is open. Everything is working as far as the admin knows.")]));
  const closed = tickets.filter((t) => ["fixed", "wontfix"].includes(t.status));
  done.replaceChildren(...(closed.length ? closed.map(card) : [h("li", null, "Nothing closed recently.")]));
  if (unread > 0) { call("push/tickets/seen", {}).catch(() => {}); }
  if (navigator.clearAppBadge) navigator.clearAppBadge().catch(() => {});
}

load().catch((error) => say(error.message || "Cannot reach the home server. Check your connection and try again.", "error"));
