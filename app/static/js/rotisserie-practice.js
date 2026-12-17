// Practice rotisserie & booster drafter — runs entirely in the browser using
// MtG Kubbur's DraftTransformer (rotisserie-tf-bot.js) and/or Cube Cobra's
// autoencoder (rotisserie-bots.js). No backend state; in-progress drafts persist
// in localStorage under `rot-practice:<ns>state`.

const S = window.STR;
const ROOT = document.querySelector(".rp-content");
const DATA_URL = ROOT?.dataset.rotData || "";
const NS = ROOT?.dataset.rotNs || "";
const SLUG = ROOT?.dataset.rotSlug || "";
const BOTS_URL = ROOT?.dataset.rotBots || "";
const TF_BOTS_URL = ROOT?.dataset.rotTfBots || "";
const ROLES_URL = ROOT?.dataset.rotRoles || "";
const SAVE_KEY = `rot-practice:${NS}state`;

// Calibrated inverse temperature for Cube Cobra on nerva50 drafter holdout.
// Transformer beta is read from its .bin header (e.g. 0.926).
const CC_BETA = 0.971;
const BLEND_W_TF = 0.5;
const COLOR_KEYS = ["W", "U", "B", "R", "G", "M", "C", "L"];
const BOT_COLORS = { blend: "#00733e", tf: "#0e68ab", cc: "#c9a84c", random: "#6f6354" };

const $ = (id) => document.getElementById(id);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fill = (tpl, vals) => String(tpl).replace(/\{(\w+)\}/g, (_, k) => vals[k] ?? "");
const tick = () => new Promise((r) => setTimeout(r, 0));

