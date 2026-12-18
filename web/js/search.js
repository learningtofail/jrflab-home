// One box: our services first, then the web. The CSP blocks form submission, so Enter navigates.
import { h, s } from "./dom.js";
import { appIcon, dot } from "./services.js";
import { repaint } from "./status.js";

function marked(text, query) {
  const at = text.toLowerCase().indexOf(query.toLowerCase());
  if (at < 0 || !query) return h("span", null, text);
  return h("span", null, text.slice(0, at), h("mark", null, text.slice(at, at + query.length)), text.slice(at + query.length));
}

export function searchBox(data) {
  const services = data.groups.flatMap((group) => group.services.map((service) => ({ service, group })));
  const input = h("input", {
    id: "q", type: "search", placeholder: "Search our apps and the web", "aria-label": "Search our apps and the web",
    role: "combobox", "aria-expanded": "false", "aria-controls": "suggest", "aria-autocomplete": "list", autocomplete: "off",
  });
  const box = h("div", { class: "suggest", id: "suggest", role: "listbox", "aria-label": "Suggestions", hidden: true });
  const form = h("form", { class: "search", role: "search" },
    glyph(),
    input,
    h("button", { type: "submit" }, "Search"));
  const wrap = h("div", { class: "search-wrap" }, form, box);

  let options = [];
  let active = 0;

  function highlight(i) {
    active = i;
    options.forEach((o, n) => o.setAttribute("aria-selected", String(n === i)));
    if (options[i]) input.setAttribute("aria-activedescendant", options[i].id);
  }

  function close() {
    box.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    options = [];
  }

  function open(raw) {
    const q = raw.trim();
    box.replaceChildren();
    options = [];
    if (!q) { close(); return; }
    const lower = q.toLowerCase();
    const hits = services.filter(({ service }) =>
      service.name.toLowerCase().includes(lower) || service.description.toLowerCase().includes(lower)).slice(0, 5);
    if (hits.length) {
      box.append(h("p", { class: "suggest-head" }, "Our apps"));
      box.append(h("ul", null, hits.map(({ service, group }) => {
        const a = h("a", { href: service.page, id: `sg-${service.id}`, role: "option" },
          appIcon(service, group.id, "sm"),
          h("span", { class: "suggest-text" }, marked(service.name, q), h("small", null, marked(service.description, q))),
          dot(service.id));
        options.push(a);
        return h("li", null, a);
      })));
    }
    const web = h("a", { href: data.web_search + encodeURIComponent(q), id: "sg-web", role: "option", rel: "noopener noreferrer" },
      h("span", { class: "app-icon app-icon-sm app-web", "aria-hidden": "true" }, glyph()),
      h("span", { class: "suggest-text" }, "Search the web for ", h("b", null, q)));
    options.push(web);
    box.append(h("ul", { class: "suggest-web" }, h("li", null, web)));
    box.hidden = false;
    input.setAttribute("aria-expanded", "true");
    repaint();
    highlight(0);
  }

  input.addEventListener("input", () => open(input.value));
  input.addEventListener("keydown", (e) => {
    if (box.hidden || !options.length) return;
    if (e.key === "ArrowDown") { e.preventDefault(); highlight((active + 1) % options.length); }
    else if (e.key === "ArrowUp") { e.preventDefault(); highlight((active - 1 + options.length) % options.length); }
    else if (e.key === "Escape") close();
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (!input.value.trim()) return;
    if (box.hidden) open(input.value);
    if (options[active]) location.href = options[active].href;
  });
  document.addEventListener("click", (e) => { if (!wrap.contains(e.target)) close(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && document.activeElement !== input && !/input|textarea/i.test(document.activeElement.tagName)) {
      e.preventDefault();
      input.focus();
    }
  });
  return wrap;
}

function glyph() {
  return s("svg", { class: "search-glyph", viewBox: "0 0 24 24", "aria-hidden": "true", focusable: "false" },
    s("circle", { cx: 10.5, cy: 10.5, r: 6.5 }), s("path", { d: "M15.5 15.5L20 20" }));
}
