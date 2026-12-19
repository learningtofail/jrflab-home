// Who is signed in on this device, and what kind of device it is. Both only shape what the page says to this person:
// the name comes from the plain home_who cookie the server sets at sign-in, the device kind from the browser.
export function who() {
  const match = document.cookie.split("; ").find((c) => c.startsWith("home_who="));
  if (!match) return null;
  try {
    const [name, device] = decodeURIComponent(match.slice("home_who=".length)).split("|");
    return name ? { name, device: device || "" } : null;
  } catch { return null; }
}

// "android", "ios", "tv", "windows", "mac", "linux" or "" when the browser does not say.
export function platform() {
  const ua = navigator.userAgent || "";
  if (/iPhone|iPad|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)) return "ios";
  if (/Android/.test(ua)) return /\bTV\b|AFT[A-Z]|Fire ?TV|Chromecast|Google ?TV/i.test(ua) ? "tv" : "android";
  if (/Windows/.test(ua)) return "windows";
  if (/Macintosh/.test(ua)) return "mac";
  if (/Linux|X11|CrOS/.test(ua)) return "linux";
  return "";
}

export const PLATFORM_NAMES = { android: "Android device", ios: "iPhone or iPad", tv: "TV", windows: "Windows PC", mac: "Mac", linux: "Linux PC" };
