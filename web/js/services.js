// App launcher, detail cards and the icon used everywhere.
import { h, daysFromToday } from "./dom.js";

export function appIcon(service, groupId, size = "") {
  const cls = `app-icon${size ? ` app-icon-${size}` : ""}`;
  if (service.logo) {
    return h("span", { class: `${cls}${service.plate === "dark" ? " plate-dark" : ""}`, "aria-hidden": "true" },
      h("img", { src: `icons/${service.logo}.svg`, alt: "", width: 40, height: 40, decoding: "async" }));
  }
  return h("span", { class: `${cls} app-mono mono-${groupId}`, "aria-hidden": "true" }, service.monogram);
}

export const dot = (id) => h("span", { class: "dot", "data-dot": id, "data-state": "unknown", role: "img", "aria-label": "Can't check" });

function freshTag(service) {
  if (!service.changed) return null;
  const age = -daysFromToday(service.changed.date);
  return age >= 0 && age <= 14 ? h("span", { class: "tag" }, service.changed.type) : null;
}

export function launcher(data) {
  const groups = data.groups.map((group) => h("div", { class: "app-group", role: "group", "aria-labelledby": `g-${group.id}` },
    h("h3", { id: `g-${group.id}` }, group.name),
    h("ul", { class: "app-grid" }, group.services.map((service) => h("li", null,
      h("a", { class: "app", href: service.page, dataset: { id: service.id } },
        appIcon(service, group.id),
        h("span", { class: "app-name" }, service.name),
        dot(service.id),
        freshTag(service)))))));
  groups.push(h("div", { class: "app-group", role: "group", "aria-labelledby": "g-help" },
    h("h3", { id: "g-help" }, "Help"),
    h("ul", { class: "app-grid" }, h("li", null,
      h("a", { class: "app", href: "help.html" },
        h("span", { class: "app-icon app-mono mono-help", "aria-hidden": "true" }, "?"),
        h("span", { class: "app-name" }, "Help and setup"))))));
  return h("section", { class: "launcher panel", "aria-labelledby": "apps-h" },
    h("div", { class: "panel-head" },
      h("h2", { id: "apps-h" }, "Apps"),
      h("p", { class: "summary", id: "summary", role: "status" }, "Checking status…")),
    h("div", { class: "app-groups" }, groups));
}

function card(service, group) {
  return h("article", { class: "svc-card", id: `svc-${service.id}` },
    h("header", { class: "svc-card-head" },
      appIcon(service, group.id, "lg"),
      h("div", { class: "svc-card-title" },
        h("h3", null, service.name, " ", freshTag(service)),
        h("p", null, service.description)),
      h("p", { class: "status", "data-status": service.id, "data-state": "unknown" },
        h("span", { class: "shape", "aria-hidden": "true" }), h("span", { class: "word" }, "Can't check"))),
    h("p", { class: "hint", "data-hint": service.id }, "Status is unavailable. Try it."),
    h("dl", null,
      h("dt", null, "Works from"), h("dd", null, h("span", { class: "access" }, service.access)),
      h("dt", null, "At home"), h("dd", null, service.at_home),
      h("dt", null, "Away"), h("dd", null, service.away),
      h("dt", null, "You need"), h("dd", null, service.needs)),
    h("div", { class: "actions" },
      h("a", { class: "btn btn-primary", href: service.page }, `Get started with ${service.name}`),
      h("details", null,
        h("summary", { class: "btn" }, "First-time setup"),
        h("ol", null, service.setup.map((step) => h("li", null, step))))));
}

export function details(data) {
  return h("section", { class: "details", "aria-labelledby": "details-h" },
    h("div", { class: "section-head" },
      h("h2", { id: "details-h" }, "How to connect"),
      h("p", null, "What each app needs, at home and away.")),
    h("div", { class: "svc-cards" }, data.groups.flatMap((group) => group.services.map((service) => card(service, group)))));
}
