// The Alerts page: turn push alerts on or off for this device, and choose what they cover.
// Server calls go to /push/* on this site. Nothing is stored in the page; the choices live on the home server.
import { who } from "./who.js";
const $ = (selector) => document.querySelector(selector);
const form = $("#alerts-form");
const note = $("#alerts-note");
const saveButton = $("#alerts-save");
const testButton = $("#alerts-test");
const offButton = $("#alerts-off");
const codeRow = $("#alerts-code-row");
const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

let registration = null;
let subscribed = false;

const say = (text, kind = "info") => {
  note.textContent = text;
  note.dataset.kind = kind;
};

const bytesFromBase64Url = (text) => {
  const padded = (text + "=".repeat((4 - (text.length % 4)) % 4)).replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(padded), (c) => c.charCodeAt(0));
};

async function api(path, body) {
  let response;
  try {
    response = await fetch(path, body === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
  } catch {
    throw new Error("Cannot reach the home server. Check your connection and try again.");
  }
  let doc = {};
  try { doc = await response.json(); } catch { /* not JSON: handled below */ }
  if (!response.ok) {
    const error = new Error(doc.error || (response.status === 404 ? "Alerts are not set up on this server yet." : "Something went wrong. Try again."));
    error.status = response.status;
    throw error;
  }
  return doc;
}

const identity = (sub) => {
  const json = sub.toJSON();
  return { endpoint: json.endpoint, auth: json.keys.auth };
};

function readPrefs() {
  const states = [...form.querySelectorAll('input[name="state"]:checked')].map((box) => box.value);
  const notices = [...form.querySelectorAll('input[name="notice"]:checked')].map((box) => box.value);
  const some = form.querySelector('input[name="scope"]:checked').value === "some";
  const services = some ? [...form.querySelectorAll('input[name="service"]:checked')].map((box) => box.value) : "all";
  const quiet = form.elements.quiet.checked
    ? { start: form.elements.start.value, end: form.elements.end.value, tz: zone } : null;
  const tickets = form.elements.tickets.checked;
  return { states, notices, tickets, services, quiet, label: form.elements.label.value.trim() };
}

function fillPrefs(prefs) {
  for (const box of form.querySelectorAll('input[name="state"]')) box.checked = prefs.states.includes(box.value);
  for (const box of form.querySelectorAll('input[name="notice"]')) box.checked = (prefs.notices || []).includes(box.value);
  form.elements.tickets.checked = Boolean(prefs.tickets);
  const some = prefs.services !== "all";
  form.querySelector(`input[name="scope"][value="${some ? "some" : "all"}"]`).checked = true;
  for (const box of form.querySelectorAll('input[name="service"]')) box.checked = some && prefs.services.includes(box.value);
  form.elements.quiet.checked = Boolean(prefs.quiet);
  if (prefs.quiet) { form.elements.start.value = prefs.quiet.start; form.elements.end.value = prefs.quiet.end; }
  form.elements.label.value = prefs.label || "";
  syncVisibility();
}

function syncVisibility() {
  $("#alerts-services").hidden = form.querySelector('input[name="scope"]:checked').value !== "some";
  $("#alerts-quiet-times").hidden = !form.elements.quiet.checked;
}

function setSubscribed(on) {
  subscribed = on;
  codeRow.hidden = on;
  testButton.hidden = offButton.hidden = !on;
  saveButton.textContent = on ? "Save changes" : "Turn on alerts";
}

function problemWith(prefs) {
  if (!prefs.states.length && !prefs.notices.length && !prefs.tickets) return "Choose at least one thing to be told about.";
  if (prefs.states.length && prefs.services !== "all" && !prefs.services.length) return "Choose at least one service, or choose all of them.";
  if (prefs.quiet && prefs.quiet.start === prefs.quiet.end) return "Quiet hours must start and end at different times.";
  return "";
}

async function busy(work) {
  for (const button of [saveButton, testButton, offButton]) button.disabled = true;
  try { await work(); } catch (error) { say(error.message, "error"); }
  for (const button of [saveButton, testButton, offButton]) button.disabled = false;
}

async function turnOn(prefs) {
  const code = form.elements.code.value.trim();
  if (!code) throw new Error("Type the alert code from the admin.");
  if ((await Notification.requestPermission()) !== "granted") {
    throw new Error("Alerts need your permission. Tap Turn on alerts again and choose Allow.");
  }
  const { key } = await api("push/key");
  const sub = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytesFromBase64Url(key) });
  try {
    await api("push/subscribe", { code, subscription: sub.toJSON(), prefs });
  } catch (error) {
    await sub.unsubscribe();
    throw error;
  }
  form.elements.code.value = "";
  setSubscribed(true);
  say("Alerts are on for this device. Send a test to check.", "ok");
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const prefs = readPrefs();
  const problem = problemWith(prefs);
  if (problem) return say(problem, "error");
  busy(async () => {
    if (subscribed) {
      const sub = await registration.pushManager.getSubscription();
      await api("push/update", { ...identity(sub), prefs });
      say("Saved.", "ok");
    } else {
      await turnOn(prefs);
    }
  });
});

testButton.addEventListener("click", () => busy(async () => {
  await api("push/test", identity(await registration.pushManager.getSubscription()));
  say("Test sent. It should arrive in a few seconds.", "ok");
}));

offButton.addEventListener("click", () => busy(async () => {
  const sub = await registration.pushManager.getSubscription();
  if (sub) {
    try { await api("push/unsubscribe", identity(sub)); } finally { await sub.unsubscribe(); }
  }
  setSubscribed(false);
  say("Alerts are off for this device.", "ok");
}));

form.addEventListener("change", syncVisibility);

async function start() {
  const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const apple = /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  if (!supported) {
    return say(apple
      ? "On iPhone and iPad, first add this page to your Home Screen (Share, then Add to Home Screen), then open it from there."
      : "This browser cannot receive alerts. Try Chrome or Firefox, or install this page from your browser menu.", "error");
  }
  $("#alerts-zone").textContent = zone;
  form.hidden = false;
  syncVisibility();
  const ready = navigator.serviceWorker.ready;
  registration = await Promise.race([ready, new Promise((resolve) => setTimeout(resolve, 5000, null))]);
  if (!registration) {
    form.hidden = true;
    return say("The page is still getting ready. Reload it and try again.", "error");
  }
  if (Notification.permission === "denied") {
    saveButton.disabled = true;
    return say("Notifications are blocked for this site. Allow them in your browser settings, then reload this page.", "error");
  }
  const sub = await registration.pushManager.getSubscription();
  if (!sub) {
    if (!form.elements.label.value) form.elements.label.value = who()?.device || "";   // the device name given at sign-in
    return setSubscribed(false);
  }
  try {
    fillPrefs((await api("push/prefs", identity(sub))).prefs);
    setSubscribed(true);
    say("Alerts are on for this device.", "ok");
  } catch (error) {
    if (error.status === 404 && /not turned on/.test(error.message)) {
      await sub.unsubscribe();   // the server no longer knows this device
      setSubscribed(false);
      say("Alerts were turned off for this device. Turn them on again if you want them.", "info");
    } else {
      setSubscribed(true);
      say(error.message, "error");
    }
  }
}

start().catch((error) => say(error.message, "error"));
