// Modified by the Nova project; see nova_core/CHANGES.md.
/* speakrail live UI: the same ws protocol as web/app.js (16 kHz int16 up, 24 kHz int16 + JSON events down), presented as
 * a visualizer (static/styles.js) that moves with the voices, subtitles for the reply, and a card per web search. Barge-in and web search
 * are chosen in the settings drawer and sent as query params on connect (they only apply on the next start). */
const $ = (id) => document.getElementById(id);
const CAPTURE_HZ = 16000;
const SETTINGS = ["barge", "search", "showlog"];

let ws, micCtx, playCtx, worklet, stream, analyser, anaBuf, outGain;
let sources = [], playCursor = 0, uttStart = 0, uttId = 0;
let waking = false, failed = false;   // the engines are loading for this session; the server refused it
const ijUtts = new Set();   // utts of v3 interjections (live tasks): never cut by the next utt
let running = false;
// amd-port: settings drawer: the page-side audio levels (drawer.js sets them from /api/state and the sliders)
const NOVA = window.NOVA = { vol: 1, chime: 1, mute: false, apply() {
  if (volGain) volGain.gain.value = this.vol;
  if (stream) stream.getAudioTracks().forEach((t) => { t.enabled = !this.mute; });
  if (this.mute) lvl.micTarget = 0;
  const pill = document.getElementById("micmute"); if (pill) pill.hidden = !this.mute;   // visible while muted
}, onEvent: null, running: () => running };
let volGain;

// ---------------------------------------------------------------- this device's choices (in the settings drawer, kept in localStorage)
function closeMenus() { $("engPanel").hidden = true; $("engines").setAttribute("aria-expanded", "false"); }
document.addEventListener("click", closeMenus);
for (const id of SETTINGS) {
  const el = $(id), saved = localStorage.getItem("speakrail." + id);
  if (saved != null) { if (el.type === "checkbox") el.checked = saved === "1"; else el.value = saved; }
  el.onchange = () => { localStorage.setItem("speakrail." + id, el.type === "checkbox" ? (el.checked ? "1" : "0") : el.value); if (id === "showlog") $("log").hidden = !el.checked; };
}
$("log").hidden = !$("showlog").checked;
function lockSettings(lock) { for (const id of SETTINGS) if (id !== "showlog") $(id).disabled = lock; }

// ---------------------------------------------------------------- blob
const canvas = $("blob"), ctx = canvas.getContext("2d");
const lvl = { mic: 0, micTarget: 0, head: 0, bot: 0, botTarget: 0 };   // 0..1, smoothed in the draw loop
const MIC_FLOOR = 0.05;   // a mic level under this is room noise or a muted mic: the turn head may not lift the picture
let botSpeaking = false;
function resize() {
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = canvas.clientWidth * dpr; canvas.height = canvas.clientHeight * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}
window.addEventListener("resize", resize); resize();
new ResizeObserver(resize).observe(canvas);            // the split view changes the canvas's width, not the window's

function drawBlob(t) {
  requestAnimationFrame(drawBlob);                                 // first, so an error below cannot stop the loop
  const w = canvas.clientWidth, h = canvas.clientHeight;
  // smoothing: fast attack, slow release, so a syllable shows and the shape settles gently
  lvl.mic += (lvl.micTarget - lvl.mic) * (lvl.micTarget > lvl.mic ? 0.35 : 0.06);
  lvl.bot += (lvl.botTarget - lvl.bot) * (lvl.botTarget > lvl.bot ? 0.4 : 0.08);
  // the mic level, lifted by the turn head's P(speaking) only while the mic itself carries sound: on silence or a
  // muted mic the head can sit at 0.3-0.6 for minutes, which alone would keep the visualizer "listening"
  const heard = NOVA.mute ? 0 : Math.min(1, lvl.mic / MIC_FLOOR);
  const user = Math.min(1, lvl.mic * 1.6 + lvl.head * 0.4 * heard);
  const bot = Math.min(1, lvl.bot * 1.8);
  // output level from the playback analyser (drives `bot`)
  if (analyser && botSpeaking) {
    analyser.getFloatTimeDomainData(anaBuf);
    let sum = 0; for (let i = 0; i < anaBuf.length; i++) sum += anaBuf[i] * anaBuf[i];
    lvl.botTarget = Math.min(1, Math.sqrt(sum / anaBuf.length) * 6);
  } else lvl.botTarget = 0;
  // the chosen style (static/styles.js) draws the visualizer from the two voice levels
  const thinking = NOVA.state === "thinking" || NOVA.state === "loading";
  if (window.NOVA_STYLES) NOVA_STYLES.draw(ctx, w, h, { t, user, bot, thinking, asleep: running && NOVA.asleep });
}
requestAnimationFrame(drawBlob);