const store = {
  get(k) {
    try { return localStorage.getItem(k); } catch { return null; }
  },
  set(k, v) {
    try { if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch { /* ignore */ }
  },
};

function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function hashSeed(str) {
  if (!str) return Math.floor(Math.random() * 2 ** 31);
  const n = Number(str);
  if (Number.isInteger(n)) return n >>> 0;
  let h = 2166136261;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

// Matches scripts/rotisserie/parse.py `pick_slots`: alternating snake steps,
// pairing consecutive rounds into double picks once `round >= doubleAfter`.
function buildRotisserieSlots(nSeats, nRounds, doubleAfter) {
  const slots = [];
  let r = 0;
  let step = 0;
  while (r < nRounds) {
    const isDouble = doubleAfter != null && r >= doubleAfter && r + 1 < nRounds;
    const rev = step % 2 === 1;
    for (let k = 0; k < nSeats; k++) {
      const seat = rev ? nSeats - 1 - k : k;
      slots.push([r, seat]);
      if (isDouble) slots.push([r + 1, seat]);
    }
    r += isDouble ? 2 : 1;
    step += 1;
  }
  return slots;
}

const fmtPct = (p) => (p == null ? "—" : (p * 100 >= 10 ? (p * 100).toFixed(1) : (p * 100).toFixed(2)) + "%");
const fmtShortPct = (p) => (p == null ? "" : (p * 100 >= 10 ? (p * 100).toFixed(0) : (p * 100).toFixed(1)) + "%");

const state = {
  draft: null,
  cards: {},
  copies: [],
  roles: null, // {roles: [{key, label}], cards: {name: [keys]}}
  tfLib: null,
  tfModel: null,
  ccLib: null,
  ccModel: null,
  availableBots: [],
  seatChoices: {},
  sim: null,
  busy: false,
  abort: false,
  sbTab: "pool",
  colors: new Set(),
  // Cached peek scores for the current turn: key -> { modelId: { name: { rank, prob, util } } }
  peekKey: "",
  peekMap: null,
  copyTimer: null,
};

const card = (name) => state.cards[name] || { name, colors: [], cmc: 0, type_line: "", img_normal: "", img_small: "" };
const cardImg = (c) => c.img_normal || c.img_small || "";

function colorBucket(c) {
  if ((c.type_line || "").toLowerCase().includes("land")) return "L";
  const cols = c.color_identity?.length ? c.color_identity : (c.colors || []);
  if (!cols.length) return "C";
  if (cols.length > 1) return "M";
  return cols[0];
}

function pipsHtml(c) {
  const isLand = (c.type_line || "").toLowerCase().includes("land");
  const cols = c.color_identity?.length ? c.color_identity : (c.colors || []);
  if (!cols.length) return `<span class="rp-pips"><span class="rp-pip rp-pip-${isLand ? "L" : "C"}"></span></span>`;
  return `<span class="rp-pips">${cols.map((x) => `<span class="rp-pip rp-pip-${x}"></span>`).join("")}</span>`;
}

function matchesColors(c, set) {
  if (!set.size) return true;
  const b = colorBucket(c);
  if (set.has(b)) return true;
  const cols = c.color_identity?.length ? c.color_identity : (c.colors || []);
  return b === "L" && cols.some((x) => set.has(x));
}

function botLabel(id) {
  return {
    blend: S.rotisserie_practice_bot_blend,
    tf: S.rotisserie_practice_bot_tf,
    cc: S.rotisserie_practice_bot_cc,
    random: S.rotisserie_practice_bot_random,
  }[id] || id;
}

function botShort(id) {
  return { blend: "50/50", tf: "Transformer", cc: "Cube Cobra", random: S.rotisserie_practice_bot_random }[id] || id;
}

// Lazy model loaders
async function ensureTf(onStatus) {
  if (state.tfModel || !TF_BOTS_URL) return state.tfModel;
  onStatus?.(fill(S.rotisserie_practice_loading, { name: "Transformer (~545 KB)" }));
  const [lib, resp] = await Promise.all([import("./rotisserie-tf-bot.js?v=1"), fetch(TF_BOTS_URL)]);
  if (!resp.ok) throw new Error(S.rotisserie_bots_failed);
  state.tfLib = lib;
  state.tfModel = lib.parseTfModel(await resp.arrayBuffer());
  updateModelNote();
  return state.tfModel;
}

async function ensureCc(onStatus) {
  if (state.ccModel || !BOTS_URL) return state.ccModel;
  onStatus?.(fill(S.rotisserie_practice_loading, { name: "Cube Cobra (~1,7 MB)" }));
  const [lib, resp] = await Promise.all([import("./rotisserie-bots.js?v=2"), fetch(BOTS_URL)]);
  if (!resp.ok) throw new Error(S.rotisserie_bots_failed);
  state.ccLib = lib;
  state.ccModel = lib.parseModel(await resp.arrayBuffer());
  updateModelNote();
  return state.ccModel;
}

async function ensureBots(ids, onStatus) {
  const needTf = ids.some((id) => id === "tf" || id === "blend");
  const needCc = ids.some((id) => id === "cc" || id === "blend");
  if (needTf) await ensureTf(onStatus);
  if (needCc) await ensureCc(onStatus);
}

function updateModelNote() {
  const parts = [];
  if (state.tfModel) parts.push(`Transformer: ${state.tfModel.version} (β=${state.tfModel.beta})`);
  if (state.ccModel) parts.push(`Cube Cobra: ${state.ccModel.version}`);
  $("rp-model-note").textContent = fill(S.rotisserie_practice_model_note, { info: parts.join(" · ") });
}

// Compute calibrated logit score vector (Float64Array aligned with `candidates`) for one bot.
function scoreForBot(botId, candNames, poolNames) {
  const n = candNames.length;
  const out = new Float64Array(n).fill(-Infinity);
  if (botId === "random") {
    out.fill(0);
    return out;
  }
  const evalTf = () => {
    const m = state.tfModel;
    if (!m) return null;
    const cIdx = [];
    const pos = [];
    for (let i = 0; i < n; i++) {
      const ci = m.index.get(candNames[i]);
      if (ci != null && m.known[ci]) { cIdx.push(ci); pos.push(i); }
    }
    const pIdx = [];
    for (const nm of poolNames) {
      const ci = m.index.get(nm);
      if (ci != null && m.known[ci]) pIdx.push(ci);
    }
    const raw = state.tfLib.scores(m, pIdx, cIdx);
    const v = new Float64Array(n).fill(-Infinity);
    const b = m.beta ?? 1.0;
    for (let k = 0; k < cIdx.length; k++) {
      if (Number.isFinite(raw[cIdx[k]])) v[pos[k]] = raw[cIdx[k]] * b;
    }
    return v;
  };
  const evalCc = () => {
    const m = state.ccModel;
    if (!m) return null;
    const pIdx = [];
    for (const nm of poolNames) {
      const ci = m.index.get(nm);
      if (ci != null && m.known[ci]) pIdx.push(ci);
    }
    const raw = state.ccLib.scores(m, pIdx);
    const v = new Float64Array(n).fill(-Infinity);
    for (let i = 0; i < n; i++) {
      const ci = m.index.get(candNames[i]);
      if (ci != null && m.known[ci] && Number.isFinite(raw[ci])) v[i] = raw[ci] * CC_BETA;
    }
    return v;
  };

  if (botId === "tf") return evalTf() || out;
  if (botId === "cc") return evalCc() || out;
  if (botId === "blend") {
    const vt = evalTf();
    const vc = evalCc();
    for (let i = 0; i < n; i++) {
      const okT = vt && Number.isFinite(vt[i]);
      const okC = vc && Number.isFinite(vc[i]);
      if (okT && okC) out[i] = BLEND_W_TF * vt[i] + (1 - BLEND_W_TF) * vc[i];
      else if (okT) out[i] = vt[i];
      else if (okC) out[i] = vc[i];
    }
    return out;
  }
  return out;
}

function softmax(logits) {
  const n = logits.length;
  const p = new Float64Array(n);
  let mx = -Infinity;
  for (let i = 0; i < n; i++) if (Number.isFinite(logits[i]) && logits[i] > mx) mx = logits[i];
  if (mx === -Infinity) {
    if (n > 0) p.fill(1 / n);
    return p;
  }
  let sum = 0;
  for (let i = 0; i < n; i++) {
    if (Number.isFinite(logits[i])) {
      p[i] = Math.exp(logits[i] - mx);
      sum += p[i];
    }
  }
  if (sum > 0) for (let i = 0; i < n; i++) p[i] /= sum;
  return p;
}

function pickIndex(logits, mode, rng) {
  const n = logits.length;
  if (n === 0) return -1;
  if (mode === "sample") {
    const p = softmax(logits);
    const u = rng();
    let acc = 0;
    let last = n - 1;
    for (let i = 0; i < n; i++) {
      if (p[i] <= 0) continue;
      acc += p[i];
      last = i;
      if (u < acc) return i;
    }
    return last;
  }
  let mx = -Infinity;
  for (let i = 0; i < n; i++) if (Number.isFinite(logits[i]) && logits[i] > mx) mx = logits[i];
  if (mx === -Infinity) return Math.floor(rng() * n);
  const tied = [];
  for (let i = 0; i < n; i++) if (Number.isFinite(logits[i]) && Math.abs(logits[i] - mx) <= 1e-12) tied.push(i);
  return tied[Math.floor(rng() * tied.length)];
}

function rankMap(candNames, logits) {
  const p = softmax(logits);
  const order = candNames.map((name, i) => ({ name, i, u: logits[i], p: p[i] }));
  order.sort((a, b) => {
    const fa = Number.isFinite(a.u) ? a.u : -1e18;
    const fb = Number.isFinite(b.u) ? b.u : -1e18;
    return fb - fa || a.name.localeCompare(b.name);
  });
  const map = {};
  let prevU = null;
  let prevR = 0;
  order.forEach((it, idx) => {
    if (!Number.isFinite(it.u)) {
      map[it.name] = { rank: null, prob: 0, util: null };
      return;
    }
    const rk = prevU !== null && Math.abs(it.u - prevU) <= 1e-12 ? prevR : idx + 1;
    prevU = it.u;
    prevR = rk;
    map[it.name] = { rank: rk, prob: it.p, util: it.u };
  });
  return map;
}

// Persistence
function saveSim() {
  if (!state.sim) { store.set(SAVE_KEY, null); return; }
  const d = state.sim;
  const slim = {
    format: d.format, nSeats: d.nSeats, yourSeat: d.yourSeat, mode: d.mode, seed: d.seed,
    seatBots: d.seatBots, pools: d.pools, log: d.log.slice(-400), recent: d.recent, done: d.done,
    nPacks: d.nPacks, pSize: d.pSize, packIdx: d.packIdx, pickIdx: d.pickIdx,
    allPacks: d.allPacks, curPacks: d.curPacks,
    nRounds: d.nRounds, doubleAfter: d.doubleAfter, slots: d.slots, turn: d.turn, remaining: d.remaining,
  };
  store.set(SAVE_KEY, JSON.stringify(slim));
}

function loadSavedSim() {
  const raw = store.get(SAVE_KEY);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw);
    if (!parsed || !parsed.format || !Array.isArray(parsed.pools)) return null;
    parsed.undo = [];
    return parsed;
  } catch { return null; }
}

