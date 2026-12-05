/* Settings & insight drawer. One GET api/state when it opens (then every 3 s while it is open and the tab is visible), live
 * updates from the page's websocket (NOVA.onEvent / NOVA.onState, set below), and the controls: every change is POSTed at once and
 * applies live. All requests carry the page's access key (the X-Access-Key header, from access.js). Everything shown is put in with textContent, never as HTML. */
(() => {
  const $ = (id) => document.getElementById(id);
  const NOVA = window.NOVA || { apply() {}, vol: 1, chime: 1, mute: false };
  const KEY = window.NOVA_KEY;    // access.js: the key from the address or this device, checked by the server
  const drawer = $("drawer"), btn = $("drawerBtn");
  let snap = null, timer = null, restarting = false;

  // ---------------------------------------------------------------- api
  // In a header, not the address: an address ends up in history, logs and Referer headers.
  const keyHeader = () => (KEY.has() ? { "X-Access-Key": KEY.get() } : {});
  async function api(method, path, body) {
    await KEY.ready;
    const r = await fetch("api/" + path, { method, headers: { ...(body ? { "Content-Type": "application/json" } : {}), ...keyHeader() }, body: body ? JSON.stringify(body) : undefined });
    let data = null; try { data = await r.json(); } catch (e) { /* not JSON */ }
    return { ok: r.ok, status: r.status, data };
  }
  const note = (text) => { const n = $("dNote"); n.hidden = !text; n.textContent = text || ""; };

  // ---------------------------------------------------------------- small DOM helpers
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function item(main, meta, right, metaBad) {
    const d = el("div", "d-item"), m = el("div", "main"); m.appendChild(document.createTextNode(main));
    if (meta) m.appendChild(el("span", "meta" + (metaBad ? " bad" : ""), meta));
    d.appendChild(m);
    if (right) d.appendChild(right);
    return d;
  }
  function rightBox(...nodes) { const r = el("div", "right"); nodes.forEach((n) => r.appendChild(typeof n === "string" ? el("span", "", n) : n)); return r; }
  function button(label, onclick, cls) { const b = el("button", "chip " + (cls || ""), label); b.onclick = onclick; return b; }
  function fill(box, nodes, empty) { box.replaceChildren(...(nodes.length ? nodes : [el("div", "d-empty", empty)])); }
  const dur = (s) => s < 90 ? Math.round(s) + " s" : s < 5400 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h";
  const ago = (ts) => { const s = Math.max(0, Date.now() / 1000 - ts); return dur(s) + " ago"; };
  const pct = (x) => (x == null ? "–" : (Math.round(x * 10) / 10) + "%");
  const gbTotal = (x) => `${Number.isInteger(x) ? x : x.toFixed(1)} GB`;   // a whole total says 16 GB, not 16.0
  const grow = (frac) => `scaleX(${Math.round(Math.max(0, Math.min(1, frac)) * 1000) / 1000})`;   // bars grow by transform, never width
  function bar(id, frac) { const b = $(id); b.style.transform = grow(frac); b.className = frac > 0.9 ? "hot" : frac > 0.75 ? "warn" : ""; }

  // ---------------------------------------------------------------- sections
  function renderStatus(s) {
    const se = s.session || {};
    const st = $("dState"); st.textContent = se.state || "no session";
    st.className = "pill " + ({ speaking: "speaking", thinking: "thinking", listening: "listening", asleep: "idle" }[se.state] || "idle");
    $("dCtx").textContent = se.ctx_pct != null ? pct(se.ctx_pct) : "–";   // the share leads; the count is the quiet half
    $("dCtxTok").textContent = se.ctx_pct != null && se.ctx_tokens
      ? new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(se.ctx_tokens) + " tokens" : "";
    bar("dCtxBar", (se.ctx_pct || 0) / 100);
    renderGpus(s);
    renderTurns(s.turns || []);
  }
  // One block per card, by name, with what it gives and the engines on it (their memory comes from the engines status
  // live.js polls, with memory while the drawer is open). An older server sends only `gpu`, the first card with counters.
  const gpuOpen = new Set();   // cards the user unfolded: the 3 s redraw keeps them open
  function gpuBlock(name, mem, frac, meta, engines) {
    const d = el("details", "d-gpu"), head = el("summary", "d-kv d-gpu-head"), n = el("span", "d-gpu-name", name);
    n.title = name; head.appendChild(n);
    if (mem) head.appendChild(el("b", "", mem));
    if (frac != null) {
      const b = el("div", "d-bar"), i = el("i", frac > 0.9 ? "hot" : frac > 0.75 ? "warn" : "");
      i.style.transform = grow(frac); b.appendChild(i); head.appendChild(b);
    }
    d.appendChild(head);
    const more = el("div", "d-gpu-more");
    if (meta.length) more.appendChild(el("div", "d-gpu-meta", meta.join(" ")));
    if (engines.length) {
      const row = el("div", "d-gpu-engs");
      for (const [id, e] of engines) row.appendChild(el("span", "d-gpu-eng", `${id} ${e.gb.toFixed(1)} GB`));
      more.appendChild(row);
    }
    if (more.children.length) d.appendChild(more); else d.className += " bare";
    d.open = gpuOpen.has(name);
    d.addEventListener("toggle", () => { if (d.open) gpuOpen.add(name); else gpuOpen.delete(name); });
    return d;
  }
  function readings(c) {
    return [c.busy_pct != null ? `busy ${c.busy_pct}%` : "", c.temperature_c != null ? `${c.temperature_c} °C` : "",
      c.power_w != null ? `${Math.round(c.power_w)} W` : ""].filter(Boolean);
  }
  function renderGpus(s) {
    const measured = Object.entries((NOVA.engines && NOVA.engines.engines) || {}).filter(([, e]) => e.gb != null);
    let blocks;
    if (!s.gpus) {
      const g = s.gpu;
      blocks = g ? [gpuBlock("GPU", `${(g.vram_used_mib / 1024).toFixed(1)} / ${gbTotal(g.vram_total_mib / 1024)}`,
        g.vram_used_mib / g.vram_total_mib, readings(g), [])] : [];
    } else {
      const names = new Set(s.gpus.map((c) => c.name));
      blocks = s.gpus.map((c) => gpuBlock(c.name, c.total_gb != null ? `${c.used_gb.toFixed(1)} / ${gbTotal(c.total_gb)}` : "no readings",
        c.total_gb ? c.used_gb / c.total_gb : null, readings(c), measured.filter(([, e]) => e.gpu === c.name)));
      const elsewhere = measured.filter(([, e]) => !names.has(e.gpu));
      if (elsewhere.length) blocks.push(gpuBlock("not on a listed card", "", null, [], elsewhere));
    }
    fill($("dGpus"), blocks, "not available");
  }
  function renderTurns(turns) {                         // newest first -> bars oldest to newest
    const svg = $("dChart"), NS = "http://www.w3.org/2000/svg", vals = turns.slice(0, 10).reverse();
    svg.replaceChildren();
    const have = vals.filter((t) => t.ms != null);
    if (have.length) svg.removeAttribute("hidden"); else svg.setAttribute("hidden", "");
    $("dLat").textContent = turns.length && turns[0].ms != null ? turns[0].ms + " ms" : "–";
    if (!have.length) return;
    const top = Math.max(1500, ...have.map((t) => t.ms)), w = 200 / 10;
    vals.forEach((t, i) => {
      if (t.ms == null) return;
      const h = Math.max(2, (t.ms / top) * 44), r = document.createElementNS(NS, "rect");
      r.setAttribute("x", i * w + 3); r.setAttribute("width", w - 6); r.setAttribute("y", 46 - h); r.setAttribute("height", h); r.setAttribute("rx", 2);
      r.style.fill = t.ms < 800 ? "var(--brand-sage)" : t.ms < 1500 ? "var(--brand-butter)" : "var(--brand-coral)";
      const title = document.createElementNS(NS, "title"); title.textContent = `turn ${t.turn}: ${t.ms} ms`; r.appendChild(title);
      svg.appendChild(r);
    });
  }
  function renderActivity(s) {
    fill($("dHandoffs"), (s.handoffs || []).map((h) => {
      const it = item(`${h.kind} ${h.task_id}`, h.status === "expired" ? "expired: its answer is gone" : h.status === "interrupted" ? "stopped by a restart" : `model ${h.model}`,   // Nova: expired and interrupted rows,
        rightBox(dur(h.age_s), ...(h.status === "running" ? [button("Cancel", async () => { await act("tasks/cancel", { task_id: h.task_id }); })] : [])));   // and a running one's Cancel
      if (h.open) {   // Nova: where a tracked job's session opens, and while it runs, that what is typed there waits
        it.firstChild.appendChild(el("span", "meta", h.open));
        if (h.status === "running") it.firstChild.appendChild(el("span", "meta", "running: anything you type there waits until it finishes"));
      }
      return it;
    }), "none running");
    fill($("dTools"), (s.tools || []).map((t) => {
      const it = item(t.name, "", rightBox((t.ms != null ? t.ms : "–") + " ms", ago(t.ts)));
      it.firstChild.appendChild(el("span", "meta", t.args)); it.firstChild.appendChild(el("span", "meta" + (t.ok ? "" : " bad"), "→ " + t.result));
      return it;
    }), "no tool calls yet");
  }
  // Nova: the thinking sounds and voice moods switches belong to their plugins, so a row shows only where /api/state says
  // one is loaded. The filler's wait follows its switch; the moods switch is for Breeze voices only.
  function renderThinking(c) {
    const loaded = c.thinking_sounds_loaded === true;
    $("dThinkRow").hidden = !loaded; $("dThinkDelayRow").hidden = !loaded;
    if (!loaded) { $("sThink").checked = false; return; }
    $("sThink").checked = !!c.thinking_sounds;
    $("sThinkDelay").value = c.thinking_delay_s;
    $("oThinkDelay").textContent = (+c.thinking_delay_s).toFixed(1) + " s";
    $("sThinkDelay").disabled = !c.thinking_sounds;
  }
  function breezeOnly() { return !!(voices && voices.engine && voices.engine !== "breeze"); }
  function renderMoods(c) {
    const loaded = c.voice_moods_loaded === true, only = breezeOnly();
    $("dMoodsRow").hidden = !loaded;
    $("sMoods").checked = !!c.voice_moods;
    $("sMoods").disabled = !loaded || only;
    $("dMoodsNote").textContent = loaded && only ? "Breeze voices only" : "";
  }
  function renderSettings(s) {
    const c = s.settings || {};
    NOVA.vol = c.ui_volume; NOVA.chime = c.ui_chime_volume; NOVA.apply();   // mic mute is page-local: never saved, never restored
    if (drawer.contains(document.activeElement) && document.activeElement.type === "range") return;   // do not move a slider under the finger
    const set = (id, out, v, fmt) => { $(id).value = v; $(out).textContent = fmt(v); };
    set("sVolume", "oVolume", c.ui_volume, (v) => Math.round(v * 100) + "%");
    set("sDuck", "oDuck", c.duck_gain, (v) => Math.round(v * 100) + "%");
    set("sChime", "oChime", c.ui_chime_volume, (v) => Math.round(v * 100) + "%");
    set("sEcho", "oEcho", c.echo_window_s, (v) => (+v === 0 ? "off" : v + " s"));
    $("sMute").checked = !!NOVA.mute;
    renderThinking(c); renderMoods(c);
    $("sWake").indeterminate = false; $("sWake").checked = !!c.wake_on;
    NOVA_NAME.set(s.assistant_name);
    $("dWakeName").textContent = s.wake_name ? `(${NOVA_NAME.say(s.wake_name)})` : "";
    renderPersonas(s); renderVoiceCache(s); renderVoices();
  }
  // The pick is what the next conversation starts as; the conversation running now may be another (a spoken switch).
  function renderPersonas(s) {
    const c = s.settings || {}, se = s.session || {}, now = se.active && se.persona ? se.persona : "";
    const names = [...(s.personas || [])];
    if (c.persona && !names.includes(c.persona)) names.push(c.persona);   // a saved pick whose file went: still say what it is
    const sel = $("sPersona"), have = names.join("|") + "/" + now;
    if (sel.dataset.have !== have) {
      sel.replaceChildren(...names.map((p) => { const o = el("option", "", p === now ? p + " (now)" : p); o.value = p; return o; }));
      sel.dataset.have = have;
    }
    sel.value = c.persona;
    $("dPersonaNow").textContent = !now ? `The next conversation starts as ${c.persona}.`
      : now === c.persona ? `Now: ${now}.` : `Now: ${now}. The next conversation starts as ${c.persona}.`;
  }
  // The controls that show or change the server's settings: never shown with a value the server did not give.
  // Restart stays usable when the state cannot be read but the key is good (it is what helps then); without the key it is locked too.
  const SERVER_CONTROLS = ["sVolume", "sDuck", "sChime", "sEcho", "sWake", "sPersona", "dEditPersona", "dNew", "sThink", "sThinkDelay", "sMoods",
    "dDesignBtn", "dDesignGo", "dDesignKeep"];
  function serverControls(on) {
    for (const id of SERVER_CONTROLS) $(id).disabled = !on;
    if (!on) { $("sWake").checked = false; $("sWake").indeterminate = true; }
  }
  function lockPersonas() {
    const sel = $("sPersona");
    sel.replaceChildren(el("option", "", "locked: needs the access key")); sel.dataset.have = "";
    $("dPersonaNow").textContent = "";
  }
  // One renderer for every plugin panel, drawn after core's own sections. A plugin's words only ever reach the page as text.
  function panelButton(p, r, name) {
    const a = p.actions[name];
    return button(a.label, async () => {
      if (a.confirm && !confirm(a.confirm + "\n\n" + r.text)) return;
      await act("plugins/" + encodeURIComponent(p.plugin) + "/" + encodeURIComponent(name), { id: r.id });
    });
  }
  function renderPanel(p) {
    const key = "speakrail.d.panel." + p.plugin + "/" + p.title, d = el("details"), list = el("div", "d-list");
    d.open = localStorage.getItem(key) !== "0";               // the 3 s redraw must not unfold what the user folded
    d.addEventListener("toggle", () => localStorage.setItem(key, d.open ? "1" : "0"));
    fill(list, (p.rows || []).map((r) => item(r.text, r.detail, rightBox(...(r.actions || []).filter((n) => p.actions[n]).map((n) => panelButton(p, r, n))))), "nothing");
    d.appendChild(el("summary", "", p.title)); d.appendChild(list);
    return d;
  }
  function renderPanels(s) { $("dPanels").replaceChildren(...(s.panels || []).map(renderPanel)); }
  // Nova: Restart needs a command this install knows; without one the button is off and the page says why (an older server sends nothing: usable).
  function renderRestart(r) {
    const off = !!r && r.available === false;
    $("dRestart").disabled = off;
    $("dRestartWhy").textContent = off ? r.why || "" : ""; $("dRestartWhy").hidden = !off;
  }
  function render(s) {
    snap = s; note(""); serverControls(true); renderRestart(s.restart);
    renderStatus(s); renderActivity(s); renderSettings(s); renderPanels(s);
  }
  serverControls(false);

  // ---------------------------------------------------------------- load / poll
  let readSeq = 0;      // the 3 s poll and an action can overlap: only the newest read is drawn
  async function refresh() {
    const mine = ++readSeq;
    try {
      const r = await api("GET", "state");
      if (mine !== readSeq) return false;
      if (r.status === 401) {
        snap = null; serverControls(false); lockPersonas(); $("dRestart").disabled = true; renderVoiceCache({});   // no key: the server would refuse it too
        note("This page needs its access key: use “Enter access key” under Session."); return false;
      }
      if (!r.ok) { note(NOVA_NAME.fill("Could not read the state of {name} (", "Could not read the state (") + r.status + ")."); return false; }
      render(r.data); return true;
    } catch (e) { if (mine === readSeq) note(NOVA_NAME.fill("{name} is not answering.", "The assistant is not answering.")); return false; }
  }
  function schedule() {
    clearTimeout(timer);
    if (drawer.hidden || restarting) return;
    timer = setTimeout(async () => { if (!document.hidden) await refresh(); schedule(); }, 3000);
  }
  async function act(path, body) {
    const r = await api("POST", path, body);
    const said = !r.ok ? (r.data && r.data.error) || "That did not work (" + r.status + ")." : (r.data && r.data.error) || "";
    await refresh();
    if (said) note(said);                      // after the read: a good read clears the note
    return r;
  }

  function open(on) {
    drawer.hidden = !on; $("dBackdrop").hidden = !on; document.body.classList.toggle("d-open", on);
    btn.setAttribute("aria-expanded", on ? "true" : "false");
    window.dispatchEvent(new Event("resize"));            // wide screens: the page makes room, the blob follows
    localStorage.setItem("speakrail.drawer", on ? "1" : "0");
    NOVA.wantMemory = on;                                  // the engines status then measures each engine (its card rows)
    if (on) { voiceSaid = ""; refresh(); schedule(); loadVoices(); if (NOVA.pollEngines) NOVA.pollEngines(); } else clearTimeout(timer);
  }
  btn.onclick = (e) => { e.stopPropagation(); open(drawer.hidden); };
  $("dClose").onclick = () => open(false);
  $("dBackdrop").onclick = () => open(false);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !drawer.hidden) open(false); });
  for (const d of drawer.querySelectorAll("details")) {                 // remember which sections are folded
    const k = "speakrail.d." + d.id, v = localStorage.getItem(k); if (v != null) d.open = v === "1";
    d.addEventListener("toggle", () => localStorage.setItem(k, d.open ? "1" : "0"));
  }

  // ---------------------------------------------------------------- live events from the websocket
  NOVA.onState = (s) => {
    if (drawer.hidden) return;
    const st = $("dState"); st.textContent = s; st.className = "pill " + ({ speaking: "speaking", thinking: "thinking", listening: "listening" }[s] || "idle");
  };
  NOVA.onEngines = () => { if (snap && !drawer.hidden) renderGpus(snap); };
  NOVA.onEvent = (m) => {
    if (!snap || drawer.hidden) return;
    if (m.type === "turn") { snap.turns = [{ turn: m.turn, ms: m.word_end_to_ear }, ...(snap.turns || [])].slice(0, 10); renderTurns(snap.turns); }
    else if (m.type === "tool") refresh();     // the server scrubs tool args / results: show only what the snapshot holds
    else if (m.type === "wake") { const st = $("dState"); st.textContent = m.state === "awake" ? "listening" : "asleep"; }
    else if (m.type === "reset") refresh();
  };

  // ---------------------------------------------------------------- controls
  const debounce = {};
  function setting(key, value, delay) {
    clearTimeout(debounce[key]);
    debounce[key] = setTimeout(async () => {
      const r = await api("POST", "settings", { [key]: value });
      if (!r.ok) { note((r.data && r.data.error) || "Could not save the setting."); refresh(); return; }
      note(""); if (snap) { snap.settings = r.data; NOVA.vol = r.data.ui_volume; NOVA.chime = r.data.ui_chime_volume; NOVA.apply(); }
    }, delay);
  }
  function slider(id, out, key, fmt, apply) {
    const s = $(id);
    s.oninput = () => { $(out).textContent = fmt(+s.value); if (apply) apply(+s.value); setting(key, +s.value, 250); };   // moves her volume / chime at once, saves when you pause
  }
  slider("sVolume", "oVolume", "ui_volume", (v) => Math.round(v * 100) + "%", (v) => { NOVA.vol = v; NOVA.apply(); });
  slider("sChime", "oChime", "ui_chime_volume", (v) => Math.round(v * 100) + "%", (v) => { NOVA.chime = v; });
  slider("sDuck", "oDuck", "duck_gain", (v) => Math.round(v * 100) + "%");
  slider("sEcho", "oEcho", "echo_window_s", (v) => (v === 0 ? "off" : v + " s"));
  slider("sThinkDelay", "oThinkDelay", "thinking_delay_s", (v) => v.toFixed(1) + " s");
  $("sThink").onchange = (e) => { $("sThinkDelay").disabled = !e.target.checked; setting("thinking_sounds", e.target.checked, 0); };
  $("sMoods").onchange = (e) => setting("voice_moods", e.target.checked, 0);
  $("sMute").onchange = (e) => { NOVA.mute = e.target.checked; NOVA.apply(); };   // page-local only (not saved)
  $("sWake").onchange = (e) => { e.target.indeterminate = false; setting("wake_on", e.target.checked, 0); };
  $("sPersona").onchange = async (e) => {
    const name = e.target.value, r = await act("settings", { persona: name });
    if (!r.ok || (r.data && r.data.error)) return;
    if (!$("dEditor").hidden) loadPersona();
    // A live conversation switches in place: the server rebuilds its prompt and keeps what was said.
    const se = (snap && snap.session) || {}, differs = se.active && se.persona !== name;
    note(differs ? `Now talking as ${name}.` : `${name} starts with the next conversation.`);
  };

  async function loadPersona() {
    const r = await api("GET", "persona?name=" + encodeURIComponent($("sPersona").value));
    if (!r.ok) { note((r.data && r.data.error) || "Could not read that persona."); return; }
    $("dText").value = r.data.text;
    $("dComments").textContent = r.data.comments.length ? r.data.comments.length + " comment line(s) in the file are kept." : "";
  }
  $("dEditPersona").onclick = async () => { $("dEditor").hidden = false; await loadPersona(); };

  // ---------------------------------------------------------------- voice: GET api/voices when the drawer opens, a pick is a setting
  let voices = null;          // the last answer of api/voices
  let voiceSaid = "";         // what the last pick came to, kept over the 3 s redraw until the drawer closes
  const voiceNote = (text) => { $("dVoiceNote").textContent = text || ""; };
  function cacheWords(p) {    // a voice's phrase clips being rendered, as /api/state's phrase_cache gives them
    if (!p) return "";
    if (p.state === "failed") return "could not learn its common phrases";
    return p.state === "done" ? "" : `learning common phrases: ${p.rendered} / ${p.total}`;
  }
  function renderVoiceCache(s) {
    $("dVoiceCache").textContent = Object.entries(s.phrase_cache || {}).filter(([, p]) => p.state === "rendering" || p.state === "waiting")
      .map(([v, p]) => `${v} is learning its common phrases (${p.rendered} / ${p.total}): its first words are a little slower until then.`).join(" ");
  }
  function voiceRow(id, name, meta, picked) {
    const b = el("button", "d-voice"); b.type = "button";
    b.setAttribute("role", "option"); b.setAttribute("aria-selected", picked ? "true" : "false"); b.dataset.voice = id;
    b.appendChild(el("span", "name", name));
    if (meta) b.appendChild(el("span", "meta", meta));
    if (id && id === voices.current) b.appendChild(el("span", "badge", "now"));
    const cache = id ? cacheWords(((snap && snap.phrase_cache) || {})[id]) : "";
    if (cache) b.appendChild(el("span", "meta" + (cache.startsWith("could") ? " bad" : ""), cache));
    b.onclick = () => pickVoice(id);
    return b;
  }
  function renderVoices() {
    if (!voices) return;
    const v = voices, btn = $("dVoiceBtn"), def = v.default || "", byDefault = !v.selected || v.selected === def;
    btn.textContent = v.current || def || "–";
    btn.disabled = !v.reachable || v.voices.length <= 1;
    $("dDesignBtn").hidden = v.engine !== "breeze" || !v.reachable;   // designing needs the Breeze server itself
    if ($("dDesignBtn").hidden) { $("dDesign").hidden = true; $("dDesignBtn").setAttribute("aria-expanded", "false"); }
    if (btn.disabled) showVoiceList(false);                  // nothing to pick from: no list to open
    $("dVoiceList").replaceChildren(voiceRow("", "Default", def ? `${def}, as the server started` : "as the server started", byDefault),
      ...v.voices.map((r) => voiceRow(r.id, r.id, r.description, !byDefault && v.selected === r.id)));
    const running = snap && snap.session && snap.session.active ? snap.session.persona : "", own = running && v.persona_voices[running];
    voiceNote(!v.reachable ? "The voice server cannot be reached." : v.voices.length <= 1 ? "This speech engine has one voice."
      : [voiceSaid, own ? `${running} speaks as ${own} while it runs.` : ""].filter(Boolean).join(" "));
    if (snap) renderMoods(snap.settings || {});   // Nova: the engine that answered decides the moods switch
  }
  let voiceSeq = 0;           // as readSeq: a pick's reload and the drawer's own can overlap
  async function loadVoices() {
    const mine = ++voiceSeq, r = await api("GET", "voices");
    if (mine !== voiceSeq) return;
    if (r.status === 401) { voices = null; const b = $("dVoiceBtn"); b.textContent = "locked"; b.disabled = true; showVoiceList(false); voiceNote(""); return; }
    if (!r.ok || !r.data) { voiceNote("Could not read the voices (" + r.status + ")."); return; }
    voices = r.data; renderVoices();
  }
  function showVoiceList(on) { $("dVoiceList").hidden = !on; $("dVoiceBtn").setAttribute("aria-expanded", on ? "true" : "false"); }
  async function pickVoice(id) {
    const r = await api("POST", "settings", { voice: id || null });     // null: back to the voice the server started with
    voiceSaid = !r.ok || (r.data && r.data.error) ? (r.data && r.data.error) || "Could not change the voice (" + r.status + ")."
      : id ? `${id} speaks from the next reply.` : "The default voice speaks from the next reply.";
    voiceNote(voiceSaid);
    if (r.ok) { await loadVoices(); await refresh(); }
  }
  $("dVoiceBtn").onclick = async () => { const on = $("dVoiceList").hidden; showVoiceList(on); if (on) await loadVoices(); };

  // ---------------------------------------------------------------- describe a voice: one design render, then keep or try another
  // Breeze designs from the description (`instruction`) alone; "keep" uploads the very clip that was played as the
  // reference of a saved voice, so what was auditioned is what is cloned.
  let designId = "", designBusy = false;
  const designNote = (text) => { $("dDesignNote").textContent = text || ""; };
  const slug = (text) => text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "my-voice";
  async function designSample() {
    if (designBusy) return;
    const description = $("dDesignText").value.trim();
    if (!description) { designNote("Type a description first."); return; }
    designBusy = true; $("dDesignGo").disabled = true; $("dDesignKeep").disabled = true;
    designNote("Designing a sample: this takes a few seconds.");
    try {
      await KEY.ready;
      const r = await fetch("api/voices/design", { method: "POST", headers: { "Content-Type": "application/json", ...keyHeader() }, body: JSON.stringify({ description }) });
      if (!r.ok) {
        let data = null; try { data = await r.json(); } catch (e) { /* not JSON */ }
        designNote((data && data.error) || "Could not design a sample (" + r.status + ").");
        return;
      }
      const blob = await r.blob(), audio = $("dDesignAudio");
      designId = r.headers.get("X-Design-Id") || "";
      audio.src = URL.createObjectURL(blob); audio.volume = NOVA.vol; audio.hidden = false;
      audio.play().catch(() => {});                       // a browser that wants a tap first leaves the controls there
      $("dDesignSave").hidden = false; $("dDesignGo").textContent = "Try another";
      if (!$("dDesignName").value.trim()) $("dDesignName").value = slug(description);
      designNote("Listen, then keep it or try another.");
    } catch (e) { designNote("Could not design a sample."); }
    finally { designBusy = false; $("dDesignGo").disabled = false; $("dDesignKeep").disabled = false; }
  }
  async function keepVoice() {
    if (designBusy) return;
    const name = $("dDesignName").value.trim();
    if (!name) { designNote("Give it a name first: letters, digits, dash or underscore."); return; }
    designBusy = true; $("dDesignKeep").disabled = true;
    designNote("Saving the voice…");
    const r = await api("POST", "voices/keep", { id: designId, name });
    designBusy = false; $("dDesignKeep").disabled = false;
    if (!r.ok || (r.data && r.data.error)) { designNote((r.data && r.data.error) || "Could not save it (" + r.status + ")."); return; }
    designNote(`${r.data.id} is saved. Pick it in the voice list above.`);
    designId = ""; $("dDesignAudio").hidden = true; $("dDesignSave").hidden = true; $("dDesignGo").textContent = "Design a sample";
    await loadVoices();
  }
  $("dDesignBtn").onclick = () => {
    const on = $("dDesign").hidden;
    $("dDesign").hidden = !on; $("dDesignBtn").setAttribute("aria-expanded", on ? "true" : "false");
    if (on) $("dDesignText").focus();
  };
  $("dDesignGo").onclick = designSample;
  $("dDesignKeep").onclick = keepVoice;
  $("dCancelPersona").onclick = () => { $("dEditor").hidden = true; };
  $("dSavePersona").onclick = async () => {
    const r = await api("PUT", "persona", { name: $("sPersona").value, text: $("dText").value });
    if (!r.ok) { note((r.data && r.data.error) || "Could not save."); return; }
    $("dEditor").hidden = true; note("Saved. It applies from the next conversation.");
  };
  $("dNew").onclick = async () => { if (confirm(NOVA_NAME.fill("Start a new conversation? {name} forgets what was said in this one.", "Start a new conversation? What was said in this one is forgotten."))) { const r = await act("session/new"); if (r.ok && !(r.data && r.data.error)) note("New conversation started."); } };

  // ---------------------------------------------------------------- access key
  const keyBtn = $("dKey");
  function showKeyButton() {      // a server that needs no key has nothing to enter or forget
    keyBtn.hidden = !KEY.needed();
    keyBtn.textContent = KEY.has() ? "Forget key on this device" : "Enter access key";
  }
  keyBtn.onclick = async () => { if (KEY.has()) KEY.forget(); else await KEY.ask(); };
  KEY.onChange(() => { showKeyButton(); refresh(); });
  KEY.ready.then(showKeyButton);

  // ---------------------------------------------------------------- restart
  $("dRestart").onclick = async () => {
    if (!confirm(NOVA_NAME.fill("Restart {name} now?\n\n{name} is offline for about a minute, and the conversation in progress ends.", "Restart now?\n\nThe assistant is offline for about a minute, and the conversation in progress ends."))) return;
    let r = await api("POST", "session/restart", { confirm: true });
    if (r.status === 409 && r.data && r.data.busy) {
      if (!confirm(NOVA_NAME.fill("{name} is in the middle of a conversation. Restart anyway?", "The assistant is in the middle of a conversation. Restart anyway?"))) return;
      r = await api("POST", "session/restart", { confirm: true, force: true });
    }
    if (!r.ok) { note((r.data && r.data.error) || "Restart failed (" + r.status + ")."); return; }
    waitForRestart();
  };
  async function waitForRestart() {
    restarting = true; clearTimeout(timer);
    const box = $("dRestarting"); box.hidden = false;
    $("dRestartTitle").textContent = NOVA_NAME.fill("Restarting {name}…", "Restarting…"); $("dRestartText").textContent = "This takes about a minute. This page will reconnect by itself.";
    const t0 = Date.now(); let wentDown = false;
    while (Date.now() - t0 < 240000) {
      await new Promise((r) => setTimeout(r, 2000));
      let up = false;
      try { const r = await fetch("api/state", { headers: keyHeader() }); up = r.status === 200; } catch (e) { up = false; }
      if (!up) wentDown = true;
      else if (wentDown) {
        $("dRestartTitle").textContent = NOVA_NAME.fill("{name} is back", "Back online"); $("dRestartText").textContent = "Tap “Allow microphone & start” to talk again.";
        await new Promise((r) => setTimeout(r, 1800));
        box.hidden = true; restarting = false; await refresh(); schedule(); return;
      }
    }
    $("dRestartTitle").textContent = NOVA_NAME.fill("{name} has not come back yet", "The assistant has not come back yet"); $("dRestartText").textContent = "Check the logs on the machine. Reload this page to try again.";
    restarting = false;
    setTimeout(() => { box.hidden = true; }, 8000);
  }

  // ---------------------------------------------------------------- start: apply the saved audio settings even with the drawer closed
  (async () => {
    await refresh();                                    // sets NOVA.vol / chime / mute from settings.json
    if (!drawer.hidden) return;
    if (localStorage.getItem("speakrail.drawer") === "1" || new URLSearchParams(location.search).get("drawer") === "1") open(true);
  })();
  window.novaDrawer = { open, refresh };
})();