// ---------------------------------------------------------------- subtitles
const subUser = $("user"), subBot = $("bot");
let botRaw = "", userRaw = "", fadeTimer = null;
const clean = (s) => s.replace(/<\|[a-z_]+:[a-z_]+\|>/g, "").replace(/<\|[^>]*$/, "").replace(/\((laugh|sigh|cough|clears throat)\)/g, "").replace(/\s+/g, " ").trim();
function showUser(text) { userRaw = text; subUser.textContent = text; subUser.classList.toggle("show", !!text); }
function showBot(text, cut) {
  botRaw = text; subBot.textContent = clean(text); subBot.classList.add("show"); subBot.classList.toggle("cut", !!cut);
  clearTimeout(fadeTimer);
}
function fadeBotLater(ms) { clearTimeout(fadeTimer); fadeTimer = setTimeout(() => { subBot.classList.remove("show"); subUser.classList.remove("show"); }, ms); }

// ---------------------------------------------------------------- search cards
const cards = $("cards"); const cardByTurn = {};
function esc(s) { const d = document.createElement("div"); d.textContent = s; return d.innerHTML; }
function cardSearch(m) {
  for (const t in cardByTurn) if (+t !== m.turn) dropCard(+t);
  const c = document.createElement("div"); c.className = "card";
  c.innerHTML = `<div class="head"><span class="spin"></span>Searching the web<span class="meta">…</span></div><div class="q">${esc(m.query)}</div>`;
  cards.appendChild(c); cardByTurn[m.turn] = c;
  clearTimeout(c.ttl); c.ttl = setTimeout(() => dropCard(m.turn), 40000);
}
function cardDone(m) {
  const c = cardByTurn[m.turn]; if (!c) return;
  const head = c.querySelector(".head");
  head.innerHTML = (m.n < 0 ? "Search failed" : "Web search") + `<span class="meta">${m.n < 0 ? "" : m.n + " results · "}${m.ms} ms</span>`;
  const res = (m.results || []).slice(0, 4);
  if (!res.length) c.insertAdjacentHTML("beforeend", `<div class="none">${m.n < 0 ? "The search did not answer in time." : "Nothing useful came back."}</div>`);
  for (const r of res) {
    let host = ""; try { host = new URL(r.url).host.replace(/^www\./, ""); } catch (e) {}
    c.insertAdjacentHTML("beforeend", `<div class="res"><div class="t">${esc(r.title)}</div><div class="s">${esc(r.snippet)}</div><div class="u">${esc(host)}</div></div>`);
  }
}
// tool cards: one per call (drops after 20 s) + a pinned "Memory" card with the session's notes / lists / todos / counters
const TOOL_TITLE = {claude_code: "Claude", task_status: "Task status", cancel_task: "Task cancelled", reset_chat: "Reset chat", record_note: "Note saved", list_add: "Added to list", todo_add: "To-do added", counter: "Counter",
  stopwatch: "Stopwatch", unit_convert: "Convert", calculator: "Calculator", dice_roll: "Dice", get_time: "Time"};