// Setup UI
function renderSetup() {
  const fmt = $("rp-format").value;
  $("rp-roto-opts").hidden = fmt !== "rotisserie";
  $("rp-booster-opts").hidden = fmt !== "booster";
  const n = Number($("rp-seats").value);
  const ys = $("rp-your-seat");
  const prevY = ys.value || "1";
  ys.innerHTML =
    Array.from({ length: n }, (_, i) => `<option value="${i + 1}">${esc(fill(S.rotisserie_practice_seat_n, { n: i + 1 }))}</option>`).join("") +
    `<option value="0">${esc(S.rotisserie_practice_spectate)}</option>`;
  ys.value = Number(prevY) <= n ? prevY : "1";
  const yourSeat = Number(ys.value);

  const opts = (sel) => state.availableBots.map((id) => `<option value="${id}" ${id === sel ? "selected" : ""}>${esc(botLabel(id))}</option>`).join("");
  const fillSel = $("rp-fill-bot");
  const prevFill = fillSel.value;
  const defBot = state.availableBots[0] || "random";
  fillSel.innerHTML = opts(state.availableBots.includes(prevFill) ? prevFill : defBot);

  const grid = $("rp-seats-grid");
  grid.innerHTML = Array.from({ length: n }, (_, i) => {
    const seat = i + 1;
    if (seat === yourSeat) {
      return `<div class="rp-seat-row you"><strong>${esc(fill(S.rotisserie_practice_seat_n, { n: seat }))}</strong><span class="rp-tag gold">${esc(S.rotisserie_practice_you)}</span></div>`;
    }
    const chosen = state.availableBots.includes(state.seatChoices[seat]) ? state.seatChoices[seat] : defBot;
    state.seatChoices[seat] = chosen;
    return `<div class="rp-seat-row">
      <span class="rp-muted rp-mono" style="width:46px;">${esc(fill(S.rotisserie_practice_seat_n, { n: seat }))}</span>
      <select class="mtg-select" data-seat="${seat}">${opts(chosen)}</select>
    </div>`;
  }).join("");
  grid.onchange = (ev) => {
    const sel = ev.target.closest("select[data-seat]");
    if (sel) state.seatChoices[Number(sel.dataset.seat)] = sel.value;
  };

  const saved = loadSavedSim();
  const resBtn = $("rp-resume-btn");
  if (saved && !saved.done) {
    const info = saved.format === "booster"
      ? `Booster P${saved.packIdx + 1}P${saved.pickIdx + 1}`
      : `Rotisserie ${saved.turn}/${saved.slots.length}`;
    resBtn.textContent = fill(S.rotisserie_practice_resume, { info });
    resBtn.hidden = false;
  } else {
    resBtn.hidden = true;
  }
}

function renderSortSelects() {
  const peekBots = peekBotIds();
  const build = (sel, cur, def, firstOpt) => {
    const opts = [firstOpt];
    for (const id of peekBots) opts.push(`<option value="bot:${id}">${esc(botShort(id))}</option>`);
    if (peekBots.length >= 2) opts.push(`<option value="avg">${esc(S.rotisserie_practice_sort_avg)}</option>`);
    opts.push(`<option value="cmc">${esc(S.rotisserie_cmc_label)}</option>`);
    opts.push(`<option value="color">${esc(S.rotisserie_order_colour)}</option>`);
    if (!firstOpt.includes('"name"')) opts.push(`<option value="name">${esc(S.rotisserie_sort_name)}</option>`);
    sel.innerHTML = opts.join("");
    sel.value = [...sel.options].some((o) => o.value === cur) ? cur : def;
  };
  const defModel = peekBots.includes("blend") ? "bot:blend" : (peekBots[0] ? `bot:${peekBots[0]}` : null);
  build($("rp-pack-sort"), $("rp-pack-sort").value, defModel || "dealt", `<option value="dealt">${esc(S.rotisserie_practice_sort_dealt)}</option>`);
  build($("rp-roto-sort"), $("rp-roto-sort").value, defModel || "name", `<option value="name">${esc(S.rotisserie_sort_name)}</option>`);
}

function peekBotIds() {
  return state.availableBots.filter((id) => id !== "random");
}

async function startDraft() {
  $("rp-setup-err").textContent = "";
  const format = $("rp-format").value;
  const nSeats = Number($("rp-seats").value);
  const yourSeat = Number($("rp-your-seat").value);
  const mode = $("rp-mode").value;
  const seedInt = hashSeed($("rp-seed").value.trim());
  const rng = mulberry32(seedInt);
  const defBot = state.availableBots[0] || "random";
  const seatBots = Array.from({ length: nSeats }, (_, i) => (i + 1 === yourSeat ? defBot : (state.seatChoices[i + 1] || defBot)));

  if (format === "booster") {
    const nPacks = Math.max(1, Number($("rp-packs").value) || 3);
    const pSize = Math.max(2, Number($("rp-psize").value) || 15);
    const need = nSeats * nPacks * pSize;
    if (need > state.copies.length) {
      $("rp-setup-err").textContent = fill(S.rotisserie_practice_need_cards, { need, seats: nSeats, packs: nPacks, size: pSize, have: state.copies.length });
      return;
    }
  }

  $("rp-start-btn").disabled = true;
  try {
    await ensureBots(seatBots, (msg) => { $("rp-setup-status").textContent = msg; });
  } catch (e) {
    $("rp-setup-err").textContent = e.message || S.rotisserie_bots_failed;
    $("rp-start-btn").disabled = false;
    $("rp-setup-status").textContent = "";
    return;
  }
  $("rp-start-btn").disabled = false;
  $("rp-setup-status").textContent = "";

  const pools = Array.from({ length: nSeats }, () => []);
  if (format === "booster") {
    const nPacks = Math.max(1, Number($("rp-packs").value) || 3);
    const pSize = Math.max(2, Number($("rp-psize").value) || 15);
    const deck = [...state.copies];
    for (let i = deck.length - 1; i > 0; i--) {
      const j = Math.floor(rng() * (i + 1));
      [deck[i], deck[j]] = [deck[j], deck[i]];
    }
    const allPacks = [];
    let at = 0;
    for (let p = 0; p < nPacks; p++) {
      const row = [];
      for (let s = 0; s < nSeats; s++) { row.push(deck.slice(at, at + pSize)); at += pSize; }
      allPacks.push(row);
    }
    state.sim = {
      format: "booster", nSeats, yourSeat, mode, seed: seedInt, seatBots, pools,
      nPacks, pSize, packIdx: 0, pickIdx: 0, allPacks, curPacks: allPacks[0].map((p) => [...p]),
      log: [], recent: [], undo: [], done: false,
    };
  } else {
    const nRounds = Math.max(1, Number($("rp-rounds").value) || 45);
    const useDouble = $("rp-double-after").checked;
    let slots;
    if (Array.isArray(state.draft.slots) && state.draft.players.length === nSeats && state.draft.rounds_total === nRounds) {
      slots = state.draft.slots.map((s) => [...s]);
    } else {
      slots = buildRotisserieSlots(nSeats, nRounds, useDouble ? 25 : null);
    }
    slots = slots.slice(0, state.copies.length);
    state.sim = {
      format: "rotisserie", nSeats, yourSeat, mode, seed: seedInt, seatBots, pools,
      nRounds, doubleAfter: useDouble ? 25 : null, slots, turn: 0, remaining: [...state.copies],
      log: [], recent: [], undo: [], done: false,
    };
  }
  state.peekKey = "";
  state.abort = false;
  saveSim();
  $("rp-setup").hidden = true;
  $("rp-active").hidden = false;
  if (state.sim.format === "rotisserie" && state.sim.yourSeat > 0 && state.sim.slots[0][1] !== state.sim.yourSeat - 1) {
    await advanceRotisserie(false);
  } else {
    await renderActive();
  }
}

