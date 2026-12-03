/* Nova page styles: the look of the voice page. A style is a header logo, a visualizer drawn behind the subtitles, and a
 * dark and a light palette. The choice is saved per browser, so a wall tablet and a phone can differ.
 * Loaded in <head> so the colours are set before first paint; live.js calls NOVA_STYLES.draw() once per frame. */
(() => {
  "use strict";
  const DEFAULT_NAME = "";                                                // no wordmark until rename(): the name comes from the server; a style sets only how it is lettered
  const DEFAULT_STYLE = "constellation", DEFAULT_MODE = "dark";         // the mode follows the system when it states one
  const KEY_STYLE = "speakrail.style", KEY_MODE = "speakrail.mode";   // the prefix the page's other saved options use
  const MODES = { dark: "Dark", light: "Light" };
  const KRIPA = "'Kripa',system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif";   // single quotes: these go inside style attributes
  const SERIF = "'Iowan Old Style','Palatino Linotype',Palatino,Georgia,serif";
  const MONO = "'Lilex',ui-monospace,Menlo,monospace";

  // ---------------------------------------------------------------- small maths
  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const rgba = (hex, a) => `rgba(${rgb(hex).join(",")},${a})`;
  const mix = (from, to, k, a) => {
    const x = rgb(from), y = rgb(to);
    return `rgba(${x.map((v, i) => Math.round(v + (y[i] - v) * k)).join(",")},${a})`;
  };
  const luminance = (hex) => {
    const [r, g, b] = rgb(hex).map((v) => (v / 255 <= 0.03928 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const contrast = (a, b) => { const x = luminance(a), y = luminance(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const hash = (n) => { const s = Math.sin(n * 127.1) * 43758.5453; return s - Math.floor(s); };
  const noise = (x) => { const i = Math.floor(x), f = x - i, u = f * f * (3 - 2 * f); return hash(i) * (1 - u) + hash(i + 1) * u; };

  // ---------------------------------------------------------------- visualizers
  // draw(ctx, w, h, v, c, mem): v = { t seconds, user, bot, e = the louder of the two, who (0 user .. 1 assistant),
  // think, sleep, all 0..1 and smoothed; bands; light = light mode; dt = seconds since the last drawn frame;
  // still = the reader asked for reduced motion, so t and dt stay 0 and the levels are 0: draw the resting picture and
  // show the state by colour }; c = the palette; mem = this style's scratch state (set mem.moving while still settling).

  // The page measures loudness, not a spectrum (the microphone side has none), so the styles that draw bars get
  // bands shaped from the level: two drifting peaks, like the formants of a voice. They follow loudness and rhythm,
  // not pitch.
  const BANDS = 32;
  function shapeBands(bands, e, t) {                                     // returns the tallest band
    let tallest = 0;
    const low = 3 + 4 * noise(t * 2), high = 12 + 7 * noise(t * 1.3 + 9);
    for (let i = 0; i < BANDS; i++) {
      const shape = Math.exp(-(((i - low) / 2.4) ** 2)) + 0.7 * Math.exp(-(((i - high) / 3.2) ** 2)) + 0.12;
      const target = clamp(e * shape * (0.5 + 0.9 * noise(t * 14 + i * 7.3)), 0, 1);
      bands[i] += (target - bands[i]) * (target > bands[i] ? 0.5 : 0.12);   // fast attack, slow release
      tallest = Math.max(tallest, bands[i]);
    }
    return tallest;
  }

  // Redraws per second while nothing is happening, awake and asleep. The page is often left open all day on a wall
  // tablet, so the display's own rate is kept for a conversation. 0 = the resting picture does not move: draw it once.
  const IDLE_FPS = 20, ASLEEP_FPS = 10;
  const HEAVY_IDLE_FPS = 10, HEAVY_ASLEEP_FPS = 8;   // for the styles that cost the most per frame
  const AMBIENT_FPS = 30;                // sound while asleep is a radio or an appliance, not a conversation

  const SPHERE_POINTS = 260;
  const SPHERE_LINKS = [8, 13];          // Fibonacci offsets: on a Fibonacci sphere these index steps are near neighbours
  const SPHERE_STAR_EVERY = 11;          // every n-th point is drawn larger, in the second colour
  const SPHERE_TILT = 0.35;              // radians; tips the axis toward the viewer so the rotation reads
  const SPHERE_RADIUS = 0.17;            // of the smaller canvas side
  const SPHERE_TURN = 0.24;              // radians per second at rest
  const SPHERE_ASLEEP = 0.55;            // how much of its radius it loses asleep
  const SPHERE_SPRING = [0.1, 0.8];      // pull toward the target radius, and how much speed survives a frame
  const SPHERE_FAR = 0.45;               // links deeper than this are skipped: far-side links would clutter the near ones
  const SPHERE_DEPTH_BANDS = 6;          // one path per band of depth, not one per line: hundreds of strokes a frame load a wall tablet
  function drawSphere(ctx, w, h, v, c, mem) {
    const N = SPHERE_POINTS, side = Math.min(w, h);
    if (!mem.pts) {
      const golden = Math.PI * (3 - Math.sqrt(5));
      mem.pts = [];
      for (let i = 0; i < N; i++) {
        const y = 1 - (i + 0.5) / N * 2, r = Math.sqrt(1 - y * y);
        mem.pts.push([Math.cos(golden * i) * r, y, Math.sin(golden * i) * r]);
      }
      mem.xyd = new Float32Array(N * 3);   // projected x, y and depth (1 = nearest)
      mem.r = 0; mem.vel = 0; mem.rot = 0;
    }
    // a spring rather than a lerp, so waking overshoots and settles like a small nova
    const target = side * SPHERE_RADIUS * (1 - SPHERE_ASLEEP * v.sleep) * (1 + v.e * 0.12 - v.think * 0.12);
    if (v.still) { mem.r = target; mem.vel = 0; }
    else { mem.vel = (mem.vel + (target - mem.r) * SPHERE_SPRING[0]) * SPHERE_SPRING[1]; mem.r += mem.vel; }
    mem.moving = Math.abs(mem.vel) > 0.05 || Math.abs(target - mem.r) > 0.5;
    mem.rot += SPHERE_TURN * v.dt * (1 + v.think * 5 + v.e * 1.5);
    const cx = w / 2, cy = h / 2, cr = Math.cos(mem.rot), sr = Math.sin(mem.rot), ct = Math.cos(SPHERE_TILT), st = Math.sin(SPHERE_TILT);
    for (let i = 0; i < N; i++) {
      const p = mem.pts[i];
      const swell = 1 + v.e * (0.05 + 0.22 * noise(v.t * 7 - p[1] * 4)) + 0.02 * Math.sin(v.t * 1.3 + i);   // a ripple running pole to pole
      const x = p[0] * cr + p[2] * sr, z0 = -p[0] * sr + p[2] * cr, y = p[1] * ct - z0 * st, z = p[1] * st + z0 * ct;
      const persp = 1 / (1 - z * 0.28);
      mem.xyd[i * 3] = cx + x * mem.r * swell * persp; mem.xyd[i * 3 + 1] = cy + y * mem.r * swell * persp; mem.xyd[i * 3 + 2] = (z + 1) / 2;
    }
    const awake = 1 - 0.5 * v.sleep, P = mem.xyd, B = SPHERE_DEPTH_BANDS;
    const bandOf = (depth) => Math.min(B - 1, Math.floor(depth * B));
    const dot = clamp(side / 420, 0.65, 1.7);
    ctx.lineWidth = 1;
    for (let band = 0; band < B; band++) {
      const depth = (band + 0.5) / B;
      ctx.beginPath();
      for (const step of SPHERE_LINKS) {
        for (let i = 0; i + step < N; i++) {
          const j = i + step, nearer = Math.min(P[i * 3 + 2], P[j * 3 + 2]);
          if (nearer < SPHERE_FAR || bandOf(nearer) !== band) continue;
          ctx.moveTo(P[i * 3], P[i * 3 + 1]); ctx.lineTo(P[j * 3], P[j * 3 + 1]);
        }
      }
      ctx.strokeStyle = mix(c.fg, c.accent, v.who, (0.06 + v.e * 0.25) * depth); ctx.stroke();
      for (const star of [false, true]) {
        ctx.beginPath();
        for (let i = 0; i < N; i++) {
          if ((i % SPHERE_STAR_EVERY === 0) !== star || bandOf(P[i * 3 + 2]) !== band) continue;
          const r = (star ? 1.6 : 0.9) * dot * (0.7 + 1.1 * P[i * 3 + 2]);
          ctx.moveTo(P[i * 3] + r, P[i * 3 + 1]); ctx.arc(P[i * 3], P[i * 3 + 1], r, 0, Math.PI * 2);
        }
        ctx.fillStyle = star ? rgba(c.second, (0.35 + 0.65 * depth) * awake) : mix(c.fg, c.accent, v.who, (0.2 + 0.8 * depth) * awake);
        ctx.fill();
      }
    }
  }

  const TRACE_RATE = 60;                 // samples per second, whatever the display's frame rate
  const TRACE_STEP = 2;                  // px of paper per sample
  const TRACE_PEN_X = 0.72;              // the pen sits this far across; the paper to its right is still blank
  const TRACE_TICK = 48;                 // px between the time ticks on the baseline
  const TRACE_MAX_CATCHUP = 12;          // samples added after a stalled frame (hidden tab), so it never floods
  function drawTrace(ctx, w, h, v, c, mem) {
    const cy = h / 2, penX = Math.round(w * TRACE_PEN_X), keep = Math.floor(penX / TRACE_STEP) + 2;
    const swing = Math.min(h * 0.2, 150);
    if (!mem.samples) { mem.samples = []; mem.last = v.t; }
    const due = v.still ? 0 : clamp(Math.round((v.t - mem.last) * TRACE_RATE), 0, TRACE_MAX_CATCHUP);   // still: the paper stops
    if (due) mem.last = v.t;
    for (let k = due - 1; k >= 0; k--) {
      const t = v.t - k / TRACE_RATE;
      const y = v.e * Math.sin(t * 40 + 3 * noise(t * 5)) * (0.5 + 0.5 * noise(t * 9)) + v.think * 0.12 * Math.sin(t * 10);
      mem.samples.push([y, v.who > 0.5]);
    }
    if (mem.samples.length > keep) mem.samples.splice(0, mem.samples.length - keep);

    ctx.strokeStyle = rgba(c.faint, 0.6); ctx.lineWidth = 1;
    ctx.setLineDash([2, 5]); ctx.beginPath(); ctx.moveTo(0, cy + 0.5); ctx.lineTo(w, cy + 0.5); ctx.stroke(); ctx.setLineDash([]);
    ctx.beginPath();
    for (let x = penX - (v.t * TRACE_RATE * TRACE_STEP) % TRACE_TICK; x > 0; x -= TRACE_TICK) { ctx.moveTo(x, cy - 4); ctx.lineTo(x, cy + 4); }
    ctx.stroke();

    const S = mem.samples, n = S.length, awake = 1 - 0.5 * v.sleep;
    const X = (i) => penX - (n - 1 - i) * TRACE_STEP, Y = (i) => cy - S[i][0] * swing;
    ctx.lineWidth = clamp(Math.min(w, h) / 300, 1.3, 2.4); ctx.lineJoin = "round"; ctx.lineCap = "round";
    for (let i = 0; i < n - 1;) {                                       // one stroke per run of the same speaker
      const assistant = S[i][1];
      ctx.beginPath(); ctx.moveTo(X(i), Y(i));
      while (i < n - 1 && S[i][1] === assistant) { i++; ctx.lineTo(X(i), Y(i)); }
      ctx.strokeStyle = rgba(assistant ? c.accent : c.fg, awake); ctx.stroke();
    }
    ctx.fillStyle = mix(c.fg, c.accent, v.who, 1 - 0.5 * v.sleep * (0.5 + 0.5 * Math.sin(v.t * 2)));
    ctx.beginPath(); ctx.arc(penX, n ? Y(n - 1) : cy, ctx.lineWidth * 1.9, 0, Math.PI * 2); ctx.fill();
  }

  const BLOB_POINTS = 160;
  const BLOB_RADIUS = 0.17;              // of the smaller canvas side
  function drawBlob(ctx, w, h, v, c) {
    const cx = w / 2, cy = h / 2, s = v.t * (1 + v.think * 2.5), N = BLOB_POINTS;
    const R = Math.min(w, h) * BLOB_RADIUS * (1 - 0.4 * v.sleep) * (1 + 0.02 * Math.sin(v.t * 0.7)) * (1 + v.user * 0.28 + v.bot * 0.14);
    const wander = 0.035 + v.user * 0.22 + v.bot * 0.08 + v.think * 0.07;   // how far the surface strays from a circle
    const pts = [];
    for (let i = 0; i < N; i++) {
      const a = i / N * Math.PI * 2;
      const n = 0.5 * Math.sin(3 * a + s * 1.1) + 0.3 * Math.sin(5 * a - s * 0.8 + 1) + 0.2 * Math.sin(7 * a + s * 1.7 + 2)
        + v.user * 0.35 * Math.sin(11 * a - s * 6);                      // a fine ripple only while the user talks
      const r = R * (1 + wander * n);
      pts.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]);
    }
    const path = new Path2D();
    for (let i = 0; i <= N; i++) {
      const p = pts[i % N], q = pts[(i + 1) % N], mx = (p[0] + q[0]) / 2, my = (p[1] + q[1]) / 2;
      if (i === 0) path.moveTo(mx, my); else path.quadraticCurveTo(p[0], p[1], mx, my);
    }
    path.closePath();
    const awake = 1 - 0.55 * v.sleep, body = v.light ? c.accent : c.fg;   // a near-black body is too heavy on a light page
    const halo = ctx.createRadialGradient(cx, cy, R * 0.6, cx, cy, R * 2.2);
    halo.addColorStop(0, rgba(c.accent, (0.08 + v.e * 0.24) * awake)); halo.addColorStop(1, rgba(c.accent, 0));
    ctx.fillStyle = halo; ctx.fillRect(0, 0, w, h);
    const fill = ctx.createRadialGradient(cx - R * 0.15, cy - R * 0.2, R * 0.1, cx, cy, R * 1.15);
    fill.addColorStop(0, rgba(body, 0.82 * awake)); fill.addColorStop(0.7, rgba(body, 0.48 * awake)); fill.addColorStop(1, rgba(body, 0.06));
    ctx.fillStyle = fill; ctx.fill(path);
    if (v.bot > 0.02) {                                                  // the assistant's voice: a membrane outside the body
      ctx.beginPath();
      for (let i = 0; i <= N; i++) {
        const a = i / N * Math.PI * 2, r = R * (1.12 + v.bot * 0.22 + 0.04 * Math.sin(9 * a + s * 5));
        if (i) ctx.lineTo(cx + r * Math.cos(a), cy + r * Math.sin(a)); else ctx.moveTo(cx + r * Math.cos(a), cy + r * Math.sin(a));
      }
      ctx.strokeStyle = rgba(c.accent, 0.25 + v.bot * 0.6); ctx.lineWidth = 1.5; ctx.stroke();
    }
  }

  const BURST_RAYS = 96;
  const BURST_CORE = 0.09;               // ring radius, of the smaller canvas side
  const BURST_REACH = 0.15;              // longest ray, of the smaller canvas side; together they stay clear of the subtitles
  function drawBurst(ctx, w, h, v, c) {
    const cx = w / 2, cy = h / 2, side = Math.min(w, h), N = BURST_RAYS;
    const ring = side * BURST_CORE * (1 - 0.35 * v.sleep), reach = side * BURST_REACH, sweep = v.t * 4, awake = 1 - 0.6 * v.sleep;
    ctx.lineCap = "round"; ctx.lineWidth = Math.max(1.4, 2 * Math.PI * ring / N * 0.5);
    for (let i = 0; i < N; i++) {
      const a = i / N * Math.PI * 2 - Math.PI / 2, half = i < N / 2 ? i : N - i;   // mirrored left and right
      const band = v.bands[Math.floor(half / (N / 2) * (BANDS - 1))];
      const off = Math.abs(((a - sweep) % (Math.PI * 2) + Math.PI * 3) % (Math.PI * 2) - Math.PI);
      const pulse = v.think * Math.exp(-off * off / 0.12);                // while thinking, one bump circles the ring
      const len = (2 + 2.5 * noise(v.t * 1.4 + i * 3.7)) * (1 - 0.8 * v.sleep) + band * reach + pulse * reach * 0.42;
      const co = Math.cos(a), si = Math.sin(a);
      ctx.strokeStyle = mix(c.fg, c.accent, v.who, (0.4 + 0.6 * Math.min(1, band * 1.6 + pulse)) * awake);
      ctx.beginPath(); ctx.moveTo(cx + co * ring, cy + si * ring); ctx.lineTo(cx + co * (ring + len), cy + si * (ring + len)); ctx.stroke();
    }
    const core = ring * 0.3 * (1 + v.e * 0.5);
    const glow = ctx.createRadialGradient(cx, cy, 0, cx, cy, core * 3.2);
    glow.addColorStop(0, rgba(c.second, 0.55 * (1 - 0.7 * v.sleep))); glow.addColorStop(1, rgba(c.second, 0));
    ctx.fillStyle = glow; ctx.fillRect(cx - core * 4, cy - core * 4, core * 8, core * 8);
    ctx.fillStyle = rgba(c.second, awake); ctx.beginPath(); ctx.arc(cx, cy, core, 0, Math.PI * 2); ctx.fill();
  }

  const MATRIX_COLS = 61, MATRIX_ROWS = 13;   // both odd, so there is a centre column and a baseline row
  const MATRIX_WIDTH = 0.7;              // of the canvas width
  const MATRIX_CELL = [4, 14];           // px, smallest (a 360 px phone still fits the panel) and largest
  const MATRIX_DOT = 0.56;               // lit square, as a share of its cell
  const MATRIX_LIT = 0.04;               // a band under this lights nothing
  const MATRIX_STEPS = 4;                // brightness steps of the thinking scan line and of the sleeping shimmer
  // Each square is one of a few kinds, and each kind is one colour: unlit, lit, the baseline at one of the shimmer
  // steps, the scan line at one of its steps (full on the baseline row, half on the rows beside it). The panel is
  // then one path per kind, not a fill and a colour string per square.
  const MATRIX_UNLIT = 0, MATRIX_ON = 1, MATRIX_BASE = 2, MATRIX_SCAN = MATRIX_BASE + MATRIX_STEPS;
  const MATRIX_KINDS = MATRIX_SCAN + 2 * MATRIX_STEPS;
  function drawMatrix(ctx, w, h, v, c, mem) {
    const S = MATRIX_STEPS, cell = clamp(w * MATRIX_WIDTH / MATRIX_COLS, MATRIX_CELL[0], MATRIX_CELL[1]), dot = cell * MATRIX_DOT;
    const ox = (w - MATRIX_COLS * cell) / 2 + (cell - dot) / 2, oy = (h - MATRIX_ROWS * cell) / 2 + (cell - dot) / 2;
    const midCol = (MATRIX_COLS - 1) / 2, midRow = (MATRIX_ROWS - 1) / 2, scan = (v.t * 0.9 % 1) * MATRIX_COLS;
    if (!mem.kinds) mem.kinds = new Uint8Array(MATRIX_COLS * MATRIX_ROWS);
    for (let x = 0; x < MATRIX_COLS; x++) {
      const edge = Math.abs(x - midCol) / midCol, band = v.bands[Math.floor(edge * (BANDS - 1))] * (1 - edge * 0.35);
      const height = band > MATRIX_LIT ? Math.round(band * midRow * 1.5) : -1, gap = Math.abs(x - scan);
      const pulse = Math.ceil(v.think * Math.exp(-gap * gap / 6) * S - 0.3);          // 0 = no scan light on this column
      const shimmer = Math.round((0.5 + 0.5 * Math.sin(x * 0.5 - v.t * 1.5)) * (S - 1));
      for (let y = 0; y < MATRIX_ROWS; y++) {
        const off = Math.abs(y - midRow);
        mem.kinds[x * MATRIX_ROWS + y] = off <= height ? MATRIX_ON
          : off <= 1 && pulse > 0 ? MATRIX_SCAN + (off ? S : 0) + pulse - 1
          : off === 0 ? MATRIX_BASE + shimmer : MATRIX_UNLIT;
      }
    }
    for (let kind = 0; kind < MATRIX_KINDS; kind++) {
      let any = false;
      ctx.beginPath();
      for (let i = 0; i < mem.kinds.length; i++) {
        if (mem.kinds[i] !== kind) continue;
        any = true; ctx.rect(ox + Math.floor(i / MATRIX_ROWS) * cell, oy + (i % MATRIX_ROWS) * cell, dot, dot);
      }
      if (!any) continue;
      const step = kind >= MATRIX_SCAN ? (kind - MATRIX_SCAN) % S + 1 : kind - MATRIX_BASE;
      ctx.fillStyle = kind === MATRIX_UNLIT ? rgba(c.faint, 0.22 * (1 - v.sleep))
        : kind === MATRIX_ON ? mix(c.fg, c.accent, v.who, 1)
        : kind < MATRIX_SCAN ? rgba(c.fg, 0.3 - 0.18 * v.sleep * step / (S - 1))
        : rgba(c.second, step / S * (kind >= MATRIX_SCAN + S ? 0.5 : 1));
      ctx.fill();
    }
  }

  const RIBBON_STEP = 4;                 // px between curve points
  function drawRibbon(ctx, w, h, v, c) {
    const cy = h / 2, swing = Math.min(h * 0.22, 160), awake = 1 - 0.6 * v.sleep, bump = Math.sin(v.t * 2.4) * 0.7;
    ctx.globalCompositeOperation = v.light ? "multiply" : "screen";      // overlaps deepen on paper and brighten on dark
    const plain = v.light ? c.faint : c.fg;                              // the user's voice; the ink colour would turn to mud when multiplied
    [c.accent, c.second, c.third].forEach((colour, layer) => {
      const waves = 1.6 + layer * 0.9, speed = 1.3 + layer * 0.6, phase = layer * 2.1, half = [];
      const amp = swing * (0.03 * (1 - v.sleep) + v.e * (0.55 + 0.6 * v.bands[3 + layer * 5]));
      for (let x = 0; x <= w; x += RIBBON_STEP) {
        const u = x / w * 2 - 1, taper = Math.pow(Math.max(0, 1 - u * u), 2.2);
        const here = amp + swing * 0.3 * v.think * Math.exp(-((u - bump) ** 2) / 0.03);   // thinking: a bump slides along
        half.push(taper * here * Math.abs(Math.sin(u * Math.PI * waves + v.t * speed + phase) * (0.6 + 0.4 * Math.sin(u * 2.3 - v.t * 0.7 + phase))) + 0.6);
      }
      ctx.beginPath();
      half.forEach((y, i) => { if (i) ctx.lineTo(i * RIBBON_STEP, cy - y); else ctx.moveTo(0, cy - y); });
      for (let i = half.length - 1; i >= 0; i--) ctx.lineTo(i * RIBBON_STEP, cy + half[i]);
      ctx.closePath();
      ctx.fillStyle = mix(plain, colour, 0.25 + 0.75 * v.who, (v.light ? 0.45 : 0.55) * awake); ctx.fill();
    });
    ctx.globalCompositeOperation = "source-over";
    ctx.fillStyle = rgba(c.fg, 0.5 * awake); ctx.fillRect(w * 0.06, cy - 0.5, w * 0.88, 1);
  }

  // ---------------------------------------------------------------- styles
  const BURST_MARK_RAYS = [20, 9, 14, 7, 17, 10, 12, 6, 19, 8, 13, 7, 16, 11, 12, 6, 18, 9, 14, 8];   // ray lengths, clockwise from the top
  function burstMark(c) {
    const rays = BURST_MARK_RAYS.map((len, i) => {
      const a = i / BURST_MARK_RAYS.length * Math.PI * 2 - Math.PI / 2, co = Math.cos(a), si = Math.sin(a), at = (r) => (32 + r).toFixed(1);
      return `<line x1="${at(co * 10)}" y1="${at(si * 10)}" x2="${at(co * (10 + len))}" y2="${at(si * (10 + len))}"/>`;
    }).join("");
    return `<g stroke="${c.accent}" stroke-width="3" stroke-linecap="round">${rays}</g><circle cx="32" cy="32" r="4.5" fill="${c.second}"/>`;
  }
  const MATRIX_MARK_LEVELS = [2, 4, 5, 3, 1];                            // squares lit per column, from the bottom
  function matrixMark(c, initial) {                                      // on a 5 x 5 grid: an N, or a level meter
    let cells = "";
    for (let row = 0; row < 5; row++) {
      for (let col = 0; col < 5; col++) {
        const on = initial === "N" ? col === 0 || col === 4 || row === col : row >= 5 - MATRIX_MARK_LEVELS[col];
        cells += `<rect x="${4 + col * 12}" y="${4 + row * 12}" width="8" height="8" rx="2" fill="${on ? c.accent : c.fg}"${on ? "" : ' opacity=".18"'}/>`;
      }
    }
    return cells;
  }
  function starsMark(c, initial) {                                       // three linked stars and a nova: an N, or a rising line
    const stars = initial === "N" ? [[14, 50, 3.8], [14, 16, 3], [50, 50, 3.4]] : [[10, 50, 3.8], [24, 26, 3], [40, 40, 3.4]];
    const line = stars.map((p) => p[0] + " " + p[1]).join("L") + "L50 14";
    return `<path d="M${line}" fill="none" stroke="${c.fg}" stroke-width="2" stroke-linejoin="round" opacity=".6"/>`
      + stars.map(([x, y, r]) => `<circle cx="${x}" cy="${y}" r="${r}" fill="${c.fg}"/>`).join("")
      + `<path fill="${c.accent}" d="M50 2C51 10 54 13 62 14 54 15 51 18 50 26 49 18 46 15 38 14 46 13 49 10 50 2Z"/>`;
  }
  function ribbonMark(c, initial) {                                      // one gradient stroke: an N, or a wave
    const stroke = initial === "N" ? "M12 52V24C12 9 27 9 30 24L34 40C37 55 52 55 52 40V12" : "M8 36C14 10 26 10 32 32S50 54 56 28";
    return `<defs><linearGradient id="novaRibbon" x1="0" y1="1" x2="1" y2="0"><stop offset="0" stop-color="${c.accent}"/>`
      + `<stop offset=".55" stop-color="${c.second}"/><stop offset="1" stop-color="${c.third}"/></linearGradient></defs>`
      + `<path d="${stroke}" fill="none" stroke="url(#novaRibbon)" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>`;
  }

  // mark(c, initial): the logo's shapes inside a 64 x 64 box. Three marks draw an N when the name starts with one and
  // a shape without a letter for any other name. wordmark: the lettering only; the wide letter-spacing of two styles
  // suits Latin capitals and would break the joins of a cursive script.
  // idle: redraws per second with nothing happening, [awake, asleep]. Colours are written in, not inherited, so the same shapes serve
  // as the header logo and as the browser-tab icon.
  const STYLES = {
    constellation: {
      name: "Constellation", font: KRIPA, wordmark: "font-weight:300;letter-spacing:.12em", draw: drawSphere, mark: starsMark, idle: [IDLE_FPS, ASLEEP_FPS],
      dark: { bg: "#0a0e17", panel: "#121826", fg: "#e6eeff", body: "#d3dcf0", muted: "#a3aec6", subtle: "#8a96b0", faint: "#7d87a0",
        accent: "#8fc1ff", accentHover: "#a9d0ff", onAccent: "#0a0e17", second: "#6fe3d6", ok: "#7fd6a0", warn: "#e8bd6e", bad: "#ff9c8a" },
      light: { bg: "#eef2f9", panel: "#ffffff", fg: "#101a30", body: "#223050", muted: "#45526e", subtle: "#54607c", faint: "#5e6982",
        accent: "#2463c9", accentHover: "#1b54b0", onAccent: "#ffffff", second: "#0b8f83", ok: "#1f7a45", warn: "#94620a", bad: "#c23b25" },
    },
    ink: {
      name: "Ink", font: SERIF, wordmark: "font-style:italic;font-weight:500;letter-spacing:-.01em;font-size:1.12em", draw: drawTrace, idle: [IDLE_FPS, ASLEEP_FPS],
      mark: (c) => `<circle cx="30" cy="34" r="23" fill="none" stroke="${c.fg}" stroke-width="4.5"/><circle cx="46.3" cy="17.7" r="9.5" fill="${c.accent}"/>`,
      dark: { bg: "#171512", panel: "#201d19", fg: "#f0e9db", body: "#ddd5c5", muted: "#aaa291", subtle: "#a19a8b", faint: "#928b7e",
        accent: "#f0603f", accentHover: "#ff7a5c", onAccent: "#171512", second: "#d9a441", ok: "#86c995", warn: "#e0b260", bad: "#ff8f9c" },
      light: { bg: "#f3eee3", panel: "#fbf8f1", fg: "#1b1a17", body: "#2e2c27", muted: "#55514a", subtle: "#625d54", faint: "#6c675d",
        accent: "#c8361d", accentHover: "#ad2c15", onAccent: "#fffaf3", second: "#9a6a12", ok: "#2f6f3f", warn: "#8f5f0c", bad: "#9e1b32" },
    },
    glow: {
      name: "Glow", font: KRIPA, wordmark: "text-transform:lowercase;font-weight:500;letter-spacing:-.02em;font-size:1.1em", draw: drawBlob, idle: [IDLE_FPS, ASLEEP_FPS],
      mark: (c) => `<path fill-rule="evenodd" fill="${c.accent}" d="M32 3C34 21 43 30 61 32 43 34 34 43 32 61 30 43 21 34 3 32 21 30 30 21 32 3ZM32 25.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13Z"/>`,
      dark: { bg: "#161414", panel: "#1f1c1d", fg: "#fcf5f7", body: "#e9e3e4", muted: "#b1abac", subtle: "#a09b9c", faint: "#918a8c",
        accent: "#f59eb9", accentHover: "#ffabc6", onAccent: "#161414", second: "#faa18f", ok: "#7fc88e", warn: "#e3af65", bad: "#faa18f" },
      light: { bg: "#fbf3f4", panel: "#ffffff", fg: "#241a1d", body: "#3a2c30", muted: "#5e4d52", subtle: "#6f5d63", faint: "#76676b",
        accent: "#c2396b", accentHover: "#a82d5a", onAccent: "#ffffff", second: "#c8553d", ok: "#2c7a45", warn: "#8f5f0c", bad: "#b3261e" },
    },
    burst: {
      name: "Burst", font: KRIPA, wordmark: "text-transform:uppercase;font-weight:600;letter-spacing:.3em;font-size:.85em", draw: drawBurst, mark: burstMark, idle: [HEAVY_IDLE_FPS, HEAVY_ASLEEP_FPS],
      dark: { bg: "#100d09", panel: "#1a1610", fg: "#f6efe2", body: "#e2d9c8", muted: "#b0a590", subtle: "#9c9484", faint: "#8d8577",
        accent: "#f2b04a", accentHover: "#ffc468", onAccent: "#100d09", second: "#ff7a3c", ok: "#8fcf8a", warn: "#e8c26e", bad: "#ff9080" },
      light: { bg: "#fbf5e9", panel: "#fffdf8", fg: "#231a0c", body: "#3a2e1a", muted: "#5c4f38", subtle: "#6e604b", faint: "#776a55",
        accent: "#a85a00", accentHover: "#8f4c00", onAccent: "#ffffff", second: "#c2410c", ok: "#2f7040", warn: "#7a5a00", bad: "#b3261e" },
    },
    matrix: {
      name: "Matrix", font: MONO, wordmark: "text-transform:lowercase;font-weight:500;letter-spacing:-.01em", draw: drawMatrix, mark: matrixMark, idle: [0, ASLEEP_FPS],
      dark: { bg: "#0b0f0c", panel: "#121813", fg: "#d5ead9", body: "#c0d6c5", muted: "#93aa99", subtle: "#849889", faint: "#788a7d",
        accent: "#7fe59a", accentHover: "#9bf0b1", onAccent: "#0b0f0c", second: "#e3af65", ok: "#7fe59a", warn: "#e3af65", bad: "#ff9a8a" },
      light: { bg: "#eef3ee", panel: "#fbfdfb", fg: "#0f1f14", body: "#1f3326", muted: "#3f5546", subtle: "#516457", faint: "#5d6d61",
        accent: "#1a7a3c", accentHover: "#146531", onAccent: "#ffffff", second: "#8f5f0c", ok: "#1a7a3c", warn: "#8f5f0c", bad: "#b3261e" },
    },
    ribbon: {
      name: "Ribbon", font: KRIPA, wordmark: "text-transform:lowercase;font-weight:700;letter-spacing:-.04em;font-size:1.1em", draw: drawRibbon, mark: ribbonMark, idle: [HEAVY_IDLE_FPS, HEAVY_ASLEEP_FPS],
      dark: { bg: "#141218", panel: "#1d1a22", fg: "#ffffff", body: "#e8e4ee", muted: "#b3adbd", subtle: "#9e98a7", faint: "#8d8895",
        accent: "#ff8fb3", accentHover: "#ffa8c4", onAccent: "#141218", second: "#ff9d6b", third: "#ffd166", ok: "#7ad7a1", warn: "#ffd166", bad: "#ff8f8f" },
      light: { bg: "#faf7fc", panel: "#ffffff", fg: "#1c1724", body: "#2f2839", muted: "#544c60", subtle: "#686075", faint: "#706a7b",
        accent: "#c9306b", accentHover: "#ae2459", onAccent: "#ffffff", second: "#c2500f", third: "#a87a00", ok: "#2c7a45", warn: "#8a6100", bad: "#b3261e" },
    },
  };

  // The outline of a button, menu or text box has to show against the page (3:1), which the hairline borders do not.
  // This is the weakest blend of the page colour toward the text colour that does, on the page and on a panel.
  const EDGE_CONTRAST = 3;
  function edge(c) {
    for (let k = 0.2; k < 1; k += 0.02) {
      const colour = "#" + rgb(c.bg).map((v, i) => Math.round(v + (rgb(c.fg)[i] - v) * k).toString(16).padStart(2, "0")).join("");
      if (contrast(colour, c.bg) >= EDGE_CONTRAST && contrast(colour, c.panel) >= EDGE_CONTRAST) return colour;
    }
    return c.fg;
  }

  // The stylesheet's variable names are upstream's ("brand-pink" is its accent, "sage" its listening green); the styles
  // fill those slots rather than rename them, so the stylesheet stays close to upstream's.
  const cssVars = (c, font) => ({
    "--color-bg": c.bg, "--color-panel": c.panel, "--color-fg": c.fg, "--color-fg-body": c.body, "--color-fg-muted": c.muted,
    "--color-fg-subtle": c.subtle, "--color-fg-faint": c.faint,
    "--color-surface-1": c.fg + "08", "--color-surface-2": c.fg + "0f", "--color-surface-3": c.fg + "1a",
    "--color-border-subtle": c.fg + "14", "--color-border": c.fg + "1a", "--color-border-strong": c.fg + "29",
    "--brand-pink": c.accent, "--brand-pink-hover": c.accentHover, "--on-pink": c.onAccent,
    "--brand-sage": c.ok, "--brand-butter": c.warn, "--brand-coral": c.bad, "--font-sans": font,
    "--color-control-border": edge(c),
  });

  // ---------------------------------------------------------------- the active style
  // Storage can be blocked (private browsing, a locked-down tablet). The page then uses the defaults, and a pick from
  // the menus still changes the look; it is just not remembered.
  const read = (key) => { try { return localStorage.getItem(key); } catch (e) { return null; } };
  const write = (key, value) => { try { localStorage.setItem(key, value); } catch (e) { /* not remembered */ } };
  const saved = (key, known) => { const v = read(key); return v !== null && Object.prototype.hasOwnProperty.call(known, v) ? v : null; };
  const media = (query) => (window.matchMedia ? window.matchMedia(query) : null);
  const lightQuery = media("(prefers-color-scheme: light)"), stillQuery = media("(prefers-reduced-motion: reduce)");
  const systemMode = () => (lightQuery && lightQuery.matches ? "light" : DEFAULT_MODE);

  const now = { style: saved(KEY_STYLE, STYLES) || DEFAULT_STYLE, mode: saved(KEY_MODE, MODES) || systemMode() };
  const smooth = { who: 0, think: 0, sleep: 0, tallest: 0, bands: new Float32Array(BANDS) };
  const menus = {}, picked = {};         // picked: this page's menu picks, which hold even when storage is blocked
  let name = DEFAULT_NAME;
  let mem = {};
  const palette = () => STYLES[now.style][now.mode];
  const svg = (inner, attrs = "") => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"${attrs}>${inner}</svg>`;

  function apply() {
    const style = STYLES[now.style], c = palette(), root = document.documentElement;
    for (const [name, value] of Object.entries(cssVars(c, style.font))) root.style.setProperty(name, value);
    root.style.colorScheme = now.mode;                                  // native controls (selects, sliders) follow the mode
    const brand = document.getElementById("brand"), initial = name.trim().charAt(0).toUpperCase();
    if (brand) {
      // The mark is decoration beside the name, so screen readers skip it and read the text. The name goes in as
      // text, never as markup: it is a setting, and may come from the server.
      const word = document.createElement("span");
      word.style.cssText = `font-family:${style.font};${style.wordmark}`; word.textContent = name;
      brand.innerHTML = svg(style.mark(c, initial), ' aria-hidden="true"');
      brand.appendChild(word);
    }
    let icon = document.querySelector('link[rel="icon"]');
    if (!icon) { icon = document.createElement("link"); icon.rel = "icon"; document.head.appendChild(icon); }
    // on a tile of the page colour, because the bare mark vanishes on a browser's own tab colour
    const tile = `<rect width="64" height="64" rx="14" fill="${c.bg}"/><g transform="translate(7 7) scale(.78)">${style.mark(c, initial)}</g>`;
    icon.href = "data:image/svg+xml," + encodeURIComponent(svg(tile));
    repaint();
  }

  // name.js (loaded after this file) holds the check; without it the same one-line check stands in
  const isName = (value) => (window.NOVA_NAME ? window.NOVA_NAME.isName(value) : typeof value === "string" && value.trim() !== "");
  function rename(value) { if (isName(value)) { name = value; apply(); } }

  function choose(key, field, value) {
    now[field] = picked[field] = value; write(key, value);
    if (field === "style") mem = {};
    apply();
  }

  function wire(id, options, key, field) {
    const select = menus[field] = document.getElementById(id);
    if (!select) return;
    for (const [value, label] of Object.entries(options)) select.add(new Option(label, value));
    select.value = now[field];
    select.onchange = () => choose(key, field, select.value);
  }

  // Until a mode is picked here, the page follows the system when it switches (say, to dark at sunset).
  function followSystem() {
    if (picked.mode || saved(KEY_MODE, MODES)) return;
    now.mode = systemMode(); apply();
    if (menus.mode) menus.mode.value = now.mode;
  }
  if (lightQuery && lightQuery.addEventListener) lightQuery.addEventListener("change", followSystem);

  const HEARD = 0.1, QUIET = 0.04;       // the microphone counts as a voice above HEARD and until it falls under QUIET,
                                         // so the steady hum of a room does not pass for one; playback only needs QUIET
  const SETTLED = 0.02;                  // a smoothed value this close to its target has arrived
  const MAX_FRAME_GAP = 0.1;             // seconds; a longer gap (hidden tab) is not replayed as one big step
  const FRAME_SLACK = 2;                 // ms; a frame this little early still counts as due
  const FOLLOW = { who: 0.15, think: 0.1, sleep: 0.07 };   // share of the remaining distance covered per frame
  // one step toward the target, landing on it once close, so nothing creeps forever and keeps the picture "changing"
  const follow = (value, target, share, atOnce) => (atOnce || Math.abs(target - value) < SETTLED ? target : value + (target - value) * share);
  let listening = false, lastFrame = -Infinity, picture = "";
  function repaint() { lastFrame = -Infinity; picture = ""; }            // the next frame draws, whatever the rate
  if (window.addEventListener) window.addEventListener("resize", repaint);   // the page clears the canvas when it resizes it

  /* levels = { t: ms, user, bot: 0..1, thinking, asleep: booleans }. Clears and draws the canvas when a frame is due,
   * and says whether it drew. */
  function draw(ctx, w, h, levels) {
    const still = !!(stillQuery && stillQuery.matches);
    if (levels.user > HEARD) listening = true; else if (levels.user < QUIET) listening = false;
    const talking = levels.bot > QUIET, sound = talking || listening, speaker = levels.bot > levels.user ? 1 : 0;
    const think = levels.thinking ? 1 : 0, sleep = levels.asleep ? 1 : 0;
    const settled = Math.abs(think - smooth.think) < SETTLED && Math.abs(sleep - smooth.sleep) < SETTLED
      && (sound || smooth.tallest < SETTLED) && !mem.moving;
    // smoothing runs on every call, so it does not slow down with the redraw rate
    if (sound) smooth.who = still ? speaker : smooth.who + (speaker - smooth.who) * FOLLOW.who;
    smooth.think = follow(smooth.think, think, FOLLOW.think, still);
    smooth.sleep = follow(smooth.sleep, sleep, FOLLOW.sleep, still);
    const moving = sound && !still;                                     // the levels shape the picture only then
    const t = still ? 0 : levels.t / 1000, user = moving ? levels.user : 0, bot = moving ? levels.bot : 0, e = Math.max(user, bot);
    smooth.tallest = shapeBands(smooth.bands, e, t);
    if (still) { smooth.bands.fill(0); smooth.tallest = 0; }

    const inTurn = talking || think || (listening && !sleep) || !settled;
    const fps = still ? 0 : inTurn ? Infinity : listening ? AMBIENT_FPS : STYLES[now.style].idle[sleep];
    if (fps === 0) {                                                    // a picture that does not move: draw it when it changes
      const key = [w, h, smooth.who.toFixed(2), smooth.think.toFixed(2), smooth.sleep.toFixed(2), still].join(" ");
      if (key === picture) return false;
      picture = key;
    } else {
      picture = "";
      if (levels.t - lastFrame < 1000 / fps - FRAME_SLACK) return false;
    }
    const dt = Math.min(MAX_FRAME_GAP, Math.max(0, (levels.t - lastFrame) / 1000));
    lastFrame = levels.t;
    const v = { t, dt: still ? 0 : dt, user, bot, e, who: smooth.who, think: smooth.think, sleep: smooth.sleep,
      bands: smooth.bands, light: now.mode === "light", still };
    ctx.clearRect(0, 0, w, h);
    STYLES[now.style].draw(ctx, w, h, v, palette(), mem);
    return true;
  }

  apply();
  document.addEventListener("DOMContentLoaded", () => {
    apply();                                                            // the header did not exist at the first call
    wire("sStyle", Object.fromEntries(Object.entries(STYLES).map(([id, s]) => [id, s.name])), KEY_STYLE, "style");
    wire("sMode", MODES, KEY_MODE, "mode");
  });
  window.NOVA_STYLES = { draw, rename };
})();