let toolN = 0;
function cardTool(m) {
  const c = document.createElement("div"); c.className = "card tool"; const key = "tool" + (++toolN);
  const args = Object.entries(m.args || {}).map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join(" · ");
  const r = m.result || {};
  const res = r.error ? `<div class="none">${esc(r.error)}</div>`
    : `<div class="kv">${Object.entries(r).map(([k, v]) => `<span class="k">${esc(k)}</span><span class="v">${esc(typeof v === "string" ? v : JSON.stringify(v))}</span>`).join("")}</div>`;
  c.innerHTML = `<div class="head">${esc(TOOL_TITLE[m.name] || m.name)}<span class="meta">${esc(m.name)} · ${m.ms} ms</span></div>` +
    (args ? `<div class="args">${esc(args)}</div>` : "") + res;
  cards.appendChild(c); cardByTurn[key] = c; setTimeout(() => dropCard(key), 20000);
  if (["record_note", "list_add", "todo_add", "counter"].includes(m.name)) cardMemory(m.store || {});
}
function cardMemory(st) {
  let c = $("memcard");
  if (!c) { c = document.createElement("div"); c.className = "card mem"; c.id = "memcard"; cards.prepend(c); }
  const li = (xs) => xs.map((x) => `<li>${esc(x)}</li>`).join("");
  let h = `<div class="head">Memory<span class="meta">this session</span></div>`;
  if ((st.notes || []).length) h += `<div class="sec">Notes</div><ul>${li(st.notes)}</ul>`;
  for (const [name, items] of Object.entries(st.lists || {})) h += `<div class="sec">${esc(name)}</div><ul>${li(items)}</ul>`;
  if ((st.todos || []).length) h += `<div class="sec">To-do</div><ul>${li(st.todos.map((t) => t.text + (t.due ? " (" + t.due + ")" : "")))}</ul>`;
  const cs = Object.entries(st.counters || {});
  if (cs.length) h += `<div class="sec">Counters</div><div class="kv">${cs.map(([k, v]) => `<span class="k">${esc(k)}</span><span class="v">${v}</span>`).join("")}</div>`;
  c.innerHTML = h;
}
// the coding agent (qwen brain's coding module): one pinned card with its task, what it is doing, a permission question, the outcome
const AGENT_STATE = {working: "working", done: "done", stopped: "stopped", error: "stopped with an error", exited: "not running", idle: "idle"};
function cardAgent(m) {
  let c = $("agentcard");
  if (!c) { c = document.createElement("div"); c.className = "card agent"; c.id = "agentcard"; cards.prepend(c); }
  const t = m.elapsed_s >= 60 ? `${Math.floor(m.elapsed_s / 60)}m${String(m.elapsed_s % 60).padStart(2, "0")}s` : `${m.elapsed_s}s`;
  let h = `<div class="head">${m.state === "working" ? '<span class="spin"></span>' : ""}Coding agent` +
    `<span class="meta">${esc(AGENT_STATE[m.state] || m.state)} · ${t} · ${m.tools} tool calls · <a href="#" onclick="showSplit(true);return false">open</a></span></div>`;
  if (m.task) h += `<div class="q">${esc(m.task.length > 160 ? m.task.slice(0, 159) + "…" : m.task)}</div>`;
  if (m.asks) h += `<div class="asks">Asks permission: ${esc(m.asks)}</div>`;
  const steps = (m.recent || []).slice(-5);
  if (steps.length) h += `<ul class="steps">${steps.map((x, i) => `<li${i === steps.length - 1 && m.current ? ' class="now"' : ""}>${esc(x)}</li>`).join("")}</ul>`;
  if (m.result) h += `<div class="res"><div class="s">${esc(m.result.length > 400 ? m.result.slice(0, 399) + "…" : m.result)}</div></div>`;
  c.innerHTML = h;
}
function dropCard(turn) { const c = cardByTurn[turn]; if (!c) return; delete cardByTurn[turn]; c.classList.add("gone"); setTimeout(() => c.remove(), 450); }

// ---------------------------------------------------------------- timings log (optional)
function logTurn(m) {
  const f = (v) => (v == null ? "–" : v + " ms");
  const log = $("log");
  let line = log.querySelector(`[data-turn="${m.turn}"]`);   // a turn's numbers come again when its reply ends: one line per turn
  if (!line) { line = document.createElement("div"); line.dataset.turn = m.turn; log.appendChild(line); }
  line.innerHTML = `<b>#${m.turn}</b> word end→ear ${f(m.word_end_to_ear)} · ttft ${f(m.llm_ttft)} · tts ${f(m.tts_ttfa)}` +
    (m.search ? ` · search ${f(m.search_ms)} (${m.search_n} res)` : "") + (m.cut ? ` · cut: ${m.cut}` : "");
  while (log.children.length > 6) log.firstChild.remove();
}

