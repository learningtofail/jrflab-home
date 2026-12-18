// Original weather and moon illustrations, drawn as SVG on a 64 x 64 grid.
// Colours come from CSS classes (.wx-*) so light and dark themes can tune them.
import { s } from "./dom.js";

const CLOUD = "M20 48H46A10 10 0 0 0 47 28A14 14 0 0 0 20.5 25A11.5 11.5 0 0 0 20 48Z";

export function kindOf(condition) {
  const c = String(condition || "").toLowerCase();
  const heavy = c.includes("heavy");
  if (c.includes("thunder")) return { kind: c.includes("hail") ? "thunder-hail" : "thunder", heavy };
  if (c.includes("fog")) return { kind: "fog", heavy };
  if (c.includes("freezing")) return { kind: "sleet", heavy };
  if (c.includes("snow showers")) return { kind: "snow-showers", heavy };
  if (c.includes("snow")) return { kind: "snow", heavy };
  if (c.includes("showers")) return { kind: "showers", heavy };
  if (c.includes("drizzle")) return { kind: "drizzle", heavy };
  if (c.includes("rain")) return { kind: "rain", heavy };
  if (c.includes("overcast")) return { kind: "overcast", heavy };
  if (c.includes("partly")) return { kind: "partly", heavy };
  if (c.includes("mostly clear")) return { kind: "mostly-clear", heavy };
  if (c.includes("clear")) return { kind: "clear", heavy };
  return { kind: "overcast", heavy };
}

function sun(cx, cy, r) {
  const rays = [];
  for (let i = 0; i < 8; i += 1) {
    const a = (Math.PI / 4) * i;
    rays.push(s("line", {
      x1: (cx + Math.cos(a) * (r + 4)).toFixed(2), y1: (cy + Math.sin(a) * (r + 4)).toFixed(2),
      x2: (cx + Math.cos(a) * (r + 9)).toFixed(2), y2: (cy + Math.sin(a) * (r + 9)).toFixed(2),
    }));
  }
  return s("g", { class: "wx-sun" },
    s("g", { class: "wx-rays" }, rays),
    s("circle", { class: "wx-sun-core", cx, cy, r }));
}

function crescent(cx, cy, r) {
  return s("path", {
    class: "wx-moon",
    d: `M${cx} ${cy - r}A${r} ${r} 0 1 0 ${cx} ${cy + r}A${r * 0.72} ${r} 0 1 1 ${cx} ${cy - r}Z`,
    transform: `rotate(-20 ${cx} ${cy})`,
  });
}

function stars() {
  return s("g", { class: "wx-stars" },
    s("circle", { cx: 50, cy: 12, r: 1.4 }), s("circle", { cx: 56, cy: 24, r: 1 }), s("circle", { cx: 44, cy: 6, r: 0.9 }));
}

const cloud = (x, y, k, cls = "wx-cloud") =>
  s("path", { class: cls, d: CLOUD, transform: `translate(${x} ${y}) scale(${k})` });

function drops(xs, y, cls = "wx-drop", len = 8) {
  return s("g", { class: "wx-fall" }, xs.map((x, i) =>
    s("line", { class: `${cls} d${(i % 5) + 1}`, x1: x, y1: y + (i % 2) * 4, x2: x - 3, y2: y + len + (i % 2) * 4 })));
}

function flakes(xs, y) {
  return s("g", { class: "wx-fall" }, xs.map((x, i) =>
    s("circle", { class: `wx-flake d${(i % 5) + 1}`, cx: x, cy: y + (i % 2) * 6, r: 2.3 })));
}

function bolt() {
  return s("path", { class: "wx-bolt", d: "M34 38L26 51H32L29 61L40 46H34L37 38Z" });
}

/**
 * A weather illustration.
 * @param {string} condition  e.g. "Partly cloudy", "Heavy snow"
 * @param {{night?: boolean, label?: string, size?: string}} opts
 */
