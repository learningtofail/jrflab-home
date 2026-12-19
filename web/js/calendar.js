// Calendar: a month grid and a list for the chosen day. Only public information goes in it: holidays, moon phases,
// rocket launches and shows (from status/feed.json), and the home page's own news (changes.json). Text goes in as text.
import { h } from "./dom.js";

const SYNODIC = 29.530588853;
const NEW_MOON = Date.UTC(2000, 0, 6, 18, 14);
const KINDS = {
  holiday: { label: "Holidays", mark: "Holiday" },
  moon: { label: "Moon phases", mark: "Moon" },
  launch: { label: "Rocket launches", mark: "Launch" },
  show: { label: "Shows and events", mark: "Show" },
  news: { label: "Home page news", mark: "News" },
};
const pad = (n) => String(n).padStart(2, "0");
const keyOf = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const fromKey = (k) => { const [y, m, d] = k.split("-").map(Number); return new Date(y, m - 1, d); };
const addDays = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
const dayFmt = new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric", year: "numeric" });
const monthFmt = new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric" });
const timeFmt = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });

const items = new Map();   // "2026-12-19" -> [{ kind, title, detail, link }]
function add(date, entry) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date || "")) return;
  if (!items.has(date)) items.set(date, []);
  items.get(date).push(entry);
}

function moonItems(year) {
  const names = ["New Moon", "First quarter", "Full Moon", "Last quarter"];
  const start = Math.floor((Date.UTC(year, 0, 1) - NEW_MOON) / 86400000 / SYNODIC) - 1;
  const end = Math.ceil((Date.UTC(year + 2, 0, 1) - NEW_MOON) / 86400000 / SYNODIC);
  for (let k = start; k <= end; k++) {
    names.forEach((name, i) => {
      const when = new Date(NEW_MOON + (k + i / 4) * SYNODIC * 86400000);
      add(keyOf(when), { kind: "moon", title: name, detail: "Moon phase, about a day either way" });
    });
  }
}

async function getJson(path) {
  try {
    const reply = await fetch(path, { cache: "no-store" });
    return reply.ok ? await reply.json() : null;
  } catch { return null; }
}

