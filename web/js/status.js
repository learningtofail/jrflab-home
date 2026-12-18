// Live status from /status/public.json (written on the home server). Missing or stale -> "Can't check".
import { ago } from "./dom.js";

export const STATES = {
  working: ["Up", "If it fails for you, check Wi-Fi or Tailscale."],
  problems: ["Having problems", "Try it anyway."],
  down: ["Down", "It is not working. Faysal has been emailed."],
  maintenance: ["Maintenance", "Planned work."],
  unknown: ["Can't check", "Status is unavailable. Try it."],
};
const MAX_AGE_MS = 15 * 60 * 1000;

const current = new Map();
let checkedAt = null;

export const stateOf = (id) => current.get(id) || "unknown";
export const wordOf = (id) => STATES[stateOf(id)][0];

function paint() {
  for (const dot of document.querySelectorAll("[data-dot]")) {
    const key = stateOf(dot.dataset.dot);
    dot.dataset.state = key;
    dot.setAttribute("aria-label", STATES[key][0]);
    dot.title = STATES[key][0];
  }
  for (const pill of document.querySelectorAll("[data-status]")) {
    const key = stateOf(pill.dataset.status);
    pill.dataset.state = key;
    pill.querySelector(".word").textContent = STATES[key][0];
  }
  for (const hint of document.querySelectorAll("[data-hint]")) {
    hint.textContent = STATES[stateOf(hint.dataset.hint)][1];
  }
  const summary = document.getElementById("summary");
  if (summary) {
    const ids = [...new Set([...document.querySelectorAll(".app [data-dot]")].map((d) => d.dataset.dot))];
    const counts = {};
    for (const id of ids) counts[stateOf(id)] = (counts[stateOf(id)] || 0) + 1;
    summary.dataset.state = counts.down ? "down" : counts.problems ? "problems" : counts.maintenance ? "maintenance"
      : counts.working === ids.length ? "working" : "unknown";
    if (!checkedAt) summary.textContent = "Can't check status right now";
    else {
      const bits = [];
      if (counts.working) bits.push(counts.working === ids.length ? `All ${ids.length} up` : `${counts.working} up`);
      for (const key of ["problems", "down", "maintenance", "unknown"]) {
        if (counts[key]) bits.push(`${counts[key]} ${STATES[key][0].toLowerCase()}`);
      }
      summary.textContent = `${bits.join(" · ")} · checked ${ago(checkedAt)}`;
    }
  }
}

function apply(data) {
  const banner = document.getElementById("banner");
  const age = data ? Date.now() - Date.parse(data.generated) : NaN;
  const fresh = data !== null && data.version === 1 && age <= MAX_AGE_MS && age >= -MAX_AGE_MS;
  current.clear();
  checkedAt = fresh ? data.generated : null;
  if (fresh && Array.isArray(data.services)) {
    for (const entry of data.services) {
      if (Object.hasOwn(STATES, entry.state)) current.set(entry.id, data.maintenance ? "maintenance" : entry.state);
    }
  }
  if (banner) {
    banner.hidden = !(fresh && data.maintenance);
    banner.textContent = banner.hidden ? "" : "Planned maintenance is in progress.";
  }
  paint();
}

async function refresh() {
  try {
    const reply = await fetch("status/public.json", { cache: "no-store" });
    apply(reply.ok ? await reply.json() : null);
  } catch {
    apply(null);
  }
}

export function startStatus() {
  refresh();
  setInterval(refresh, 60 * 1000);
}

/** Re-apply the last known states to elements drawn later (e.g. search suggestions). */
export const repaint = paint;