export function weatherArt(condition, opts = {}) {
  const { kind, heavy } = kindOf(condition);
  const night = Boolean(opts.night);
  const parts = [];
  const sky = (cx, cy, r) => (night ? crescent(cx, cy, r) : sun(cx, cy, r));
  const stormCloud = heavy || kind.startsWith("thunder") ? "wx-cloud wx-cloud-dark" : "wx-cloud";
  switch (kind) {
    case "clear":
      if (night) parts.push(stars());
      parts.push(sky(32, 32, 13));
      break;
    case "mostly-clear":
      if (night) parts.push(stars());
      parts.push(sky(26, 26, 12), cloud(22, 22, 0.6));
      break;
    case "partly":
      parts.push(sky(22, 22, 11), cloud(4, 8, 0.9));
      break;
    case "overcast":
      parts.push(cloud(-2, -6, 0.75, "wx-cloud wx-cloud-back"), cloud(6, 6, 0.9));
      break;
    case "fog":
      parts.push(cloud(4, -8, 0.85), s("g", { class: "wx-fog" },
        s("line", { x1: 12, y1: 44, x2: 52, y2: 44 }), s("line", { x1: 8, y1: 51, x2: 44, y2: 51 }),
        s("line", { x1: 20, y1: 58, x2: 56, y2: 58 })));
      break;
    case "drizzle":
      parts.push(cloud(2, -6, 0.9), drops([22, 32, 42], 42, "wx-drop wx-drop-short", 4));
      break;
    case "rain":
      parts.push(cloud(2, -6, 0.9, stormCloud), drops(heavy ? [18, 26, 34, 42, 50] : [22, 32, 42], 41));
      break;
    case "showers":
      parts.push(sky(46, 16, 9), cloud(0, -2, 0.85, stormCloud), drops(heavy ? [18, 27, 36, 45] : [22, 32, 42], 44));
      break;
    case "sleet":
      parts.push(cloud(2, -6, 0.9), drops([20, 38], 41), flakes([29, 47], 44));
      break;
    case "snow":
      parts.push(cloud(2, -6, 0.9), flakes(heavy ? [17, 25, 33, 41, 49] : [22, 32, 42], 44));
      break;
    case "snow-showers":
      parts.push(sky(46, 16, 9), cloud(0, -2, 0.85), flakes(heavy ? [18, 27, 36, 45] : [22, 32, 42], 47));
      break;
    case "thunder":
    case "thunder-hail":
      parts.push(cloud(2, -8, 0.9, "wx-cloud wx-cloud-dark"), bolt(), drops([18, 48], 42));
      if (kind === "thunder-hail") parts.push(flakes([14, 52], 52));
      break;
    default:
      parts.push(cloud(6, 6, 0.9));
  }
  const attrs = { class: `wx-art wx-${kind}${night ? " wx-night" : ""}`, viewBox: "0 0 64 64", focusable: "false" };
  if (opts.label) Object.assign(attrs, { role: "img", "aria-label": opts.label });
  else attrs["aria-hidden"] = "true";
  return s("svg", attrs, parts);
}

/**
 * The moon as it looks tonight: lit fraction and side from the phase.
 * @param {number} illumination  0..100
 * @param {string} phase         e.g. "Waxing gibbous"
 */
export function moonArt(illumination, phase) {
  const k = Math.min(1, Math.max(0, Number(illumination) / 100));
  const waning = /waning|last/i.test(String(phase));
  const cx = 32;
  const cy = 32;
  const r = 22;
  const rx = Math.abs(1 - 2 * k) * r;
  const lit = k < 0.02 ? null : k > 0.98
    ? s("circle", { class: "wx-moon-lit", cx, cy, r })
    : s("path", {
      class: "wx-moon-lit",
      d: `M${cx} ${cy - r}A${r} ${r} 0 0 1 ${cx} ${cy + r}A${rx.toFixed(2)} ${r} 0 0 ${k < 0.5 ? 0 : 1} ${cx} ${cy - r}Z`,
      transform: waning ? `matrix(-1 0 0 1 ${cx * 2} 0)` : null,
    });
  return s("svg", { class: "wx-art moon-art", viewBox: "0 0 64 64", "aria-hidden": "true", focusable: "false" },
    s("circle", { class: "wx-moon-dark", cx, cy, r }),
    lit,
    s("circle", { class: "wx-moon-rim", cx, cy, r }));
}