async function resumeDraft() {
  const saved = loadSavedSim();
  if (!saved) return;
  $("rp-resume-btn").disabled = true;
  try {
    await ensureBots(saved.seatBots, (msg) => { $("rp-setup-status").textContent = msg; });
  } catch (e) {
    $("rp-setup-err").textContent = e.message || S.rotisserie_bots_failed;
    $("rp-resume-btn").disabled = false;
    $("rp-setup-status").textContent = "";
    return;
  }
  $("rp-resume-btn").disabled = false;
  $("rp-setup-status").textContent = "";
  state.sim = saved;
  state.peekKey = "";
  state.abort = false;
  $("rp-setup").hidden = true;
  $("rp-active").hidden = false;
  await renderActive();
}

function snapshot() {
  const d = state.sim;
  return JSON.parse(JSON.stringify({
    packIdx: d.packIdx, pickIdx: d.pickIdx, turn: d.turn, done: d.done,
    pools: d.pools, curPacks: d.curPacks, remaining: d.remaining, log: d.log, recent: d.recent,
  }));
}

async function undo() {
  if (!state.sim || !state.sim.undo.length || state.busy) return;
  Object.assign(state.sim, state.sim.undo.pop());
  state.peekKey = "";
  saveSim();
  await renderActive();
}

async function pickBooster(cardIdx) {
  const d = state.sim;
  if (!d || d.done || state.busy || d.yourSeat === 0) return;
  state.busy = true;
  d.undo.push(snapshot());
  if (d.undo.length > 60) d.undo.shift();
  const yIdx = d.yourSeat - 1;
  const rng = mulberry32(d.seed + d.packIdx * 1009 + d.pickIdx * 37);
  const picks = { [yIdx]: cardIdx };
  for (let s = 0; s < d.nSeats; s++) {
    if (s === yIdx) continue;
    const logits = scoreForBot(d.seatBots[s], d.curPacks[s], d.pools[s]);
    picks[s] = pickIndex(logits, d.mode, rng);
  }
  applyBoosterStep(picks);
  state.busy = false;
  saveSim();
  await renderActive();
}

function applyBoosterStep(picksBySeat) {
  const d = state.sim;
  const tag = `P${d.packIdx + 1}P${d.pickIdx + 1}`;
  const dir = d.packIdx % 2 === 0 ? 1 : -1;
  const nextPacks = Array.from({ length: d.nSeats }, () => []);
  const rec = [];
  for (let s = 0; s < d.nSeats; s++) {
    const pack = d.curPacks[s];
    const idx = picksBySeat[s];
    const nm = pack[idx];
    d.pools[s].push(nm);
    if (s === d.yourSeat - 1 || d.yourSeat === 0) d.log.push({ tag, seat: s + 1, card: nm });
    if (s === d.yourSeat - 1) rec.push(fill(S.rotisserie_practice_you_took, { card: nm }));
    nextPacks[(s + dir + d.nSeats) % d.nSeats] = pack.filter((_, i) => i !== idx);
  }
  d.recent = rec;
  state.peekKey = "";
  if (nextPacks[0].length === 0) {
    d.packIdx += 1;
    d.pickIdx = 0;
    if (d.packIdx >= d.nPacks) { d.done = true; d.curPacks = []; }
    else d.curPacks = d.allPacks[d.packIdx].map((p) => [...p]);
  } else {
    d.pickIdx += 1;
    d.curPacks = nextPacks;
  }
}

async function pickRotisserie(name) {
  const d = state.sim;
  if (!d || d.done || state.busy || d.yourSeat === 0) return;
  if (d.slots[d.turn][1] !== d.yourSeat - 1) return;
  const ri = d.remaining.indexOf(name);
  if (ri < 0) return;
  d.undo.push(snapshot());
  if (d.undo.length > 60) d.undo.shift();
  const rnd = d.slots[d.turn][0] + 1;
  d.remaining.splice(ri, 1);
  d.pools[d.yourSeat - 1].push(name);
  d.log.push({ tag: `R${rnd}`, seat: d.yourSeat, card: name });
  d.turn += 1;
  d.recent = [fill(S.rotisserie_practice_you_took, { card: name })];
  state.peekKey = "";
  if (d.turn >= d.slots.length) {
    d.done = true;
    saveSim();
    await renderActive();
    return;
  }
  saveSim();
  await advanceRotisserie(false);
}

async function advanceRotisserie(includeHuman) {
  const d = state.sim;
  if (!d || d.done) return;
  state.busy = true;
  renderHeader();
  await tick();
  const yIdx = d.yourSeat - 1;
  const rec = [...d.recent];
  let steps = 0;
  try {
    while (d.turn < d.slots.length && !state.abort && (includeHuman || d.slots[d.turn][1] !== yIdx)) {
      const [rIdx, seat] = d.slots[d.turn];
      const avail = [...new Set(d.remaining)];
      if (!avail.length) { d.done = true; break; }
      const rng = mulberry32(d.seed + d.turn * 7919);
      const logits = scoreForBot(d.seatBots[seat], avail, d.pools[seat]);
      const chosen = avail[pickIndex(logits, d.mode, rng)];
      const ri = d.remaining.indexOf(chosen);
      if (ri >= 0) d.remaining.splice(ri, 1);
      d.pools[seat].push(chosen);
      d.log.push({ tag: `R${rIdx + 1}`, seat: seat + 1, card: chosen });
      rec.push(fill(S.rotisserie_practice_seat_took, { seat: seat + 1, card: chosen }));
      d.turn += 1;
      steps += 1;
      if (d.turn >= d.slots.length) d.done = true;
      if (steps % 4 === 0) {
        d.recent = rec.slice(-16);
        renderHeader();
        renderSidebar();
        await tick();
      }
    }
    d.recent = rec.slice(-16);
  } finally {
    state.busy = false;
    state.peekKey = "";
    saveSim();
    await renderActive();
  }
}