// ---------------------------------------------------------------- state & events
function chime(up) {                       // amd-port: wake-gate cue, quiet, straight to the speakers
  if (!playCtx) return;
  const t = playCtx.currentTime, g = playCtx.createGain();
  g.connect(playCtx.destination);
  g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(Math.max(0.0002, 0.5 * NOVA.chime), t + 0.02);
  g.gain.exponentialRampToValueAtTime(0.0001, t + 0.45);
  (up ? [660, 880] : [880, 587]).forEach((f, i) => {
    const o = playCtx.createOscillator(); o.type = "triangle"; o.frequency.value = f;
    o.connect(g); o.start(t + i * 0.14); o.stop(t + i * 0.14 + 0.26);
  });
}
function ring() {                        // amd-port: notices (a timer's end): three short beeps, repeated twice, distinct from the wake chime
  if (!playCtx) return;
  for (let rep = 0; rep < 2; rep++) for (let i = 0; i < 3; i++) {
    const t = playCtx.currentTime + rep * 1.4 + i * 0.28, g = playCtx.createGain(), o = playCtx.createOscillator();
    o.type = "square"; o.frequency.value = 1320; o.connect(g); g.connect(playCtx.destination);
    g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(Math.max(0.0002, 0.06 * NOVA.chime), t + 0.01); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
    o.start(t); o.stop(t + 0.18);
  }
}
function setWake(m) {
  const w = $("wake"), up = m.state === "awake"; w.hidden = false; NOVA.asleep = !up;
  const word = (m.name || "").replace(/^./, c => c.toUpperCase()), hint = NOVA_NAME.say(word);   // the wake word, not the assistant's name
  w.className = "pill " + (up ? "listening" : "idle");
  w.textContent = up ? "awake" : hint ? `asleep · ${hint}` : "asleep";
  w.dataset.name = m.name || w.dataset.name || "";
  if (m.why !== "start") chime(up);
}
function setState(s) { const e = $("state"); e.className = "pill " + s; e.textContent = s; NOVA.state = s; if (NOVA.onState) NOVA.onState(s); }

function onMessage(ev) {
  if (ev.data instanceof ArrayBuffer) { const dv = new DataView(ev.data); playChunk(dv.getUint16(0, true), new Int16Array(ev.data, 4)); return; }
  const m = JSON.parse(ev.data);
  if (NOVA.onEvent) NOVA.onEvent(m);   // amd-port: settings drawer
  switch (m.type) {
    case "info": if (m.code === "loading") { waking = true; setState("loading"); showBot(m.message, false); pollEngines(); } break;
    case "ready": if (waking) { waking = false; setState("listening"); showBot("", false); } break;
    case "hello": NOVA_NAME.set(m.assistant_name); break;
    case "head": lvl.head = m.p[0]; break;
    case "word": showUser(userRaw + m.raw); break;
    case "endpoint": showUser(m.text); break;
    case "backchannel": showUser(""); break;
    case "interject": ijUtts.add(m.utt); showBot(m.text, false); fadeBotLater(3000); break;
    case "reply_start": setState("thinking"); botRaw = ""; break;
    case "reply_delta": if (!botSpeaking) { botSpeaking = true; setState("speaking"); } showBot(botRaw + m.text, false); break;
    case "search": cardSearch(m); break;
    case "search_done": cardDone(m); break;
    case "tool": cardTool(m); break;
    case "agent": cardAgent(m); codingOn(); break;
    case "brain": if (m.coding) codingOn(); break;
    case "reply_end": botSpeaking = false; setState("listening"); userRaw = ""; fadeBotLater(6000); rekeyWhenIdle(); break;
    case "stop_audio": stopPlayback(); botSpeaking = false; setState("listening"); if (botRaw) showBot(botRaw, true); userRaw = ""; fadeBotLater(2500); break;
    case "wake": setWake(m); break;
    case "notice": ring(); showBot(m.text, false); fadeBotLater(6000); break;   // amd-port: a plugin's line with a result said later
    case "turn": logTurn(m); break;
    case "duck": if (outGain) outGain.gain.setTargetAtTime(m.gain, playCtx.currentTime, 0.03); break;
    case "error": failed = true; setState("error"); showBot(m.code ? m.detail : "error in " + m.where + ": " + m.detail, true); break;
    case "reset": showBot("(new chat" + (m.instructions ? ": " + m.instructions : "") + ")", false); fadeBotLater(4000); break;   // reset_chat
  }
}

