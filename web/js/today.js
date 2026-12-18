// Today tiles and News, from /status/feed.json (written by feeds/fetch_feeds.py).
import { h, ago, safeHref, shortDate, daysFromToday, store } from "./dom.js";
import { weatherArt, moonArt, kindOf } from "./weather-art.js";

const FEED_REFRESH_MS = 10 * 60 * 1000;
const SLACK_MS = 5 * 60 * 1000;
const NEWS_KEY = "jrf-news-tab";

function link(href, text) {
  const url = safeHref(href);
  return url ? h("a", { href: url, rel: "noopener noreferrer" }, text) : h("span", null, text);
}

function image(path, alt) {
  // The fetcher writes "/status/media/<file>"; drop the leading slash so the page also works under a sub-path (GitHub Pages).
  const ok = typeof path === "string" && path.startsWith("/status/media/") && !path.includes("..");
  return ok ? h("img", { src: path.slice(1), alt, loading: "lazy", decoding: "async" }) : null;
}

function when(iso) {
  const n = daysFromToday(iso);
  if (n === 0) return "today";
  if (n === 1) return "tomorrow";
  return n > 1 ? `in ${n} days` : `${-n} days ago`;
}

const tile = (cls, title, ...body) =>
  h("article", { class: `tile ${cls}` }, h("h3", { class: "tile-title" }, title), ...body);

function isNight(d) {
  const now = new Date();
  const minutes = now.getHours() * 60 + now.getMinutes();
  const toMin = (t) => { const [hh, mm] = String(t || "").split(":").map(Number); return hh * 60 + mm; };
  const rise = toMin(d.sunrise);
  const set = toMin(d.sunset);
  return Number.isFinite(rise) && Number.isFinite(set) ? minutes < rise || minutes >= set : false;
}

const SKY = { clear: "sun", "mostly-clear": "sun", partly: "cloud", overcast: "cloud", fog: "cloud", drizzle: "rain",
  rain: "rain", showers: "rain", sleet: "snow", snow: "snow", "snow-showers": "snow", thunder: "storm", "thunder-hail": "storm" };

const TILES = {
  weather(d) {
    const night = isNight(d);
    const sky = night ? "night" : SKY[kindOf(d.current.condition).kind] || "cloud";
    const days = d.days.slice(0, 5).map((day, i) => {
      const name = i === 0 ? "Today" : new Date(`${day.date}T00:00:00`).toLocaleDateString(undefined, { weekday: "short" });
      const rain = day.rain_chance ? `, ${day.rain_chance}% chance of precipitation` : "";
      return h("li", { class: i === 0 ? "is-today" : null },
        h("span", { class: "fc-day" }, name),
        weatherArt(day.condition, { label: `${day.condition}${rain}` }),
        h("span", { class: "fc-temp" }, h("b", null, `${day.high}°`), ` ${day.low}°`),
        day.rain_chance ? h("span", { class: "fc-rain" }, `${day.rain_chance}%`) : null);
    });
    return h("article", { class: `tile weather sky-${sky}` },
      h("div", { class: "wx-now" },
        h("div", null,
          h("h3", { class: "tile-title" }, d.place),
          h("p", { class: "wx-temp" }, `${d.current.temp}°`),
          h("p", { class: "wx-cond" }, d.current.condition),
          h("p", { class: "wx-extra" }, `Feels like ${d.current.feels}° · Wind ${d.current.wind_kmh} km/h`)),
        weatherArt(d.current.condition, { night })),
      h("p", { class: "wx-sun-times" }, `Sunrise ${d.sunrise} · Sunset ${d.sunset}${d.air ? ` · Air quality ${d.air.aqi}, ${d.air.label}` : ""}`),
      h("ol", { class: "forecast", "aria-label": "Next days" }, days));
  },
  moon(d) {
    return tile("moon", "Moon",
      h("div", { class: "moon-row" }, moonArt(d.illumination, d.phase),
        h("div", null, h("p", { class: "big" }, d.phase), h("p", { class: "meta" }, `About ${d.illumination}% lit`))),
      h("p", { class: "meta" }, `Full moon around ${shortDate(d.next_full)} · New moon around ${shortDate(d.next_new)}`));
  },
  holidays(d) {
    if (!d.items.length) return null;
    return tile("holidays", "Coming up", h("ul", { class: "list" }, d.items.slice(0, 4).map((x) => {
      const where = x.where && x.where.length ? ` in ${x.where.join(" and ")}` : "";
      const date = new Date(`${x.date}T00:00:00`);
      return h("li", { class: "dated" },
        h("span", { class: "datebox", "aria-hidden": "true" },
          h("small", null, date.toLocaleDateString(undefined, { month: "short" })), h("b", null, date.getDate())),
        h("span", null, h("b", null, x.name), h("small", null, `${shortDate(x.date)}${where} · ${when(x.date)}`)));
    })));
  },
  events(d) {
    if (!d.items.length) return null;
    return tile("events", `Shows and events, ${d.place}`, h("ul", { class: "list" }, d.items.map((e) =>
      h("li", null, link(e.link, e.name), h("small", null, `${shortDate(e.date)}${e.venue ? ` · ${e.venue}` : ""}`)))));
  },
  apod(d) {
    return tile("apod", "Astronomy picture of the day", d.image ? image(d.image, d.title) : null,
      h("p", null, link(d.link, d.title)),
      d.text ? h("p", { class: "meta clamp" }, d.text) : null,
      d.credit ? h("p", { class: "meta" }, `Credit: ${d.credit}`) : null);
  },
  launches(d) {
    if (!d.items.length) return null;
    return tile("launches", "Rocket launches", h("ul", { class: "list" }, d.items.map((l) => h("li", null, h("b", null, l.name),
      h("small", null, `${l.net ? new Date(l.net).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "Date not set"}${l.status ? ` · ${l.status}` : ""}`)))));
  },
  iss(d) {
    const ns = d.latitude >= 0 ? "N" : "S";
    const ew = d.longitude >= 0 ? "E" : "W";
    return tile("iss", "International Space Station",
      h("p", null, `Last seen over ${Math.abs(d.latitude)}°${ns}, ${Math.abs(d.longitude)}°${ew}.`));
  },
  meal(d) {
    return tile("meal", "Dinner idea", d.image ? image(d.image, d.name) : null,
      h("p", null, link(d.link, d.name)), h("p", { class: "meta" }, [d.category, d.area].filter(Boolean).join(" · ")));
  },
  pets(d) {
    const pics = [d.dog ? image(d.dog, "A random dog") : null, d.fox ? image(d.fox, "A random fox") : null].filter(Boolean);
    return tile("pets", "Something nice", pics.length ? h("div", { class: "pair" }, pics) : null, d.fact ? h("p", null, d.fact) : null);
  },
};