async function autoDraftRest() {
  const d = state.sim;
  if (!d || d.done || state.busy) return;
  state.abort = false;
  $("rp-auto-btn").hidden = true;
  $("rp-stop-btn").hidden = false;
  d.undo.push(snapshot());
  try {
    if (d.format === "booster") {
      state.busy = true;
      while (!d.done && !state.abort) {
        const rng = mulberry32(d.seed + d.packIdx * 1009 + d.pickIdx * 37);
        const picks = {};
        for (let s = 0; s < d.nSeats; s++) {
          picks[s] = pickIndex(scoreForBot(d.seatBots[s], d.curPacks[s], d.pools[s]), d.mode, rng);
        }
        applyBoosterStep(picks);
        renderHeader();
        renderSidebar();
        await tick();
      }
      state.busy = false;
      saveSim();
      await renderActive();
    } else {
      await advanceRotisserie(true);
    }
  } finally {
    $("rp-auto-btn").hidden = false;
    $("rp-stop-btn").hidden = true;
  }
}

// Rendering
function renderHeader() {
  const d = state.sim;
  if (!d) return;
  if (d.done) {
    const total = d.format === "booster" ? d.nSeats * d.nPacks * d.pSize : d.slots.length;
    $("rp-heading").textContent = S.rotisserie_practice_done;
    $("rp-sub").textContent = fill(S.rotisserie_practice_done_sub, { seats: d.nSeats, total });
  } else if (d.format === "booster") {
    const dir = d.packIdx % 2 === 0 ? S.rotisserie_practice_pass_left : S.rotisserie_practice_pass_right;
    const who = d.yourSeat ? `${fill(S.rotisserie_practice_seat_n, { n: d.yourSeat })} (${S.rotisserie_practice_you})` : S.rotisserie_practice_spectate;
    $("rp-heading").textContent = fill(S.rotisserie_practice_pack_pick, { pack: d.packIdx + 1, pick: d.pickIdx + 1 });
    $("rp-sub").textContent = `${dir} · ${who}${state.busy ? ` · ${S.rotisserie_practice_thinking}` : ""}`;
  } else {
    const [rIdx, seat] = d.slots[d.turn];
    const isDouble = d.doubleAfter != null && rIdx >= d.doubleAfter;
    const who = `${fill(S.rotisserie_practice_seat_n, { n: seat + 1 })}${seat + 1 === d.yourSeat ? ` (${S.rotisserie_practice_you})` : ""}`;
    $("rp-heading").textContent = fill(S.rotisserie_practice_round_pick, { round: rIdx + 1, pick: d.turn + 1, total: d.slots.length });
    $("rp-sub").textContent = `${who}${isDouble ? ` · ${S.rotisserie_practice_double_tag}` : ""} · ${fill(S.rotisserie_practice_left, { n: d.remaining.length })}${state.busy ? ` · ${S.rotisserie_practice_thinking}` : ""}`;
  }
  $("rp-undo-btn").disabled = !d.undo.length || state.busy;
  $("rp-auto-btn").disabled = d.done || state.busy;
  const tk = $("rp-ticker");
  if (d.recent.length) { tk.hidden = false; tk.textContent = d.recent.join("  ·  "); }
  else tk.hidden = true;
}

const isModelSort = (v) => v && (v.startsWith("bot:") || v === "avg");

async function ensurePeekScores(candNames, poolNames, key) {
  if (state.peekKey === key && state.peekMap) return state.peekMap;
  const ids = peekBotIds();
  await ensureBots(ids, (msg) => { $("rp-sub").textContent = msg; });
  const map = {};
  for (const id of ids) {
    const logits = scoreForBot(id, candNames, poolNames);
    map[id] = rankMap(candNames, logits);
  }
  state.peekKey = key;
  state.peekMap = map;
  renderHeader();
  return map;
}

function renderTopKStrip(candNames, peekMap, onPick) {
  const box = $("rp-topk-strip");
  const k = Math.max(1, Number($("rp-topk").value) || 3);
  const ids = peekBotIds();
  if (!peekMap || !ids.length || !candNames.length) { box.innerHTML = ""; return; }
  const uniq = [...new Set(candNames)];
  box.innerHTML = `<div class="rp-topk">${ids.map((id) => {
    const col = BOT_COLORS[id] || "#0e68ab";
    const entries = uniq.map((name) => ({ name, sc: peekMap[id]?.[name] })).filter((x) => x.sc && x.sc.rank != null);
    entries.sort((a, b) => a.sc.rank - b.sc.rank || a.name.localeCompare(b.name));
    let H = 0;
    for (const x of entries) if (x.sc.prob > 0) H -= x.sc.prob * Math.log(x.sc.prob);
    const neff = entries.length ? Math.exp(H) : 0;
    const top = entries.slice(0, k);
    const sum = top.reduce((a, x) => a + x.sc.prob, 0);
    const meta = top.length > 1 ? `∑ ${(sum * 100).toFixed(0)}% · N_eff ${neff.toFixed(1)}` : `${fmtShortPct(entries[0]?.sc.prob)} · N_eff ${neff.toFixed(1)}`;
    return `<div class="rp-tk-card" style="border-top-color:${col};">
      <div class="rp-tk-hdr">
        <span class="rp-inline" style="gap:5px;font-weight:600;"><span class="rp-dot" style="background:${col};"></span>${esc(botShort(id))}</span>
        <span class="rp-muted rp-mono" style="font-size:0.7rem;">${meta}</span>
      </div>
      ${top.map((x) => {
        const pct = Math.min(100, x.sc.prob * 100);
        return `<div class="rp-tk-row" data-card="${esc(x.name)}" data-pick="${esc(x.name)}">
          <span class="rp-mono" style="font-weight:700;color:${x.sc.rank === 1 ? col : "var(--text-muted)"};">#${x.sc.rank}</span>
          <span class="nm">${esc(x.name)}</span>
          <span class="rp-sbar"><span style="width:${pct.toFixed(1)}%;background:${col};opacity:${x.sc.rank === 1 ? 1 : 0.7};"></span></span>
          <span class="pr">${fmtPct(x.sc.prob)}</span>
        </div>`;
      }).join("")}
    </div>`;
  }).join("")}</div>`;
  box.onclick = (ev) => {
    const row = ev.target.closest(".rp-tk-row");
    if (row) { hideHover(); onPick(row.dataset.pick); }
  };
}

