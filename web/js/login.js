// Family sign-in. The password goes to /auth/login on this site; the server answers with a session cookie.
// Nothing is stored in the page, and the password is never put in an address.
const form = document.getElementById("login-form");
const note = document.getElementById("login-note");
const send = document.getElementById("login-send");

const target = () => {
  const next = new URLSearchParams(location.search).get("next") || "";
  const safe = next.startsWith("/") && !next.startsWith("//") && !next.includes("\\") && !next.startsWith("/login.html");
  return safe ? next : "./";
};

// Show or hide the typed characters. The box keeps its place and focus either way.
document.getElementById("login-show").addEventListener("change", (event) => {
  form.elements.password.type = event.target.checked ? "text" : "password";
});

// The safety check: the server hands out a challenge, this device solves it (a second or two), and the answer goes
// with the password. No puzzle and no outside service, so nothing to see, hear or solve.
async function prove() {
  const reply = await fetch("auth/challenge", { cache: "no-store" });
  if (!reply.ok) throw new Error("challenge");
  const { token, bits } = await reply.json();
  const counter = await new Promise((resolve, reject) => {
    let worker = null;
    try { worker = new Worker("js/pow-worker.js", { type: "module" }); } catch { worker = null; }
    if (!worker) {
      import("./pow-core.js").then(({ solve }) => resolve(solve(token, bits)), reject);
      return;
    }
    worker.onmessage = (event) => { worker.terminate(); resolve(event.data.counter); };
    worker.onerror = () => {
      worker.terminate();
      import("./pow-core.js").then(({ solve }) => resolve(solve(token, bits)), reject);
    };
    worker.postMessage({ token, bits });
  });
  return { token, counter };
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const password = form.elements.password.value;
  if (!password) return;
  send.disabled = true;
  note.dataset.kind = "";
  note.textContent = "Checking, one moment.";
  form.elements.password.removeAttribute("aria-invalid");
  try {
    const proof = await prove();
    note.textContent = "";
    const reply = await fetch("auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password, proof }),
    });
    let doc = {};
    try { doc = await reply.json(); } catch { /* handled below */ }
    if (!reply.ok) {
      note.dataset.kind = "error";
      note.textContent = doc.error || "That did not work. Try again.";
      form.elements.password.setAttribute("aria-invalid", "true");
      form.elements.password.select();
    } else if (doc.next === "device") {
      showDeviceStep();
      return;
    } else {
      location.replace(target());
      return;
    }
  } catch {
    note.dataset.kind = "error";
    note.textContent = "Cannot reach the home server. Check your connection and try again.";
  }
  send.disabled = false;
});

// Step two: the right password only opens this step. Naming the device is what finishes signing in.
const deviceForm = document.getElementById("device-form");
const deviceNote = document.getElementById("device-note");
const deviceSend = document.getElementById("device-send");

const guessDevice = () => {
  const ua = navigator.userAgent || "";
  if (/iPhone/.test(ua)) return "iPhone";
  if (/iPad/.test(ua)) return "iPad";
  if (/Android/.test(ua)) return /Mobile/.test(ua) ? "Android phone" : "Android tablet";
  if (/Windows/.test(ua)) return "Windows PC";
  if (/Macintosh/.test(ua)) return "Mac";
  if (/Linux/.test(ua)) return "Linux PC";
  return "";
};

function showDeviceStep() {
  form.hidden = true;
  document.querySelector(".login-page h1").textContent = "One more step";
  document.querySelector(".login-page > p").hidden = true;
  deviceForm.hidden = false;
  // A returning device still has its note of who and which device: use it, else guess from the browser.
  const note = document.cookie.split("; ").find((c) => c.startsWith("home_who="));
  let before = [];
  try { before = note ? decodeURIComponent(note.slice(9)).split("|") : []; } catch { before = []; }
  deviceForm.elements.name.value = before[0] || "";
  deviceForm.elements.device.value = before[1] || guessDevice();
  deviceForm.elements.name.focus();
}

deviceForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  deviceSend.disabled = true;
  deviceNote.textContent = "";
  try {
    const reply = await fetch("auth/device", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: deviceForm.elements.name.value, device: deviceForm.elements.device.value }),
    });
    let doc = {};
    try { doc = await reply.json(); } catch { /* handled below */ }
    if (reply.ok) {
      location.replace(target());
      return;
    }
    deviceNote.dataset.kind = "error";
    deviceNote.textContent = doc.error || "That did not work. Try again.";
    if (reply.status === 401) {          // the password step timed out: start again
      form.hidden = false; deviceForm.hidden = true;
      document.querySelector(".login-page h1").textContent = "Family sign-in";
      document.querySelector(".login-page > p").hidden = false;
    }
  } catch {
    deviceNote.dataset.kind = "error";
    deviceNote.textContent = "Cannot reach the home server. Check your connection and try again.";
  }
  deviceSend.disabled = false;
});