async function load() {
  moonItems(new Date().getFullYear());
  const [feed, changes] = await Promise.all([getJson("status/feed.json"), getJson("changes.json")]);
  const sections = feed && feed.version === 1 && feed.sections ? feed.sections : {};
  const hol = sections.holidays && sections.holidays.data;
  for (const x of (hol && (hol.year || hol.items)) || []) {
    add(x.date, { kind: "holiday", title: x.name, detail: x.where && x.where.length ? `Only in ${x.where.join(" and ")}` : "Across Canada" });
  }
  const launches = sections.launches && sections.launches.data;
  for (const l of (launches && launches.items) || []) {
    if (!l.net) continue;
    const when = new Date(l.net);
    if (!Number.isNaN(when.getTime())) add(keyOf(when), { kind: "launch", title: l.name, detail: `${timeFmt.format(when)}${l.status ? ` · ${l.status}` : ""}` });
  }
  for (const name of Object.keys(sections).filter((k) => k === "events" || k.startsWith("events."))) {
    const data = sections[name].data;
    for (const e of (data && data.items) || []) {
      add(e.date, { kind: "show", title: e.name, detail: [e.venue, data.place].filter(Boolean).join(" · "), link: /^https?:\/\//.test(e.link || "") ? e.link : null });
    }
  }
  for (const c of (changes && changes.changes) || []) {
    add(c.date, { kind: "news", title: `${c.service}: ${c.type}`, detail: c.what });
  }
}

const state = { month: null, picked: null, kinds: new Set(Object.keys(KINDS)) };
const root = document.getElementById("cal-root");
const dayBox = document.getElementById("cal-day");
const titleEl = document.getElementById("cal-title");
const todayKey = keyOf(new Date());

const visible = (date) => (items.get(date) || []).filter((i) => state.kinds.has(i.kind));

function dayLabel(date) {
  const list = visible(date);
  const parts = [dayFmt.format(fromKey(date))];
  if (date === todayKey) parts.push("Today");
  if (list.length) parts.push(`${list.length} ${list.length === 1 ? "item" : "items"}: ${[...new Set(list.map((i) => KINDS[i.kind].mark))].join(", ")}`);
  return parts.join(". ");
}

function drawDay() {
  const date = state.picked;
  const list = visible(date);
  dayBox.replaceChildren(
    h("h2", { id: "cal-day-title" }, dayFmt.format(fromKey(date)), date === todayKey ? h("span", { class: "tag" }, "Today") : null),
    list.length
      ? h("ul", { class: "cal-items" }, list.map((i) => h("li", { class: `cal-item cal-${i.kind}` },
        h("span", { class: "cal-mark" }, KINDS[i.kind].mark),
        h("span", null, i.link ? h("a", { href: i.link, rel: "noopener noreferrer", target: "_blank" }, i.title) : h("b", null, i.title),
          i.detail ? h("small", null, i.detail) : null))))
      : h("p", null, "Nothing listed for this day."));
}

function focusDay(date) {
  const target = root.querySelector(`button[data-date="${date}"]`);
  if (target) target.focus();
}

function pick(date, { focus = false } = {}) {
  state.picked = date;
  const d = fromKey(date);
  if (!state.month || d.getFullYear() !== state.month.getFullYear() || d.getMonth() !== state.month.getMonth()) state.month = new Date(d.getFullYear(), d.getMonth(), 1);
  draw();
  if (focus) focusDay(date);
}

function onKey(event) {
  const current = fromKey(state.picked);
  const moves = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
  let next = null;
  if (event.key in moves) next = addDays(current, moves[event.key]);
  else if (event.key === "Home") next = addDays(current, -current.getDay());
  else if (event.key === "End") next = addDays(current, 6 - current.getDay());
  else if (event.key === "PageUp" || event.key === "PageDown") {
    const step = event.key === "PageUp" ? -1 : 1;
    const last = new Date(current.getFullYear(), current.getMonth() + step + 1, 0).getDate();
    next = new Date(current.getFullYear(), current.getMonth() + step, Math.min(current.getDate(), last));
  }
  if (!next) return;
  event.preventDefault();
  pick(keyOf(next), { focus: true });
}

function draw() {
  const first = state.month;
  titleEl.textContent = monthFmt.format(first);
  const start = addDays(first, -first.getDay());
  const weekdays = Array.from({ length: 7 }, (_, i) => addDays(start, i));
  const rows = [];
  for (let week = 0; week < 6; week++) {
    const cells = [];
    for (let i = 0; i < 7; i++) {
      const d = addDays(start, week * 7 + i);
      const date = keyOf(d);
      const inMonth = d.getMonth() === first.getMonth();
      const kinds = [...new Set(visible(date).map((x) => x.kind))];
      cells.push(h("td", { role: "gridcell", "aria-selected": String(date === state.picked), class: inMonth ? "" : "out" },
        h("button", { type: "button", tabindex: date === state.picked ? "0" : "-1", dataset: { date }, "aria-label": dayLabel(date),
          "aria-current": date === todayKey ? "date" : null, class: date === todayKey ? "today" : "", onclick: () => pick(date), onkeydown: onKey },
          h("span", { class: "num", "aria-hidden": "true" }, d.getDate()),
          h("span", { class: "dots", "aria-hidden": "true" }, kinds.map((k) => h("i", { class: `dot dot-${k}` }))))));
    }
    if (week >= 4 && addDays(start, week * 7).getMonth() !== first.getMonth()) break;   // no all-empty sixth row
    rows.push(h("tr", null, cells));
  }
  root.replaceChildren(h("table", { class: "cal-grid", role: "grid", "aria-labelledby": "cal-title" },
    h("thead", null, h("tr", null, weekdays.map((d) => h("th", { scope: "col", abbr: d.toLocaleDateString(undefined, { weekday: "long" }) },
      d.toLocaleDateString(undefined, { weekday: "short" }))))),
    h("tbody", null, rows)));
  drawDay();
}

function step(months) {
  const next = new Date(state.month.getFullYear(), state.month.getMonth() + months, 1);
  const last = new Date(next.getFullYear(), next.getMonth() + 1, 0).getDate();
  const day = Math.min(fromKey(state.picked).getDate(), last);
  pick(keyOf(new Date(next.getFullYear(), next.getMonth(), day)));
}

document.getElementById("cal-prev").addEventListener("click", () => step(-1));
document.getElementById("cal-next").addEventListener("click", () => step(1));
document.getElementById("cal-today").addEventListener("click", () => pick(todayKey));
for (const box of document.querySelectorAll('input[name="kind"]')) {
  box.addEventListener("change", () => {
    if (box.checked) state.kinds.add(box.value); else state.kinds.delete(box.value);
    draw();
  });
}

state.picked = todayKey;
state.month = new Date(fromKey(todayKey).getFullYear(), fromKey(todayKey).getMonth(), 1);
draw();                       // the grid shows at once; items fill in when the feeds arrive
load().then(draw).catch(draw);