// ---------------------------------------------------------------- audio (as in web/app.js)
const WORKLET = `class Cap extends AudioWorkletProcessor { process(inputs) { const ch = inputs[0][0]; if (ch) this.port.postMessage(new Float32Array(ch)); return true; } } registerProcessor('cap', Cap);`;

async function start() {
  $("go").disabled = true; failed = false; waking = false;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1, sampleRate: CAPTURE_HZ } });
  } catch (e) { setState("error"); showBot("Microphone denied: " + e.message, true); $("go").disabled = false; return; }
  playCtx = new AudioContext({ sampleRate: 24000 }); await playCtx.resume();
  analyser = playCtx.createAnalyser(); analyser.fftSize = 512; analyser.smoothingTimeConstant = 0.5; anaBuf = new Float32Array(analyser.fftSize);
  volGain = playCtx.createGain(); volGain.connect(playCtx.destination); analyser.connect(volGain); NOVA.apply();   // amd-port: settings drawer: her volume
  outGain = playCtx.createGain(); outGain.connect(analyser);      // ducking: lower our volume while the user talks over a reply
  micCtx = new AudioContext({ sampleRate: CAPTURE_HZ });
  await micCtx.audioWorklet.addModule(URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" })));

  const qs = `?barge=${$("barge").value}&search=${$("search").value}`;
  await NOVA_KEY.ready;
  rekey = false;   // this session gets the key as it is now
  const ck = NOVA_KEY.get();     // the access key, if the page has one: it is what makes the session trusted
  const wsUrl = new URL("ws" + qs + (ck ? "&ck=" + encodeURIComponent(ck) : ""), location.href); wsUrl.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(wsUrl); ws.binaryType = "arraybuffer";
  ws.onmessage = onMessage;
  ws.onclose = () => { if (running) stop(true); };
  ws.onerror = () => setState("error");
  await new Promise((r) => (ws.onopen = r));

  worklet = new AudioWorkletNode(micCtx, "cap");
  worklet.port.onmessage = (ev) => {
    const f = ev.data, src = micCtx.sampleRate === CAPTURE_HZ ? f : downsample(f, micCtx.sampleRate, CAPTURE_HZ);
    const pcm = new Int16Array(src.length); let peak = 0;
    for (let i = 0; i < src.length; i++) { pcm[i] = Math.max(-1, Math.min(1, src[i])) * 32767; peak = Math.max(peak, Math.abs(src[i])); }
    lvl.micTarget = NOVA.mute ? 0 : Math.min(1, peak * 2.5);
    // amd-port: settings drawer: mic mute keeps the frames flowing (the worklet already captures zeros): the server's turn clock runs on them
    if (ws.readyState === 1) ws.send(NOVA.mute ? new Int16Array(src.length).buffer : pcm.buffer);
  };
  micCtx.createMediaStreamSource(stream).connect(worklet);
  worklet.connect(micCtx.destination);
  running = true; lockSettings(true); NOVA.apply();
  $("go").hidden = true; $("controls").hidden = false;
  if (!failed) setState(waking ? "loading" : "listening");
}

// A key entered or forgotten changes what the session may do, and trust is set when it connects: start a new one,
// but only once the reply's audio has finished playing (reply_end only says it was synthesized), so nothing is cut off.
let rekey = false, rekeyTimer = 0;
const REKEY_RECHECK_MS = 200;
const playbackDone = () => !botSpeaking && (!playCtx || (playCtx.currentTime >= playCursor && sources.length === 0));
function rekeyWhenIdle() {
  rekeyTimer = 0;
  if (!rekey || !running) return;
  if (playbackDone()) newSession(); else if (!rekeyTimer) rekeyTimer = setTimeout(rekeyWhenIdle, REKEY_RECHECK_MS);
}
async function newSession() {
  rekey = false;
  const old = ws; old.onclose = null;   // its close must not stop the session that replaces it
  stop(); old.close();
  await start();
}
NOVA_KEY.onChange(() => { if (running) { rekey = true; rekeyWhenIdle(); } });   // not running: start() reads the key anyway

