// Downloads page: what the media apps are fetching and how big their libraries are, from status/arr.json (pushed from the
// house, family sign-in only). Text goes in as text. Nothing here can change anything; it only shows.
import { h } from "./dom.js";

const NAMES = {
  sonarr: { title: "TV shows", noun: "shows", missing: "episodes wanted" },
  radarr: { title: "Movies", noun: "movies", missing: "movies wanted" },
  lidarr: { title: "Music", noun: "artists", missing: "albums wanted" },
};
const STATE_TEXT = {
  downloading: "Downloading", queued: "Waiting", paused: "Paused", stalled: "Stalled",
  importing: "Almost ready", failed: "Failed", other: "Working",
};
const STALE_MINUTES = 10;

const note = document.getElementById("media-note");
const root = document.getElementById("media-root");
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

function ageText(minutes) {
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${plural(minutes, "minute", "minutes")} ago`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${plural(hours, "hour", "hours")} ago` : `${plural(Math.floor(hours / 24), "day", "days")} ago`;
}

function queueItem(row) {
  const label = `${row.title}, ${STATE_TEXT[row.state] || STATE_TEXT.other}, ${row.progress} percent`;
  return h("li", { class: "media-row" },
    h("span", { class: "media-title", text: row.title }),
    h("span", { class: "media-state small", text: `${STATE_TEXT[row.state] || STATE_TEXT.other}${row.eta ? `, about ${row.eta} left` : ""}` }),
    h("progress", { max: 100, value: row.progress, "aria-label": label }));
}

function section(app) {
  const name = NAMES[app.id];
  const head = h("h2", { id: `media-${app.id}`, text: name.title });
  if (!app.ok) {
    return h("section", { "aria-labelledby": head.id }, head,
      h("p", { text: "Can\u2019t check this one right now. If it stays like this, use Report a problem." }));
  }
  const c = app.counts;
  const facts = [
    ["Downloading now", String(c.downloading)],
    ["In the queue", String(c.queued)],
    [`Kept up to date`, `${c.monitored} of ${c.total} ${name.noun}`],
    [name.missing[0].toUpperCase() + name.missing.slice(1), String(c.missing)],
  ];
  const list = h("dl", { class: "media-facts" },
    facts.map(([k, v]) => h("div", {}, h("dt", { text: k }), h("dd", { text: v }))));
  const queue = app.queue.length
    ? h("ul", { class: "media-queue" }, app.queue.map(queueItem))
    : h("p", { class: "small", text: "Nothing is downloading right now." });
  const extra = c.queued > app.queue.length
    ? h("p", { class: "small", text: `Showing the first ${app.queue.length} of ${c.queued}.` }) : null;
  const warn = c.warnings
    ? h("p", { class: "small", text: `${plural(c.warnings, "warning", "warnings")} on this app. The admin can see them.` }) : null;
  return h("section", { "aria-labelledby": head.id }, head, list, queue, extra, warn);
}

async function load() {
  let doc;
  try {
    const res = await fetch("status/arr.json", { cache: "no-store", credentials: "same-origin" });
    if (res.status === 401) { location.href = "login.html"; return; }
    if (!res.ok) throw new Error(String(res.status));
    doc = await res.json();
  } catch {
    note.textContent = "No download information yet. It appears once the house starts sending it.";
    return;
  }
  const minutes = Math.max(0, Math.round((Date.now() - Date.parse(doc.generated)) / 60000));
  note.textContent = minutes > STALE_MINUTES
    ? `Last updated ${ageText(minutes)}, so this may be out of date.`
    : `Updated ${ageText(minutes)}. This page refreshes by itself.`;
  root.replaceChildren(...(doc.apps || []).map(section));
}

load();
setInterval(() => { if (!document.hidden) load(); }, 60000);