function tileHtml(name, { idx = 0, copyCount = 1, taken = false, peekMap = null } = {}) {
  const c = card(name);
  const img = cardImg(c);
  const ids = peekMap ? peekBotIds() : [];
  const k = Math.max(1, Number($("rp-topk").value) || 3);
  const isTop0 = ids.length && peekMap[ids[0]]?.[name]?.rank === 1;
  const topCol = isTop0 ? BOT_COLORS[ids[0]] : "";
  const badges = [];
  for (const id of ids) {
    const sc = peekMap[id]?.[name];
    if (!sc || sc.rank == null || sc.rank > k) continue;
    const col = BOT_COLORS[id] || "#0e68ab";
    const pct = fmtShortPct(sc.prob);
    if (sc.rank === 1) badges.push(`<span class="rp-b1" style="background:${col};">#1 ${pct}</span>`);
    else badges.push(`<span class="rp-bk" style="border-color:${col};color:${col};">#${sc.rank} ${pct}</span>`);
  }
  let foot = `<div class="rp-foot"><div class="rp-foot-name">${esc(name)}</div></div>`;
  if (peekMap && ids.length && !taken) {
    foot = `<div class="rp-foot">${ids.map((id) => {
      const sc = peekMap[id]?.[name];
      const col = BOT_COLORS[id] || "#0e68ab";
      const pct = Math.min(100, (sc?.prob || 0) * 100);
      return `<div>
        <div class="rp-sline">
          <span class="rp-inline" style="gap:3px;"><span class="rp-dot" style="background:${col};width:6px;height:6px;"></span><strong>${sc?.rank != null ? "#" + sc.rank : "—"}</strong></span>
          <span style="color:var(--text-muted);">${sc?.rank != null ? fmtPct(sc.prob) : "—"}</span>
        </div>
        <div class="rp-sbar"><span style="width:${pct.toFixed(1)}%;background:${col};opacity:${sc?.rank === 1 ? 0.95 : 0.55};"></span></div>
      </div>`;
    }).join("")}</div>`;
  }
  return `<div class="rp-card ${isTop0 ? "top" : ""} ${taken ? "taken" : ""}" style="${isTop0 ? `--rp-top:${topCol};` : ""}" data-idx="${idx}" data-name="${esc(name)}" data-card="${esc(name)}">
    <div class="rp-card-img">
      ${img ? `<img src="${esc(img)}" alt="${esc(name)}" loading="lazy" />` : `<div class="rp-card-fb"><span>${esc(name)}</span><span class="rp-muted">${esc(c.type_line || "")}</span></div>`}
      ${badges.length ? `<div class="rp-badges">${badges.join("")}</div>` : ""}
      ${copyCount > 1 ? `<span class="rp-copy">×${copyCount}</span>` : ""}
    </div>
    ${foot}
  </div>`;
}

function sortEntries(items, mode, peekMap) {
  const ids = peekBotIds();
  items.sort((a, b) => {
    if (mode.startsWith("bot:") && peekMap) {
      const id = mode.slice(4);
      const ua = peekMap[id]?.[a.name]?.util;
      const ub = peekMap[id]?.[b.name]?.util;
      const fa = ua != null && Number.isFinite(ua) ? ua : -1e18;
      const fb = ub != null && Number.isFinite(ub) ? ub : -1e18;
      if (fb !== fa) return fb - fa;
    } else if (mode === "avg" && peekMap) {
      const avg = (nm) => {
        let s = 0, c = 0;
        for (const id of ids) { const sc = peekMap[id]?.[nm]; if (sc && sc.rank != null) { s += sc.prob; c++; } }
        return c ? s / c : -1;
      };
      const d = avg(b.name) - avg(a.name);
      if (d !== 0) return d;
    } else if (mode === "cmc") {
      const d = (card(a.name).cmc || 0) - (card(b.name).cmc || 0);
      if (d !== 0) return d;
    } else if (mode === "color") {
      const d = COLOR_KEYS.indexOf(colorBucket(card(a.name))) - COLOR_KEYS.indexOf(colorBucket(card(b.name)));
      if (d !== 0) return d || (card(a.name).cmc || 0) - (card(b.name).cmc || 0);
    } else if (mode === "dealt") {
      return a.idx - b.idx;
    }
    return a.name.localeCompare(b.name);
  });
  return items;
}

async function renderActive() {
  const d = state.sim;
  if (!d) return;
  renderHeader();
  renderSidebar();
  const peek = $("rp-peek").checked;
  $("rp-topk-wrap").hidden = !peek;
  const board = $("rp-board");

  if (d.done) {
    $("rp-roto-bar").hidden = true;
    $("rp-pack-sort").hidden = true;
    $("rp-topk-strip").innerHTML = "";
    $("rp-caveat").hidden = true;
    board.innerHTML = `<div class="rp-done-box">
      <div><strong>${esc(S.rotisserie_practice_done)}</strong> — <span class="rp-muted">${esc(S.rotisserie_practice_done_hint)}</span></div>
      <div class="rp-inline">
        <button type="button" id="rp-done-decks" class="rp-btn-primary">${esc(S.rotisserie_practice_decks)}</button>
        ${d.yourSeat ? `<button type="button" id="rp-done-copy" class="rot-clear-btn">${esc(S.rotisserie_practice_copy)}</button>` : ""}
      </div>
    </div>`;
    $("rp-done-decks").onclick = openDecks;
    if ($("rp-done-copy")) {
      $("rp-done-copy").onclick = () => {
        navigator.clipboard?.writeText(d.pools[d.yourSeat - 1].join("\n"));
        const btn = $("rp-done-copy");
        btn.textContent = S.rotisserie_practice_copied;
        clearTimeout(state.copyTimer);
        state.copyTimer = setTimeout(() => { btn.textContent = S.rotisserie_practice_copy; }, 1600);
      };
    }
    return;
  }

  if (d.yourSeat === 0) {
    $("rp-roto-bar").hidden = true;
    $("rp-pack-sort").hidden = true;
    $("rp-topk-strip").innerHTML = "";
    $("rp-caveat").hidden = true;
    board.innerHTML = `<p class="rp-muted" style="padding:1rem 0;">${esc(S.rotisserie_practice_spectate_hint)}</p>`;
    return;
  }

  if (d.format === "booster") {
    $("rp-roto-bar").hidden = true;
    $("rp-pack-sort").hidden = false;
    $("rp-caveat").hidden = true;
    const pack = d.curPacks[d.yourSeat - 1];
    const pool = d.pools[d.yourSeat - 1];
    const sortMode = $("rp-pack-sort").value || "dealt";
    const key = `b-${d.packIdx}-${d.pickIdx}`;
    const peekMap = peek || isModelSort(sortMode) ? await ensurePeekScores(pack, pool, key) : null;
    if (peek) renderTopKStrip(pack, peekMap, (nm) => { const i = pack.indexOf(nm); if (i >= 0) pickBooster(i); });
    else $("rp-topk-strip").innerHTML = "";
    const items = sortEntries(pack.map((name, idx) => ({ name, idx })), sortMode, peekMap);
    board.innerHTML = `<div class="rp-grid">${items.map((it) => tileHtml(it.name, { idx: it.idx, peekMap: peek ? peekMap : null })).join("")}</div>`;
    board.querySelector(".rp-grid").onclick = (ev) => {
      const el = ev.target.closest(".rp-card");
      if (el) { hideHover(); pickBooster(Number(el.dataset.idx)); }
    };
  } else {
    $("rp-roto-bar").hidden = false;
    $("rp-pack-sort").hidden = true;
    const remCounts = {};
    for (const n of d.remaining) remCounts[n] = (remCounts[n] || 0) + 1;
    const avail = Object.keys(remCounts);
    const sortMode = $("rp-roto-sort").value || "name";
    const key = `r-${d.turn}`;
    const peekMap = peek || isModelSort(sortMode) ? await ensurePeekScores(avail, d.pools[d.yourSeat - 1], key) : null;
    $("rp-caveat").hidden = !peek;
    if (peek) renderTopKStrip(avail, peekMap, (nm) => pickRotisserie(nm));
    else $("rp-topk-strip").innerHTML = "";
    renderRotoGrid(remCounts, peek ? peekMap : null, peekMap);
  }
}