function news(d) {
  if (!d.sections.length) return null;
  const tabs = h("div", { class: "tabs", role: "tablist", "aria-label": "News sections" });
  const panels = h("div", { class: "tab-panels" });
  let wanted = store(NEWS_KEY);
  if (!d.sections.some((sec) => sec.title === wanted)) wanted = d.sections[0].title;
  const pick = (title, focus) => {
    for (const t of tabs.children) {
      const on = t.dataset.title === title;
      t.setAttribute("aria-selected", String(on));
      t.tabIndex = on ? 0 : -1;
      if (on && focus) t.focus();
    }
    for (const p of panels.children) p.hidden = p.dataset.title !== title;
    store(NEWS_KEY, title);
  };
  d.sections.forEach((section, i) => {
    tabs.append(h("button", { class: "tab", type: "button", role: "tab", id: `news-tab-${i}`, "aria-controls": `news-panel-${i}`,
      dataset: { title: section.title }, onclick: () => pick(section.title) }, section.title));
    panels.append(h("ul", { class: "newslist", role: "tabpanel", id: `news-panel-${i}`, "aria-labelledby": `news-tab-${i}`, dataset: { title: section.title } },
      section.items.map((item) => h("li", null,
        h("a", { href: safeHref(item.link), rel: "noopener noreferrer", lang: item.lang }, item.title),
        h("small", null, `${item.source}${item.published ? ` · ${ago(item.published)}` : ""}`)))));
  });
  tabs.addEventListener("keydown", (e) => {
    const list = [...tabs.children];
    const at = list.indexOf(document.activeElement);
    if (at < 0 || !["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    const next = list[(at + (e.key === "ArrowRight" ? 1 : -1) + list.length) % list.length];
    pick(next.dataset.title, true);
  });
  pick(wanted);
  return h("article", { class: "tile news wide", id: "news" }, h("h3", { class: "tile-title" }, "News"), tabs, panels);
}

const ORDER = ["weather", "news", "holidays", "moon", "launches", "events", "apod", "meal", "pets", "iss"];

function apply(feed, grid) {
  const sections = feed && feed.version === 1 && feed.sections ? feed.sections : {};
  const usable = (name) => {
    const sec = sections[name];
    const age = sec ? Date.now() - Date.parse(sec.fetched) : NaN;
    return sec && age >= -SLACK_MS && age <= sec.max_age_minutes * 60000 ? sec.data : null;
  };
  const nodes = [];
  for (const type of ORDER) {
    for (const name of Object.keys(sections).filter((k) => k === type || k.startsWith(`${type}.`))) {
      const data = usable(name);
      let node = null;
      try { node = data ? (type === "news" ? news(data) : TILES[type](data)) : null; } catch { node = null; }
      if (node) nodes.push(node);
    }
  }
  grid.replaceChildren(...nodes);
  grid.closest("section").hidden = nodes.length === 0;
}

export function startToday(grid) {
  const refresh = async () => {
    try {
      const reply = await fetch("status/feed.json", { cache: "no-store" });
      apply(reply.ok ? await reply.json() : null, grid);
    } catch {
      apply(null, grid);
    }
  };
  setInterval(refresh, FEED_REFRESH_MS);
  return refresh();
}
