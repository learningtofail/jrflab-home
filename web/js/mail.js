// Builds mailto links in the browser so the address is not plain text in the page source.
import { h } from "./dom.js";

export function mailLink({ user, domain }, subject, label = "Email the admin", body = "") {
  const query = [`subject=${encodeURIComponent(subject)}`, body ? `body=${encodeURIComponent(body)}` : ""].filter(Boolean).join("&");
  return h("a", { href: `mailto:${user}@${domain}?${query}` }, label);
}

/** Turn every <span data-mail> into a link. data-stamp adds the current time to the message. */
export function wireMail(root = document) {
  for (const node of root.querySelectorAll("[data-mail]")) {
    const { user, domain, subject, body, stamp } = node.dataset;
    const text = (body || "") + (stamp !== undefined ? `Time: ${new Date().toLocaleString()}\n` : "");
    node.replaceChildren(mailLink({ user, domain }, subject || "Home page help", node.textContent, text));
  }
}
