// Practice rotisserie draft: you against bots, entirely in the browser. Every
// other seat is MtG Kubbur's DraftTransformer (rotisserie-tf-bot.js) read through
// its rotisserie layer, and always takes its highest-valued card. The draft has
// the real draft's seats and rounds; the one choice is which seat is yours. No
// backend state: a draft in progress is kept in localStorage under
// `rot-practice:<ns>state`. The rules live in rotisserie-practice-logic.js.

import * as L from "./rotisserie-practice-logic.js?v=1";
import * as T from "./rotisserie-tf-bot.js?v=2";

const S = window.STR;
const ROOT = document.querySelector(".rp-content");
const DATA_URL = ROOT?.dataset.rotData || "";
const NS = ROOT?.dataset.rotNs || "";
const SLUG = ROOT?.dataset.rotSlug || "";
const TF_BOTS_URL = ROOT?.dataset.rotTfBots || "";
const ROLES_URL = ROOT?.dataset.rotRoles || "";
const SAVE_KEY = `rot-practice:${NS}state`;
// The seat remembered on the status page (rotisserie.js), a player's name.
const ME_KEY = `rot-deck:${NS}last-player`;
// Rounds after which picks come in pairs, for a draft whose state file carries no
// `slots` (scripts/rotisserie/drafts.py `double_after`).
const DOUBLE_AFTER = { jol: 25 }[SLUG] ?? null;
const COLOR_KEYS = ["W", "U", "B", "R", "G", "M", "C", "L"];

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

const state = {
  draft: null,
  cards: {},
  copies: [],
  roles: null, // {roles: [{key, label}], cards: {name: [keys]}}
  model: null,
  sim: null,
  busy: false,
  abort: false,
  sbTab: "pool",
  colors: new Set(),
  // The model's ranks of the cards left for my pool, for the turn in `rankKey`.
  rankKey: null,
  ranks: null,
  copyTimer: null,
};

const card = (name) => state.cards[name] || { name, colors: [], cmc: 0, type_line: "", img_normal: "", img_small: "" };
const cardImg = (c) => c.img_normal || c.img_small || "";
const isLand = (c) => (c.type_line || "").toLowerCase().includes("land");

function colorBucket(c) {
  if (isLand(c)) return "L";
  const cols = c.color_identity?.length ? c.color_identity : (c.colors || []);
  if (!cols.length) return "C";
  if (cols.length > 1) return "M";
  return cols[0];
}

function pipsHtml(c) {
  const cols = c.color_identity?.length ? c.color_identity : (c.colors || []);
  if (!cols.length) return `<span class="rp-pips"><span class="rp-pip rp-pip-${isLand(c) ? "L" : "C"}"></span></span>`;
  return `<span class="rp-pips">${cols.map((x) => `<span class="rp-pip rp-pip-${x}"></span>`).join("")}</span>`;
}

function matchesColors(c, set) {
  if (!set.size) return true;
  const b = colorBucket(c);
  if (set.has(b)) return true;
  const cols = c.color_identity?.length ? c.color_identity : (c.colors || []);
  return b === "L" && cols.some((x) => set.has(x));
}

const seatLabel = (n) => fill(S.rotisserie_practice_seat_n, { n });

// Persistence
function saveSim() {
  if (!state.sim) { store.set(SAVE_KEY, null); return; }
  const { undo: _undo, ...slim } = state.sim;
  store.set(SAVE_KEY, JSON.stringify({ ...slim, log: slim.log.slice(-400) }));
}

// The saved draft, or null. A save this page cannot resume (an older shape, or
// cards the cube no longer holds) is dropped from storage.
function loadSavedSim() {
  const raw = store.get(SAVE_KEY);
  if (!raw) return null;
  let parsed = null;
  try { parsed = JSON.parse(raw); } catch { /* dropped below */ }
  if (!L.validSaved(parsed, (name) => name in state.cards, state.copies)) {
    store.set(SAVE_KEY, null);
    return null;
  }
  parsed.undo = [];
  return parsed;
}

