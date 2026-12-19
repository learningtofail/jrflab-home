// Runs the sign-in safety check off the page, so the page stays responsive while it works.
import { solve } from "./pow-core.js";
self.onmessage = (event) => {
  const { token, bits } = event.data;
  self.postMessage({ counter: solve(token, bits) });
};
