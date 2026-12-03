/* The page's access key. Agent hand-offs, the settings drawer and restart need it; plain voice does not.
 * It is looked for in the address (?ck=, which is then taken out of the address bar), then in this browser's
 * storage; the server says whether it is right (api/access/check) before it is kept, and a key it refuses is
 * never stored. With none, a dialog asks; "Not now" (or Esc) leaves the page in plain voice mode for this tab,
 * and the drawer's "Enter access key" brings the dialog back. "Remember on this device" decides where a key is
 * kept: localStorage (every visit) or sessionStorage (this tab only).
 * The key is only ever put in the dialog's password field, in storage and in requests: never in markup, text or logs. */
(() => {
  const $ = (id) => document.getElementById(id);
  const STORE = "assistant.access_key", DISMISSED = "assistant.access_key_dismissed";
  let key = "", open = false, asking = null;   // open: the server needs no key from any page
  const listeners = [];

  // Storage may be off (private mode): every call then behaves as if nothing was kept.
  const safe = (fn, otherwise) => { try { return fn(); } catch (e) { return otherwise; } };
  const stored = () => safe(() => localStorage.getItem(STORE) || sessionStorage.getItem(STORE) || "", "");
  const keep = (k, device) => safe(() => {
    (device ? localStorage : sessionStorage).setItem(STORE, k);
    (device ? sessionStorage : localStorage).removeItem(STORE);
    sessionStorage.removeItem(DISMISSED);
  });
  const drop = () => safe(() => { localStorage.removeItem(STORE); sessionStorage.removeItem(STORE); });
  const changed = () => listeners.forEach((fn) => fn());

  // "ok", "wrong", "wait" (the server is slowing guesses down) or "down"; an empty key asks whether any is needed
  async function check(candidate) {
    try {
      const r = await fetch("api/access/check", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ key: candidate }) });
      return r.status === 200 ? "ok" : r.status === 429 ? "wait" : "wrong";
    } catch (e) { return "down"; }
  }

  function ask() {
    if (asking) return asking;   // one dialog: a second call waits for the same answer
    $("keyError").textContent = ""; $("keyInput").value = "";
    asking = new Promise((resolve) => { $("keyDialog").addEventListener("close", resolve, { once: true }); });
    asking.then(() => { asking = null; });
    $("keyDialog").showModal();
    return asking;
  }

  async function submit(ev) {
    ev.preventDefault();
    const given = $("keyInput").value.trim(), err = $("keyError");
    if (!given) { err.textContent = "Type the access key."; return; }
    const verdict = await check(given);
    if (verdict === "ok") {
      key = given;
      keep(given, $("keyRemember").checked);
      $("keyInput").value = "";
      $("keyDialog").close(); changed(); return;
    }
    err.textContent = verdict === "wait" ? "Too many tries. Wait a minute, then try again."
      : verdict === "down" ? "Could not reach the server." : "That is not the right key.";
  }

  async function init() {
    const url = new URL(location.href), fromUrl = url.searchParams.get("ck") || "";
    if (url.searchParams.has("ck")) {   // out of the address bar, so it is not left in the history
      url.searchParams.delete("ck");
      history.replaceState(null, "", url.pathname + url.search + url.hash);
    }
    const probe = await check(""), saved = stored();
    if (probe === "ok") { open = true; return; }
    if (probe === "down") { key = fromUrl || saved; return; }   // cannot tell: keep what there is, say nothing
    // A refused key in the address does not hide a good saved one.
    let savedRefused = false;
    for (const candidate of new Set([fromUrl, saved].filter(Boolean))) {
      const verdict = await check(candidate);
      if (verdict === "ok") { key = candidate; if (candidate === fromUrl) keep(candidate, true); return; }
      if (verdict !== "wrong") {   // down or slowed: cannot tell; a saved key behind a refused-by-lockout one is still tried
        if (!key) key = candidate;
        continue;
      }
      if (candidate === saved) savedRefused = true;
    }
    if (savedRefused) drop();   // a saved key the server no longer accepts
    if (key) return;   // the address key could not be checked just now: keep it
    if (!safe(() => sessionStorage.getItem(DISMISSED))) await ask();
  }

  $("keyForm").addEventListener("submit", submit);
  $("keyCancel").addEventListener("click", () => $("keyDialog").close());
  // Cancel, Esc and a right key all close it; only a close with no key is "Not now", and it is remembered for the tab.
  $("keyDialog").addEventListener("close", () => { $("keyInput").value = ""; if (!key) safe(() => sessionStorage.setItem(DISMISSED, "1")); });

  window.NOVA_KEY = {
    ready: init(),
    get: () => key,
    has: () => key !== "",
    needed: () => !open,
    ask,
    forget: () => { drop(); safe(() => sessionStorage.removeItem(DISMISSED)); key = ""; changed(); },
    onChange: (fn) => listeners.push(fn),
  };
})();