function stop(fromClose) {
  running = false; NOVA.asleep = false;
  if (ws && !fromClose && ws.readyState === 1) ws.send(JSON.stringify({ cmd: "stop" }));
  stopPlayback(); botSpeaking = false;
  if (stream) stream.getTracks().forEach((t) => t.stop());
  if (micCtx) micCtx.close();
  lvl.micTarget = 0; lvl.head = 0;
  $("controls").hidden = true; $("go").hidden = false; $("go").disabled = false; lockSettings(false);
  setState(failed ? "error" : "idle");   // a refused session keeps saying why
  pollEngines();
}

function downsample(buf, from, to) {
  const ratio = from / to, out = new Float32Array(Math.floor(buf.length / ratio));
  for (let i = 0; i < out.length; i++) out[i] = buf[Math.floor(i * ratio)];
  return out;
}
function stopPlayback() { for (const s of sources) { try { s.stop(); } catch (e) {} } sources = []; playCursor = 0; uttStart = 0; }
let dbg = { chunks: 0, samples: 0, err: "" };      // amd-port: on-page audio diagnostics
function showAudioDbg() {
  let e = $("audiodbg"); if (!e) { e = document.createElement("div"); e.id = "audiodbg";
    e.style.cssText = "position:fixed;left:8px;bottom:8px;font:12px monospace;opacity:.75;z-index:99"; document.body.appendChild(e); }
  e.hidden = !$("showlog").checked;                 // a diagnostic: with the turn timings, never left on the stage
  e.textContent = `audio: ${dbg.chunks} chunks, ${(dbg.samples / 24000).toFixed(1)} s | ctx ${playCtx ? playCtx.state + " " + playCtx.sampleRate + " Hz" : "none"}`
    + ` | gain ${outGain ? outGain.gain.value.toFixed(2) : "-"} | queued ${sources.length}` + (dbg.err ? " | ERR " + dbg.err : "");
}
setInterval(showAudioDbg, 500);
window.addEventListener("error", (ev) => { dbg.err = String(ev.message).slice(0, 80); });
function playChunk(utt, pcm) {
  dbg.chunks++; dbg.samples += pcm.length;
  if (playCtx && playCtx.state !== "running") playCtx.resume();
  if (utt !== uttId) {                 // a new utt cuts the old one, unless the old one was an interjection: queue after it
    if (ijUtts.has(uttId)) uttStart = 0; else stopPlayback();
    uttId = utt;
  }
  const buf = playCtx.createBuffer(1, pcm.length, playCtx.sampleRate), ch = buf.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768;
  const src = playCtx.createBufferSource(); src.buffer = buf; src.connect(outGain || analyser);
  const now = playCtx.currentTime;
  if (playCursor < now) playCursor = now + 0.008;
  if (uttStart === 0) { uttStart = playCursor; ws.send(JSON.stringify({ cmd: "play_start", utt: utt, delay_ms: (playCursor - now) * 1000 })); }
  src.start(playCursor); playCursor += pcm.length / playCtx.sampleRate;
  sources.push(src); src.onended = () => { sources = sources.filter((s) => s !== src); };
}

$("go").onclick = start;
$("stop").onclick = () => stop(false);
// Space cuts the reply (the page has no Interrupt button: the key is the shortcut)
document.addEventListener("keydown", (e) => {
  if (e.code === "Space" && running && !["SELECT", "INPUT", "BUTTON", "TEXTAREA"].includes(document.activeElement.tagName)) {
    e.preventDefault();
    if (ws && ws.readyState === 1) ws.send(JSON.stringify({ cmd: "interrupt" }));
  }
});

