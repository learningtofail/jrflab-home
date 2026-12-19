// App page: live status, and the install list shaped for the device in hand.
import { startStatus } from "./status.js";
import { platform, PLATFORM_NAMES } from "./who.js";

startStatus();

// Apps that run on this device go first and say so. A device we cannot match keeps the usual order.
const here = platform();
const list = document.querySelector(".picks");
if (here && list) {
  const items = [...list.children];
  const fits = items.filter((li) => (li.dataset.platforms || "").split(" ").includes(here));
  if (fits.length) {
    const label = PLATFORM_NAMES[here];
    for (const li of fits) {
      const tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = `Works on your ${label}`;
      li.querySelector("h4").append(" ", tag);
    }
    // "Recommended" only makes sense for an app this device can run.
    for (const li of items.filter((x) => !fits.includes(x))) li.querySelector(".tag")?.remove();
    list.prepend(...fits);
    const heading = document.getElementById("install-heading");
    if (heading) heading.textContent = `Install an app for your ${label}`;
  }
}