// Setup
function renderSetup() {
  const n = state.draft.players.length;
  const ys = $("rp-your-seat");
  if (!ys.options.length) {
    ys.innerHTML = Array.from({ length: n }, (_, i) => `<option value="${i + 1}">${esc(seatLabel(i + 1))}</option>`).join("");
    const mine = state.draft.players.indexOf(store.get(ME_KEY) || "");
    ys.value = String(mine >= 0 ? mine + 1 : 1);
  }
  $("rp-setup-note").textContent = fill(S.rotisserie_practice_setup_note, { seats: n, rounds: state.draft.rounds_total });
  const saved = loadSavedSim();
  const resBtn = $("rp-resume-btn");
  resBtn.hidden = !(saved && !saved.done);
  if (!resBtn.hidden) {
    resBtn.textContent = fill(S.rotisserie_practice_resume, { info: `${saved.turn}/${saved.slots.length}` });
  }
}

function renderModelNote() {
  const m = state.model;
  if (!m) return;
  const num = (x) => `+${x.toFixed(2).replace(".", ",")}`;
  const parts = [`Transformer: ${m.version}`];
  if (m.roto) parts.push(fill(S.rotisserie_practice_layer, { fix: num(m.roto.offsets[1]), other: num(m.roto.offsets[2]) }));
  let note = fill(S.rotisserie_practice_model_note, { info: `${parts.join(" · ")}.` });
  if (m.unknown.length) note += ` ${fill(S.rotisserie_practice_unknown, { list: m.unknown.join("; ") })}`;
  $("rp-model-note").textContent = note;
}

function showActive() {
  state.rankKey = null;
  state.abort = false;
  $("rp-setup").hidden = true;
  $("rp-active").hidden = false;
}

async function startDraft() {
  if (!state.model) return;
  const nSeats = state.draft.players.length;
  const nRounds = state.draft.rounds_total;
  const published = Array.isArray(state.draft.slots) && state.draft.slots.length === nSeats * nRounds;
  state.sim = L.newDraft({
    nSeats,
    yourSeat: Number($("rp-your-seat").value),
    nRounds,
    doubleAfter: DOUBLE_AFTER,
    slots: published ? state.draft.slots : L.buildSlots(nSeats, nRounds, DOUBLE_AFTER),
    copies: state.copies,
  });
  saveSim();
  showActive();
  await advance(false);
}

async function resumeDraft() {
  const saved = loadSavedSim();
  if (!saved) { renderSetup(); return; }
  state.sim = saved;
  showActive();
  // A draft left while the bots were picking is saved at a bot's turn.
  await advance(false);
}

// Drafting
const myTurn = (d) => !d.done && d.slots[d.turn][1] === d.yourSeat - 1;

function snapshot() {
  const d = state.sim;
  return JSON.parse(JSON.stringify({ turn: d.turn, done: d.done, pools: d.pools, remaining: d.remaining, log: d.log, recent: d.recent }));
}

function pushUndo() {
  const d = state.sim;
  d.undo.push(snapshot());
  if (d.undo.length > 60) d.undo.shift();
}

function take(seat, name) {
  const d = state.sim;
  const [round] = d.slots[d.turn];
  d.remaining.splice(d.remaining.indexOf(name), 1);
  d.pools[seat].push(name);
  d.log.push({ tag: `R${round + 1}`, seat: seat + 1, card: name });
  d.turn += 1;
  if (d.turn >= d.slots.length || !d.remaining.length) d.done = true;
}

function undo() {
  const d = state.sim;
  if (!d || !d.undo.length || state.busy) return;
  Object.assign(d, d.undo.pop());
  state.rankKey = null;
  saveSim();
  renderActive();
}

async function pick(name) {
  const d = state.sim;
  if (!d || state.busy || !myTurn(d) || !d.remaining.includes(name)) return;
  pushUndo();
  take(d.yourSeat - 1, name);
  d.recent = [fill(S.rotisserie_practice_you_took, { card: name })];
  saveSim();
  await advance(false);
}