function renderRotoGrid(remCounts, showMap, sortMap) {
  const d = state.sim;
  if (!d || d.format !== "rotisserie" || d.done) return;
  const q = $("rp-search").value.trim().toLowerCase();
  const showTaken = $("rp-show-taken").checked;
  const role = $("rp-role-filter")?.value || "";
  const all = Object.keys(state.cards).filter((n) => n !== "__cache_meta__");
  const filtered = all.filter((n) => {
    if (!showTaken && !(remCounts[n] > 0)) return false;
    const c = card(n);
    if (q && !n.toLowerCase().includes(q) && !(c.type_line || "").toLowerCase().includes(q)) return false;
    if (!matchesColors(c, state.colors)) return false;
    if (role && !(state.roles?.cards?.[n] || []).includes(role)) return false;
    return true;
  });
  const sortMode = $("rp-roto-sort").value || "name";
  const items = sortEntries(filtered.map((name, idx) => ({ name, idx })), sortMode, sortMap);
  $("rp-shown").textContent = fill(S.rotisserie_practice_shown, { n: items.length });
  const board = $("rp-board");
  board.innerHTML = `<div class="rp-grid compact">${items.map((it) =>
    tileHtml(it.name, { copyCount: remCounts[it.name] || 0, taken: !(remCounts[it.name] > 0), peekMap: remCounts[it.name] > 0 ? showMap : null })
  ).join("")}</div>`;
  board.querySelector(".rp-grid").onclick = (ev) => {
    const el = ev.target.closest(".rp-card");
    if (el && !el.classList.contains("taken")) { hideHover(); pickRotisserie(el.dataset.name); }
  };
}

function curveHtml(pool) {
  const bins = [0, 0, 0, 0, 0, 0, 0];
  for (const n of pool) {
    const c = card(n);
    if ((c.type_line || "").toLowerCase().includes("land")) continue;
    bins[Math.min(6, Math.max(0, Math.round(c.cmc || 0)))]++;
  }
  const mx = Math.max(1, ...bins);
  return bins.map((cnt, i) => `
    <div class="rp-curve-col">
      <span class="rp-curve-cnt">${cnt || ""}</span>
      <div class="rp-curve-bar" style="height:${Math.round((cnt / mx) * 24) + (cnt ? 2 : 0)}px;opacity:${cnt ? 0.85 : 0.15};"></div>
      <span class="rp-curve-lbl">${i === 6 ? "6+" : i}</span>
    </div>`).join("");
}

function renderSidebar() {
  const d = state.sim;
  if (!d) return;
  const pool = d.yourSeat ? d.pools[d.yourSeat - 1] : d.pools[0];
  $("rp-sb-pool").textContent = fill(S.rotisserie_practice_pool_tab, { n: pool.length });
  $("rp-curve").innerHTML = curveHtml(pool);
  const body = $("rp-sb-body");
  if (state.sbTab === "log") {
    body.innerHTML = [...d.log].reverse().slice(0, 120).map((e) =>
      `<div class="rp-sb-item" data-card="${esc(e.card)}">
        <span class="rp-muted rp-mono" style="width:46px;font-size:0.72rem;">${esc(e.tag)} S${e.seat}</span>
        <span class="nm">${esc(e.card)}</span>
      </div>`
    ).join("") || `<p class="rp-muted">${esc(S.rotisserie_practice_log_empty)}</p>`;
    return;
  }
  const sort = $("rp-sb-sort").value;
  const items = pool.map((name, i) => ({ name, i, c: card(name) }));
  if (sort === "cmc") items.sort((a, b) => (a.c.cmc || 0) - (b.c.cmc || 0) || a.name.localeCompare(b.name));
  else if (sort === "color") items.sort((a, b) => COLOR_KEYS.indexOf(colorBucket(a.c)) - COLOR_KEYS.indexOf(colorBucket(b.c)) || (a.c.cmc || 0) - (b.c.cmc || 0));
  else items.reverse();
  body.innerHTML = items.map((it) => `
    <div class="rp-sb-item" data-card="${esc(it.name)}">
      <span class="rp-muted rp-mono" style="width:20px;font-size:0.72rem;">${it.i + 1}</span>
      ${pipsHtml(it.c)}
      <span class="nm">${esc(it.name)}</span>
      <span class="rp-muted rp-mono" style="font-size:0.72rem;">${it.c.cmc ?? 0}</span>
    </div>`).join("") || `<p class="rp-muted">${esc(S.rotisserie_practice_pool_empty)}</p>`;
}

function openDecks() {
  const d = state.sim;
  if (!d) return;
  $("rp-decks-body").innerHTML = Array.from({ length: d.nSeats }, (_, s) => {
    const isYou = s + 1 === d.yourSeat;
    const pool = [...d.pools[s]].sort((a, b) => (card(a).cmc || 0) - (card(b).cmc || 0) || a.localeCompare(b));
    const lands = pool.filter((n) => (card(n).type_line || "").toLowerCase().includes("land")).length;
    return `<div class="rp-deck-col ${isYou ? "you" : ""}">
      <h4><span>${esc(fill(S.rotisserie_practice_seat_n, { n: s + 1 }))}${isYou ? ` (${esc(S.rotisserie_practice_you)})` : ""}</span><span class="rp-muted rp-mono" style="font-weight:400;font-size:0.72rem;">${isYou ? "" : esc(botShort(d.seatBots[s])) + " · "}${pool.length} (${lands}L)</span></h4>
      <div class="rp-curve" style="height:36px;">${curveHtml(pool)}</div>
      <div class="rp-deck-list">${pool.map((n) => {
        const c = card(n);
        return `<div class="rp-sb-item" data-card="${esc(n)}">${pipsHtml(c)}<span class="nm">${esc(n)}</span><span class="rp-muted rp-mono" style="font-size:0.7rem;">${c.cmc ?? 0}</span></div>`;
      }).join("")}</div>
    </div>`;
  }).join("");
  $("rp-decks-modal").hidden = false;
}