// ---------------------------------------------------------------- engines dropdown
const WHY = { manual: "Offloaded on request. It stays that way until you press Load.", idle: "Offloaded after no session. Starting a session loads it again.", memory: "Offloaded because memory ran short. Starting a session loads it again if it fits." };
const engPanel = $("engPanel"), engChip = $("engines");
let engTimer = null;
engChip.onclick = (e) => { e.stopPropagation(); const open = engPanel.hidden; closeMenus(); engPanel.hidden = !open; engChip.setAttribute("aria-expanded", open); if (open) pollEngines(); };
engPanel.onclick = (e) => e.stopPropagation();
const gib = (x) => x.toFixed(1);
const gibTotal = (x) => (Number.isInteger(x) ? String(x) : x.toFixed(1));   // a whole total says 16, not 16.0
const minutes = (s) => s >= 90 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`;

function showEngines(s) {
  engChip.hidden = false;
  $("engLed").className = "led " + s.state;
  $("engState").textContent = s.state;
  $("engWhy").hidden = !(s.state === "stopped" && WHY[s.reason]); $("engWhy").textContent = WHY[s.reason] || "";
  const rows = $("engRows"); rows.replaceChildren();
  for (const [name, e] of Object.entries(s.engines)) {
    const row = document.createElement("div"); row.className = "eng";
    const cell = (cls, text) => { const c = document.createElement("span"); c.className = cls; c.textContent = text; c.title = text; row.appendChild(c); };
    cell("name", name); cell("st " + e.state, e.state); cell("mem", e.memory_gib != null ? gib(e.memory_gib) + " GB" : "");
    cell("on-gpu", e.gpu || "");   // the card it runs on
    rows.appendChild(row);
  }
  const notes = [], cards = (s.gpus || []).filter((c) => c.total_gb);
  // every card's own free memory; the machine's figure (the main card) only for a server that does not list them
  if (cards.length) notes.push(cards.map((c) => `${c.name}: ${gib(c.total_gb - c.used_gb)} of ${gibTotal(c.total_gb)} GB free.`).join(" ") + ` The stack peaks at ${gib(s.peak_gib)} GB.`);
  else if (s.machine) notes.push(`${gib(s.machine.free_gib)} of ${Math.round(s.machine.total_gib)} GB free. The stack peaks at ${gib(s.peak_gib)} GB.`);
  if (s.idle_in_s != null) notes.push(`Unloads in ${minutes(s.idle_in_s)} if no session opens.`);
  else if (s.state === "ready" && s.sessions) notes.push(`${s.sessions} session${s.sessions === 1 ? "" : "s"} open.`);
  else if (s.state === "ready" && !s.idle_offload_s) notes.push("Stays loaded.");
  $("engNote").textContent = notes.join(" ");
  $("engWarn").hidden = !s.warning; $("engWarn").textContent = s.warning || "";
  $("engErr").hidden = !s.error; $("engErr").textContent = s.error || "";
  const busy = s.state === "loading" || s.state === "unloading";
  $("engLoad").hidden = s.state === "ready"; $("engLoad").disabled = busy;
  $("engOffload").hidden = s.state === "stopped"; $("engOffload").disabled = busy;
  NOVA.engines = s; if (NOVA.onEngines) NOVA.onEngines(s);   // the drawer's card rows show each engine's memory
}

async function pollEngines() {
  clearTimeout(engTimer);
  if (!document.hidden || !engPanel.hidden) {
    try {
      const r = await fetch("v1/control/status" + (engPanel.hidden && !NOVA.wantMemory ? "" : "?memory=1"));
      if (r.status === 200) showEngines(await r.json());
      else if (r.status !== 502 && r.status !== 503 || (await r.json()).error?.code === "no_host") { engChip.hidden = true; return; }   // nothing to control from here
    } catch (e) { /* the server is restarting: keep what's shown, try again */ }
  }
  engTimer = setTimeout(pollEngines, 4000);
}

async function engineAction(path, askFirst) {
  const post = (force) => fetch("v1/control/" + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ force }) });
  let r = await post(false);
  if (r.status === 409) {
    const err = (await r.json()).error;
    if (askFirst[err.code] && confirm(`${err.message}\n\n${askFirst[err.code]}`)) r = await post(true);
    else if (!askFirst[err.code]) { $("engErr").hidden = false; $("engErr").textContent = err.message; }
  }
  pollEngines();
}
$("engLoad").onclick = () => { $("engLoad").disabled = true; engineAction("load", { not_enough_memory: "Load anyway?" }); };
$("engOffload").onclick = () => { $("engOffload").disabled = true; engineAction("offload", { session_active: "End the session and offload?" }); };
NOVA.pollEngines = pollEngines;
pollEngines();

// ?demo=1: a static preview of the running state (subtitles + a search card + a moving blob), no microphone needed
if (new URLSearchParams(location.search).get("demo") === "1") {
  if (new URLSearchParams(location.search).get("engines") === "1") engPanel.hidden = false;
  $("go").hidden = true; $("controls").hidden = false; setState("speaking");
  showUser("What's the weather like in Berlin right now?");
  cardSearch({ turn: 1, query: "current weather in Berlin" });
  cardDone({ turn: 1, n: 5, ms: 379, results: [
    { title: "Berlin, Berlin, Germany Weather Forecast - AccuWeather", snippet: "Today. 9/19. 70° 59°. Breezy this morning. Night: Partly to mostly cloudy.", url: "https://www.accuweather.com/en/de/berlin/10178/weather-forecast/178087" },
    { title: "Berlin - BBC Weather", snippet: "Light rain and a gentle breeze. Sunny intervals and a moderate breeze later in the week.", url: "https://www.bbc.com/weather/2950159" },
    { title: "Weather Forecast and Conditions for Berlin, Germany - The Weather Channel", snippet: "Today's Outlook · 1 pm 65° · 2 pm 66° · Partly cloudy with a light breeze.", url: "https://weather.com/weather/today/l/Berlin" }] });
  showBot("One sec, looking that up, Right now, it is around sixty-five degrees and partly cloudy in Berlin. It feels like about sixty-six degrees with a light breeze.", false);
  let ph = 0; setInterval(() => { ph += 0.09; lvl.micTarget = Math.max(0, 0.45 * Math.sin(ph) + 0.2 * Math.sin(ph * 3.1)); lvl.head = 0.8; }, 40);
}

// ---------------------------------------------------------------- split view: the coding agent's page on the right
const pane = $("agentPane"), divider = $("divider"), agentBtn = $("agentLink");
function showSplit(open) {
  if (open && !pane.firstChild) {                       // the frame loads once and stays: its socket keeps the feed
    const f = document.createElement("iframe"); f.src = "agent/?embed=1"; f.title = "Coding agent"; pane.appendChild(f);
  }
  pane.hidden = divider.hidden = !open;
  document.body.classList.toggle("split-open", open);
  agentBtn.classList.toggle("on", open);
  localStorage.setItem("speakrail.split", open ? "1" : "0");
}
function codingOn() {
  if (!agentBtn.hidden) return;
  agentBtn.hidden = false;
  showSplit(localStorage.getItem("speakrail.split") !== "0");   // open by default once the coding module is there
}
agentBtn.onclick = () => showSplit(pane.hidden);
const savedW = localStorage.getItem("speakrail.splitW");
if (savedW) document.documentElement.style.setProperty("--agent-w", savedW);
divider.onpointerdown = (e) => {
  e.preventDefault(); divider.setPointerCapture(e.pointerId);
  divider.classList.add("drag"); document.querySelector(".split").classList.add("dragging");
  const move = (ev) => {
    const w = Math.max(340, Math.min(window.innerWidth * 0.75, window.innerWidth - ev.clientX)) + "px";
    document.documentElement.style.setProperty("--agent-w", w);
  };
  const up = () => {
    divider.removeEventListener("pointermove", move); divider.removeEventListener("pointerup", up);
    divider.classList.remove("drag"); document.querySelector(".split").classList.remove("dragging");
    localStorage.setItem("speakrail.splitW", getComputedStyle(document.documentElement).getPropertyValue("--agent-w").trim());
  };
  divider.addEventListener("pointermove", move); divider.addEventListener("pointerup", up);
};
fetch("agent/info").then((r) => r.json()).then((j) => { if (j.coding) codingOn(); }).catch(() => {});