// The bots pick until it is my turn again; with `includeMe` the model picks for
// my seat too, to the end of the draft or until stopped.
async function advance(includeMe) {
  const d = state.sim;
  if (!d) return;
  state.busy = true;
  state.rankKey = null;
  const rec = [...d.recent];
  let steps = 0;
  try {
    while (state.sim === d && !d.done && !state.abort && (includeMe || !myTurn(d))) {
      const seat = d.slots[d.turn][1];
      const chosen = L.botPick(T, state.model, d.remaining, d.pools[seat]);
      take(seat, chosen);
      rec.push(fill(S.rotisserie_practice_seat_took, { seat: seat + 1, card: chosen }));
      steps += 1;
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
    if (state.sim === d) {
      saveSim();
      renderActive();
    }
  }
}

async function autoDraftRest() {
  const d = state.sim;
  if (!d || d.done || state.busy) return;
  state.abort = false;
  $("rp-auto-btn").hidden = true;
  $("rp-stop-btn").hidden = false;
  pushUndo();
  try {
    await advance(true);
  } finally {
    state.abort = false;
    $("rp-auto-btn").hidden = false;
    $("rp-stop-btn").hidden = true;
  }
  // Stopped at a bot's turn: the bots go on to my next turn, as they do on resume.
  if (state.sim === d && !d.done && !myTurn(d)) await advance(false);
}

// Rendering
function renderHeader() {
  const d = state.sim;
  if (!d) return;
  if (d.done) {
    $("rp-heading").textContent = S.rotisserie_practice_done;
    $("rp-sub").textContent = fill(S.rotisserie_practice_done_sub, { seats: d.nSeats, total: d.turn });
  } else {
    const [round, seat] = d.slots[d.turn];
    const isDouble = d.doubleAfter != null && round >= d.doubleAfter;
    const who = `${seatLabel(seat + 1)}${seat + 1 === d.yourSeat ? ` (${S.rotisserie_practice_you})` : ""}`;
    $("rp-heading").textContent = fill(S.rotisserie_practice_round_pick, { round: round + 1, pick: d.turn + 1, total: d.slots.length });
    $("rp-sub").textContent = [
      who,
      isDouble ? S.rotisserie_practice_double_tag : "",
      fill(S.rotisserie_practice_left, { n: d.remaining.length }),
      state.busy ? S.rotisserie_practice_thinking : "",
    ].filter(Boolean).join(" · ");
  }
  $("rp-undo-btn").disabled = !d.undo.length || state.busy;
  $("rp-auto-btn").disabled = d.done || state.busy;
  const tk = $("rp-ticker");
  tk.hidden = !d.recent.length;
  tk.textContent = d.recent.join("  ·  ");
}

// The model's rank of every card left, for my pool as it stands.
function currentRanks() {
  const d = state.sim;
  if (state.rankKey !== d.turn || !state.ranks) {
    const avail = [...new Set(d.remaining)];
    state.ranks = L.rankMap(avail, L.cardValues(T, state.model, avail, d.pools[d.yourSeat - 1]));
    state.rankKey = d.turn;
  }
  return state.ranks;
}

// With the model's ranking shown it is the default order; hidden, it is not on offer.
function renderSortSelect(peek) {
  const sel = $("rp-roto-sort");
  if (sel.dataset.peek === String(peek)) return;
  sel.dataset.peek = String(peek);
  const was = sel.value;
  const opts = [
    ["color", S.rotisserie_order_colour],
    ["cmc", S.rotisserie_cmc_label],
    ["name", S.rotisserie_sort_name],
  ];
  if (peek) opts.unshift(["model", S.rotisserie_practice_sort_model]);
  sel.innerHTML = opts.map(([v, label]) => `<option value="${v}">${esc(label)}</option>`).join("");
  sel.value = opts.some(([v]) => v === was) ? was : opts[0][0];
}

function tileHtml(name, { copyCount, taken, rank }) {
  const c = card(name);
  const img = cardImg(c);
  const ranked = rank !== undefined && !taken;
  const foot = ranked
    ? `<div class="rp-foot"><div class="rp-sline"><strong>${rank != null ? `#${rank}` : "—"}</strong><span class="rp-foot-name">${esc(name)}</span></div></div>`
    : `<div class="rp-foot"><div class="rp-foot-name">${esc(name)}</div></div>`;
  return `<div class="rp-card ${ranked && rank === 1 ? "top" : ""} ${taken ? "taken" : ""}" data-name="${esc(name)}" data-card="${esc(name)}">
    <div class="rp-card-img">
      ${img ? `<img src="${esc(img)}" alt="${esc(name)}" loading="lazy" />` : `<div class="rp-card-fb"><span>${esc(name)}</span><span class="rp-muted">${esc(c.type_line || "")}</span></div>`}
      ${copyCount > 1 ? `<span class="rp-copy">×${copyCount}</span>` : ""}
    </div>
    ${foot}
  </div>`;
}

function sortNames(names, mode, ranks) {
  const cmc = (n) => card(n).cmc || 0;
  const bucket = (n) => COLOR_KEYS.indexOf(colorBucket(card(n)));
  const rank = (n) => ranks?.[n] ?? Infinity;
  return names.sort((a, b) => {
    let d = 0;
    if (mode === "model") d = rank(a) - rank(b) || 0;
    else if (mode === "cmc") d = cmc(a) - cmc(b);
    else if (mode === "color") d = bucket(a) - bucket(b) || cmc(a) - cmc(b);
    return d || a.localeCompare(b);
  });
}

function renderActive() {
  const d = state.sim;
  if (!d) return;
  renderHeader();
  renderSidebar();
  const board = $("rp-board");
  if (d.done) {
    $("rp-roto-bar").hidden = true;
    $("rp-caveat").hidden = true;
    board.innerHTML = `<div class="rp-done-box">
      <div><strong>${esc(S.rotisserie_practice_done)}</strong> — <span class="rp-muted">${esc(S.rotisserie_practice_done_hint)}</span></div>
      <div class="rp-inline">
        <button type="button" id="rp-done-decks" class="rp-btn-primary">${esc(S.rotisserie_practice_decks)}</button>
        <button type="button" id="rp-done-copy" class="rot-clear-btn">${esc(S.rotisserie_practice_copy)}</button>
      </div>
    </div>`;
    $("rp-done-decks").onclick = openDecks;
    $("rp-done-copy").onclick = () => {
      navigator.clipboard?.writeText(d.pools[d.yourSeat - 1].join("\n"));
      const btn = $("rp-done-copy");
      btn.textContent = S.rotisserie_practice_copied;
      clearTimeout(state.copyTimer);
      state.copyTimer = setTimeout(() => { btn.textContent = S.rotisserie_practice_copy; }, 1600);
    };
    return;
  }
  $("rp-roto-bar").hidden = false;
  renderGrid();
}

function renderGrid() {
  const d = state.sim;
  if (!d || d.done) return;
  const peek = $("rp-peek").checked;
  $("rp-caveat").hidden = !peek;
  renderSortSelect(peek);
  const ranks = peek ? currentRanks() : null;
  const left = {};
  for (const n of d.remaining) left[n] = (left[n] || 0) + 1;
  const q = $("rp-search").value.trim().toLowerCase();
  const showTaken = $("rp-show-taken").checked;
  const role = $("rp-role-filter")?.value || "";
  const names = Object.keys(state.cards).filter((n) => {
    if (!showTaken && !(left[n] > 0)) return false;
    const c = card(n);
    if (q && !n.toLowerCase().includes(q) && !(c.type_line || "").toLowerCase().includes(q)) return false;
    if (!matchesColors(c, state.colors)) return false;
    if (role && !(state.roles?.cards?.[n] || []).includes(role)) return false;
    return true;
  });
  sortNames(names, $("rp-roto-sort").value, ranks);
  $("rp-shown").textContent = fill(S.rotisserie_practice_shown, { n: names.length });
  const board = $("rp-board");
  board.innerHTML = `<div class="rp-grid compact">${names.map((n) =>
    tileHtml(n, { copyCount: left[n] || 0, taken: !(left[n] > 0), rank: ranks ? ranks[n] ?? null : undefined })
  ).join("")}</div>`;
  board.querySelector(".rp-grid").onclick = (ev) => {
    const el = ev.target.closest(".rp-card");
    if (el && !el.classList.contains("taken")) { hideHover(); pick(el.dataset.name); }
  };
}

function curveHtml(pool) {
  const bins = [0, 0, 0, 0, 0, 0, 0];
  for (const n of pool) {
    const c = card(n);
    if (isLand(c)) continue;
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
  const pool = d.pools[d.yourSeat - 1];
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
    const lands = pool.filter((n) => isLand(card(n))).length;
    return `<div class="rp-deck-col ${isYou ? "you" : ""}">
      <h4><span>${esc(seatLabel(s + 1))}${isYou ? ` (${esc(S.rotisserie_practice_you)})` : ""}</span><span class="rp-muted rp-mono" style="font-weight:400;font-size:0.72rem;">${pool.length} (${lands}L)</span></h4>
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
  if (!ROOT || !DATA_URL || !TF_BOTS_URL) return;
  const fail = () => { $("rp-setup-status").textContent = ""; $("rp-setup-err").textContent = S.rotisserie_bots_failed; };
  $("rp-setup-status").textContent = S.rotisserie_practice_loading;
  let dataResp, rolesResp, modelResp;
  try {
    [dataResp, rolesResp, modelResp] = await Promise.all([
      fetch(DATA_URL),
      ROLES_URL ? fetch(ROLES_URL) : Promise.resolve(null),
      fetch(TF_BOTS_URL),
    ]);
  } catch { fail(); return; }
  if (!dataResp.ok || !modelResp.ok) { fail(); return; }
  let payload;
  try { payload = await dataResp.json(); } catch { fail(); return; }
  state.draft = payload.draft;
  state.cards = payload.cards || {};
  // Keep only the cards of this cube, one entry per copy.
  const copies = [...(state.draft.remaining || [])];
  for (const pool of Object.values(state.draft.pools || {})) copies.push(...pool);
  state.copies = copies;
  const inCube = new Set(copies);
  for (const k of Object.keys(state.cards)) if (!inCube.has(k)) delete state.cards[k];
  try { state.model = T.parseTfModel(await modelResp.arrayBuffer()); } catch { fail(); return; }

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

  $("rp-cfilter").innerHTML = COLOR_KEYS.map((k) => `<button type="button" class="rp-cbtn" data-c="${k}">${k}</button>`).join("");
  $("rp-cfilter").onclick = (ev) => {
    const b = ev.target.closest(".rp-cbtn");
    if (!b) return;
    const k = b.dataset.c;
    if (state.colors.has(k)) state.colors.delete(k); else state.colors.add(k);
    b.classList.toggle("active", state.colors.has(k));
    renderGrid();
  };

  $("rp-start-btn").onclick = startDraft;
  $("rp-resume-btn").onclick = resumeDraft;
  $("rp-peek").onchange = () => {
    // Showing the ranking sorts by it; hiding it falls back to the first order left.
    if ($("rp-peek").checked) { renderSortSelect(true); $("rp-roto-sort").value = "model"; }
    renderGrid();
  };
  $("rp-roto-sort").onchange = renderGrid;
  $("rp-search").oninput = renderGrid;
  $("rp-show-taken").onchange = renderGrid;
  if ($("rp-role-filter")) $("rp-role-filter").onchange = renderGrid;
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
  renderModelNote();
  $("rp-setup-status").textContent = "";
  $("rp-start-btn").disabled = false;
}

init();