// Hover preview (desktop)
const hoverEl = $("rp-hover");
const hoverImg = hoverEl?.querySelector("img");
let hoverName = null;
function hideHover() { if (hoverEl) hoverEl.hidden = true; hoverName = null; }
function moveHover(ev) {
  if (!hoverEl || hoverEl.hidden) return;
  const pad = 16;
  const w = 280;
  const h = 390;
  let x = ev.clientX + pad;
  let y = ev.clientY - h / 3;
  if (x + w > window.innerWidth - 8) x = ev.clientX - w - pad;
  if (y + h > window.innerHeight - 8) y = window.innerHeight - h - 8;
  if (y < 8) y = 8;
  hoverEl.style.left = `${x}px`;
  hoverEl.style.top = `${y}px`;
}
if (window.matchMedia?.("(hover: hover) and (pointer: fine)").matches) {
  document.addEventListener("mouseover", (ev) => {
    const el = ev.target.closest("[data-card]");
    if (!el || !hoverImg) return;
    const nm = el.getAttribute("data-card");
    const img = cardImg(card(nm));
    if (!img) return;
    if (hoverName !== nm) { hoverName = nm; hoverImg.src = img; }
    hoverEl.hidden = false;
    moveHover(ev);
  });
  document.addEventListener("mousemove", (ev) => { if (hoverName) moveHover(ev); });
  document.addEventListener("mouseout", (ev) => {
    const el = ev.target.closest("[data-card]");
    if (el && !el.contains(ev.relatedTarget)) hideHover();
  });
}

// Init
async function init() {
  if (!ROOT || !DATA_URL) return;
  if (TF_BOTS_URL && BOTS_URL) state.availableBots.push("blend");
  if (TF_BOTS_URL) state.availableBots.push("tf");
  if (BOTS_URL) state.availableBots.push("cc");
  state.availableBots.push("random");

  const [dataResp, rolesResp] = await Promise.all([
    fetch(DATA_URL),
    ROLES_URL ? fetch(ROLES_URL) : Promise.resolve(null),
  ]);
  if (!dataResp.ok) { $("rp-setup-err").textContent = S.rotisserie_bots_failed; return; }
  const payload = await dataResp.json();
  state.draft = payload.draft;
  state.cards = payload.cards || {};
  // Keep only cards actually belonging to this cube
  const copies = [...(state.draft.remaining || [])];
  for (const pool of Object.values(state.draft.pools || {})) copies.push(...pool);
  state.copies = copies;
  const inCube = new Set(copies);
  for (const k of Object.keys(state.cards)) if (!inCube.has(k)) delete state.cards[k];

  if (rolesResp?.ok) {
    state.roles = await rolesResp.json();
    const sel = $("rp-role-filter");
    if (sel && Array.isArray(state.roles.roles)) {
      for (const r of state.roles.roles) {
        const opt = document.createElement("option");
        opt.value = r.key;
        opt.textContent = r.label;
        sel.appendChild(opt);
      }
    }
  }

  $("rp-rounds").value = state.draft.rounds_total || 45;
  $("rp-double-after").checked = SLUG === "jol";

  $("rp-cfilter").innerHTML = COLOR_KEYS.map((k) => `<button type="button" class="rp-cbtn" data-c="${k}">${k}</button>`).join("");
  $("rp-cfilter").onclick = (ev) => {
    const b = ev.target.closest(".rp-cbtn");
    if (!b) return;
    const k = b.dataset.c;
    if (state.colors.has(k)) state.colors.delete(k); else state.colors.add(k);
    b.classList.toggle("active", state.colors.has(k));
    if (state.sim?.format === "rotisserie") {
      const remCounts = {};
      for (const n of state.sim.remaining) remCounts[n] = (remCounts[n] || 0) + 1;
      renderRotoGrid(remCounts, $("rp-peek").checked ? state.peekMap : null, state.peekMap);
    }
  };

  $("rp-format").onchange = renderSetup;
  $("rp-seats").onchange = renderSetup;
  $("rp-your-seat").onchange = renderSetup;
  $("rp-fill-btn").onclick = () => {
    const id = $("rp-fill-bot").value;
    const n = Number($("rp-seats").value);
    for (let i = 1; i <= n; i++) state.seatChoices[i] = id;
    renderSetup();
  };
  $("rp-start-btn").onclick = startDraft;
  $("rp-resume-btn").onclick = resumeDraft;
  $("rp-peek").onchange = () => renderActive();
  $("rp-topk").onchange = () => renderActive();
  $("rp-pack-sort").onchange = () => renderActive();
  $("rp-roto-sort").onchange = () => renderActive();
  $("rp-search").oninput = () => {
    if (state.sim?.format !== "rotisserie") return;
    const remCounts = {};
    for (const n of state.sim.remaining) remCounts[n] = (remCounts[n] || 0) + 1;
    renderRotoGrid(remCounts, $("rp-peek").checked ? state.peekMap : null, state.peekMap);
  };
  $("rp-show-taken").onchange = () => {
    if (state.sim?.format !== "rotisserie") return;
    const remCounts = {};
    for (const n of state.sim.remaining) remCounts[n] = (remCounts[n] || 0) + 1;
    renderRotoGrid(remCounts, $("rp-peek").checked ? state.peekMap : null, state.peekMap);
  };
  if ($("rp-role-filter")) {
    $("rp-role-filter").onchange = () => {
      if (state.sim?.format !== "rotisserie") return;
      const remCounts = {};
      for (const n of state.sim.remaining) remCounts[n] = (remCounts[n] || 0) + 1;
      renderRotoGrid(remCounts, $("rp-peek").checked ? state.peekMap : null, state.peekMap);
    };
  }
  $("rp-undo-btn").onclick = undo;
  $("rp-auto-btn").onclick = autoDraftRest;
  $("rp-stop-btn").onclick = () => { state.abort = true; };
  $("rp-decks-btn").onclick = openDecks;
  $("rp-new-btn").onclick = () => {
    state.abort = true;
    state.sim = null;
    $("rp-active").hidden = true;
    $("rp-setup").hidden = false;
    renderSetup();
  };
  document.querySelectorAll("[data-sb]").forEach((b) => {
    b.onclick = () => {
      state.sbTab = b.dataset.sb;
      document.querySelectorAll("[data-sb]").forEach((x) => x.classList.toggle("active", x === b));
      renderSidebar();
    };
  });
  $("rp-sb-sort").onchange = renderSidebar;
  $("rp-decks-close").onclick = () => { $("rp-decks-modal").hidden = true; };
  $("rp-decks-modal").onclick = (ev) => { if (ev.target === $("rp-decks-modal")) $("rp-decks-modal").hidden = true; };
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") $("rp-decks-modal").hidden = true; });

  renderSetup();
  renderSortSelects();
  updateModelNote();
}

init();
