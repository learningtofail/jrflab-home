// Family home page: draws everything from the JSON that build.py embeds in index.html.
import { h, shortDate, daysFromToday } from "./dom.js";
import { launcher, details } from "./services.js";
import { searchBox } from "./search.js";
import { startStatus } from "./status.js";
import { startToday } from "./today.js";

// Ends the sign-in on this device, then reloads: with the family sign-in on, that lands on the sign-in form.
async function signOut() {
  try { await fetch("auth/logout", { method: "POST" }); } catch { /* offline: nothing to end */ }
  location.replace("./");
}

function greeting(now) {
  const hour = now.getHours();
  if (hour < 5) return "Good night";
  if (hour < 12) return "Good morning";
  if (hour < 18) return "Good afternoon";
  return "Good evening";
}

function hero(data) {
  const title = h("h1", { class: "hero-greet" });
  const date = h("p", { class: "hero-date" });
  const tick = () => {
    const now = new Date();
    title.textContent = greeting(now);
    date.textContent = now.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" })
      + " · " + now.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  };
  tick();
  setInterval(tick, 30 * 1000);
  return h("section", { class: "hero" }, h("div", { class: "hero-inner" }, date, title, searchBox(data)));
}

function changes(data) {
  const items = data.changes.map((e) => ({ e, age: -daysFromToday(e.date) })).filter(({ age }) => age <= 90);
  // Pinned first: upcoming work, and recent entries that ask the reader to do something.
  const pinned = ({ e, age }) => age < 0 || (age <= 14 && e.action !== "Nothing");
  items.sort((a, b) => Number(pinned(b)) - Number(pinned(a)));
  const body = items.length
    ? h("ul", { class: "changes" }, items.map((item) => h("li", { class: pinned(item) ? "pinned" : null },
      h("p", { class: "meta" }, `${shortDate(item.e.date)} · ${item.e.service} · ${item.e.type}`),
      h("p", null, item.e.what),
      h("p", null, h("strong", null, "What you need to do: "), item.e.action))))
    : h("p", { class: "meta" }, "No changes yet.");
  return h("section", { class: "panel changes-panel", id: "changes", "aria-labelledby": "changes-h" },
    h("div", { class: "panel-head" }, h("h2", { id: "changes-h" }, "What changed")), body);
}

function render(data) {
  const grid = h("div", { class: "dash-grid" });
  const app = document.getElementById("app");
  app.replaceChildren(
    hero(data),
    h("div", { class: "page" },
      launcher(data),
      h("p", { id: "banner", class: "banner", role: "status", hidden: true }),
      h("section", { class: "dash", "aria-label": "Today", hidden: true }, grid),
      details(data),
      changes(data)),
    h("footer", { class: "foot" }, h("p", null, h("a", { href: "fix.html" }, data.contact), " ",
      h("button", { type: "button", class: "linkbtn", onclick: signOut }, "Sign out"))));
  startStatus();
  const jump = () => { if (location.hash) document.getElementById(decodeURIComponent(location.hash.slice(1)))?.scrollIntoView(); };
  jump();
  startToday(grid).then(jump); // tiles above the target change its position
}

try {
  render(JSON.parse(document.getElementById("site-data").textContent));
} catch (error) {
  document.getElementById("app").append(h("p", { class: "panel" }, "This page could not load. Reload it, or use the Help page."));
  throw error;
}
