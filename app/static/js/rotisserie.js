// Rotisserie draft page — one fetch of /data/rotisserie, then render status,
// whose turn is coming, per-player pools, the remaining pool browser and the
// pick log. Picks the visitor adds by hand between sheet syncs are laid over
// the published state (rotisserie-logic.js); the opt-in bot panel loads its
// model only when switched on (rotisserie-bots.js), and the site's own pick
// model only when the card list is sorted by it (rotisserie-tf-bot.js).
import { applyLocal, comboStatus, groupQueue, takenBy, turnInfo, upcoming } from "./rotisserie-logic.js?v=3";

const S = window.STR;
const ROOT = document.querySelector(".rot-content");
const NS = ROOT?.dataset.rotNs || "";
const BOTS_URL = ROOT?.dataset.rotBots || "";
const ELO_URL = ROOT?.dataset.rotElo || "";
const TF_BOTS_URL = ROOT?.dataset.rotTfBots || "";
const ROLES_URL = ROOT?.dataset.rotRoles || "";
const COMBOS_URL = ROOT?.dataset.rotCombos || "";

// localStorage can throw (private mode, blocked storage); the page works
// without it, it just forgets.
const store = {
  get(key) {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  },
  set(key, value) {
    try {
      if (value === null) localStorage.removeItem(key);
      else localStorage.setItem(key, value);
    } catch {
      /* forget */
    }
  },
};
// Shared with the deckbuilder, so choosing yourself once covers both pages.
const ME_KEY = `rot-deck:${NS}last-player`;
const LOCAL_KEY = `rot-local:${NS}`;
const BOTS_KEY = `rot-bots:${NS}`;

const fill = (template, values) => String(template).replace(/\{(\w+)\}/g, (_, k) => values[k] ?? "");

const els = {
  status: document.getElementById("rot-status"),
  me: document.getElementById("rot-me"),
  local: document.getElementById("rot-local"),
  bots: document.getElementById("rot-bots"),
  roleFilter: document.getElementById("rot-role-filter"),
  combos: document.getElementById("rot-combos"),
  pools: document.getElementById("rot-pools"),
  poolOrder: document.getElementById("rot-pool-order"),
  remaining: document.getElementById("rot-remaining"),
  log: document.getElementById("rot-log"),
  search: document.getElementById("rot-search"),
  colourFilters: document.getElementById("rot-colour-filters"),
  cmcFilters: document.getElementById("rot-cmc-filters"),
  typeFilter: document.getElementById("rot-type-filter"),
  sort: document.getElementById("rot-sort"),
  clear: document.getElementById("rot-clear"),
  lightbox: document.getElementById("rot-lightbox"),
};

let published = null; // the state as the site serves it
let draft = null; // published + the visitor's local picks; what everything renders
let local = []; // [{slot, card}], see applyLocal
let queue = []; // upcoming picks, in order
let me = "";
let cards = {};
let fetchedAt = 0;
let elo = null; // card name -> Cube Cobra Elo, when the draft has that file
let roles = null; // {roles: [{key, label}], cards: {name: [keys]}}, when the draft has that file
let combos = null; // [{id, name, what, pieces: [{label, any: [names]}]}], likewise

const esc = (s) =>
  String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

// ── Colour grouping ──
// pip: mana-font glyph for the filter buttons; mana-pip-* colour classes are
// the same ones the site chrome uses, so dark mode is already handled.
const COLOUR_GROUPS = [
  { key: "W", label: () => S.colour_w, pip: "ms-w mana-pip-w" },
  { key: "U", label: () => S.colour_u, pip: "ms-u mana-pip-u" },
  { key: "B", label: () => S.colour_b, pip: "ms-b mana-pip-b" },
  { key: "R", label: () => S.colour_r, pip: "ms-r mana-pip-r" },
  { key: "G", label: () => S.colour_g, pip: "ms-g mana-pip-g" },
  { key: "GOLD", label: () => S.colour_gold, pip: "ms-multicolor rot-pip-gold" },
  { key: "C", label: () => S.colour_colourless, pip: "ms-c" },
  { key: "LAND", label: () => S.colour_land, pip: "ms-land" },
];
const COLOUR_ORDER = new Map(COLOUR_GROUPS.map((g, i) => [g.key, i]));

// Only the front face decides whether a double-faced card is a land: a
// player identifies the card by its front (Legion's Landing is a white
// enchantment that happens to flip into a land, not a land itself), and this
// must agree with primaryType()'s front-face reading below.
function frontFaceTypeLine(card) {
  return (card?.type_line || "").split(" // ")[0];
}

// Order matters: lands first so a mana-producing dual is not filed under Gold.
function colourGroup(card) {
  if (!card) return "C";
  if (frontFaceTypeLine(card).includes("Land")) return "LAND";
  const colours = card.colors || [];
  if (colours.length === 0) return "C";
  if (colours.length > 1) return "GOLD";
  return colours[0];
}

// ── Card types ──
// Ordered: the first match wins, so "Artifact Creature" files under Creature
// and "Land" only catches cards with no other permanent type.
const TYPES = [
  { key: "Creature", label: () => S.type_creature },
  { key: "Planeswalker", label: () => S.type_planeswalker },
  { key: "Battle", label: () => S.type_battle },
  { key: "Instant", label: () => S.type_instant },
  { key: "Sorcery", label: () => S.type_sorcery },
  { key: "Enchantment", label: () => S.type_enchantment },
  { key: "Artifact", label: () => S.type_artifact },
  { key: "Land", label: () => S.type_land },
];

function primaryType(card) {
  const line = frontFaceTypeLine(card);
  return TYPES.find((t) => line.includes(t.key))?.key || "";
}

// ── Sort comparators ──
const byName = (a, b) => String(a.name).localeCompare(String(b.name), "is");
const byCurve = (a, b) => (a.card?.cmc ?? 0) - (b.card?.cmc ?? 0) || byName(a, b);
const byColour = (a, b) =>
  COLOUR_ORDER.get(colourGroup(a.card)) - COLOUR_ORDER.get(colourGroup(b.card)) || byCurve(a, b);

// Everything past six mana shares one curve bucket; nobody needs a column per
// Emrakul-priced spell.
const cmcBucket = (card) => Math.min(Math.floor(card?.cmc ?? 0), 7);

// ── Pool grouping modes ──
// Each mode returns the pool as ordered, non-empty {label, entries} columns.
const POOL_ORDERS = [
  { key: "colour", label: () => S.rotisserie_order_colour },
  { key: "curve", label: () => S.rotisserie_order_curve },
  { key: "creature", label: () => S.rotisserie_order_creature },
  { key: "type", label: () => S.rotisserie_order_type },
];
let poolOrder = "colour";

function bucketBy(entries, keyFn, buckets) {
  const map = new Map(buckets.map((b) => [b.key, []]));
  const rest = [];
  for (const entry of entries) {
    const list = map.get(keyFn(entry));
    if (list) list.push(entry);
    else rest.push(entry);
  }
  return { map, rest };
}

function groupPool(entries, mode) {
  if (mode === "curve") {
    // Lands sit outside the curve: their cmc 0 says nothing about when a
    // player casts spells, so they get their own trailing column.
    const spells = entries.filter((e) => colourGroup(e.card) !== "LAND");
    const lands = entries.filter((e) => colourGroup(e.card) === "LAND");
    const buckets = [0, 1, 2, 3, 4, 5, 6, 7].map((n) => ({
      key: n,
      label: n === 7 ? "7+" : String(n),
      entries: spells.filter((e) => cmcBucket(e.card) === n).sort(byColour),
    }));
    buckets.push({ label: S.colour_land, entries: lands.sort(byColour) });
    return buckets.filter((b) => b.entries.length > 0);
  }

  if (mode === "creature") {
    const groups = [
      { test: (e) => primaryType(e.card) === "Creature", label: S.type_creature },
      {
        test: (e) => colourGroup(e.card) !== "LAND",
        label: S.type_noncreature,
      },
      { test: () => true, label: S.colour_land },
    ];
    const out = [];
    let pool = entries.slice();
    for (const g of groups) {
      const hit = pool.filter(g.test);
      pool = pool.filter((e) => !g.test(e));
      if (hit.length > 0) out.push({ label: g.label, entries: hit.sort(byCurve) });
    }
    return out;
  }

  if (mode === "type") {
    const { map, rest } = bucketBy(entries, (e) => primaryType(e.card), TYPES);
    const out = TYPES.filter((t) => map.get(t.key).length > 0).map((t) => ({
      label: t.label(),
      entries: map.get(t.key).sort(byCurve),
    }));
    if (rest.length > 0) out.push({ label: S.type_other, entries: rest.sort(byCurve) });
    return out;
  }

  // Default: colour columns, curve-sorted within each.
  const { map, rest } = bucketBy(entries, (e) => colourGroup(e.card), COLOUR_GROUPS);
  const out = COLOUR_GROUPS.filter((g) => map.get(g.key).length > 0).map((g) => ({
    label: g.label(),
    entries: map.get(g.key).sort(byCurve),
  }));
  if (rest.length > 0) out.push({ label: S.type_other, entries: rest.sort(byCurve) });
  return out;
}

// ── Card tile ──
function cardTile({ name, card }) {
  const src = card?.img_small || "";
  const full = card?.img_normal || "";
  const label = card?.name || name;
  if (!src) {
    return `<div class="rot-card rot-card-missing">${esc(label)}</div>`;
  }
  return `<img class="rot-card" loading="lazy" decoding="async"
     src="${esc(src)}" data-full="${esc(full)}" alt="${esc(label)}" title="${esc(label)}"
     tabindex="0" role="button" />`;
}

// ── 1. Status header ──
function renderStatus() {
  const lastSeen = draft.log?.[0]?.first_seen;
  const next = draft.next_player
    ? `<div class="stat"><span class="stat-label">${esc(S.rotisserie_next)}</span>
         <span class="stat-value rot-next">${esc(draft.next_player)}</span></div>`
    : `<div class="stat"><span class="stat-value">${esc(S.rotisserie_done)}</span></div>`;

  els.status.innerHTML = `
    <div class="player-summary">
      <div class="stat">
        <span class="stat-label">${esc(S.rotisserie_round)}</span>
        <span class="stat-value">${draft.current_round} ${esc(S.rotisserie_of)} ${draft.rounds_total}</span>
      </div>
      <div class="stat">
        <span class="stat-label">${esc(S.rotisserie_picks)}</span>
        <span class="stat-value">${draft.picks_made} ${esc(S.rotisserie_of)} ${draft.picks_total}</span>
      </div>
      ${next}
      ${
        lastSeen
          ? `<div class="stat"><span class="stat-label">${esc(S.rotisserie_last_seen)}</span>
               <span class="stat-value">${esc(fmtSeen(lastSeen))}</span></div>`
          : ""
      }
      ${
        draft.generated_at
          ? `<div class="stat"><span class="stat-label">${esc(S.rotisserie_updated)}</span>
               <span class="stat-value">${esc(fmtSeen(draft.generated_at))}</span></div>`
          : ""
      }
    </div>`;
}

// ── 1b. My seat and the turns coming up ──
// A draft-order question the sheet answers only by counting cells: how many
// cards go before I pick again. Counted in picks, not players, because after
// the double-pick switch one player's turn is two cards (four at the ends).
const QUEUE_SHOWN = 24;

function renderMe() {
  const options = [`<option value="">${esc(S.rotisserie_me_none)}</option>`]
    .concat(draft.players.map((p) => `<option value="${esc(p)}"${p === me ? " selected" : ""}>${esc(p)}</option>`))
    .join("");

  let turn = "";
  if (me && queue.length > 0) {
    const info = turnInfo(queue, me);
    const parts = [];
    if (info.now > 0) parts.push(fill(S.rotisserie_turn_now, { n: info.now }));
    if (info.next) parts.push(fill(S.rotisserie_turn_wait, { n: info.between.length }));
    else if (info.now === 0) parts.push(S.rotisserie_turn_done);
    turn = `<p class="rot-turn${info.now > 0 ? " is-now" : ""}">${esc(parts.join(" · "))}</p>`;
  }

  const chips = groupQueue(queue.slice(0, QUEUE_SHOWN))
    .map(
      (g) =>
        `<li class="${g.player === me ? "is-me" : ""}">${esc(g.player)}${g.n > 1 ? ` <b>×${g.n}</b>` : ""}</li>`,
    )
    .join("");

  els.me.innerHTML = `
    <label class="rot-me-pick">${esc(S.rotisserie_me_label)}
      <select id="rot-me-select" class="mtg-select">${options}</select></label>
    ${turn}
    ${chips ? `<div class="rot-queue"><span>${esc(S.rotisserie_queue_label)}</span><ol>${chips}</ol></div>` : ""}`;
}

// ── 1c. Picks the sheet sync has not caught up with ──
// The site reads the sheet every half hour. In between, the visitor can add
// the cards picked since; they go to whoever is next in the real order and
// live only in this browser. Everything on the page, bots included, then
// works from the adjusted state.
function saveLocal() {
  store.set(LOCAL_KEY, local.length > 0 ? JSON.stringify(local) : null);
}

function loadLocal() {
  try {
    const parsed = JSON.parse(store.get(LOCAL_KEY) || "[]");
    return Array.isArray(parsed) ? parsed.filter((e) => Number.isInteger(e?.slot) && typeof e?.card === "string") : [];
  } catch {
    return [];
  }
}

function renderLocal(message = "") {
  const wasOpen = els.local.querySelector("details")?.open;
  const open = wasOpen || local.length > 0 ? " open" : "";
  const names = [...new Set(draft.remaining)].sort((a, b) => a.localeCompare(b, "is"));
  const next = queue[0]?.player;
  const rows = draft.log
    .filter((e) => e.local)
    .reverse()
    .map((e) => `<li><b>${esc(e.player)}</b> ${esc(cards[e.card]?.name || e.card)}</li>`)
    .join("");

  els.local.innerHTML = `<details class="rot-local"${open}>
      <summary>${esc(S.rotisserie_local_title)}${local.length > 0 ? ` <b>(${local.length})</b>` : ""}</summary>
      <p class="rot-help">${esc(S.rotisserie_local_help)}</p>
      ${
        next
          ? `<form id="rot-local-form" class="rot-local-form">
               <span>${esc(S.rotisserie_next)}: <b>${esc(next)}</b></span>
               <input id="rot-local-input" list="rot-local-names" autocomplete="off"
                 placeholder="${esc(S.rotisserie_local_placeholder)}" aria-label="${esc(S.rotisserie_local_placeholder)}" />
               <datalist id="rot-local-names">${names.map((n) => `<option value="${esc(n)}"></option>`).join("")}</datalist>
               <button type="submit" class="rot-clear-btn">${esc(S.rotisserie_local_add)}</button>
             </form>`
          : ""
      }
      ${message ? `<p class="rot-local-msg" role="status">${esc(message)}</p>` : ""}
      ${rows ? `<ol class="rot-local-list">${rows}</ol>` : ""}
      ${
        local.length > 0
          ? `<div class="rot-local-actions">
               <button type="button" class="rot-clear-btn" data-local="undo">${esc(S.rotisserie_local_undo)}</button>
               <button type="button" class="rot-clear-btn" data-local="clear">${esc(S.rotisserie_local_clear)}</button>
             </div>`
          : ""
      }
    </details>`;
}

function addLocalPick(text) {
  const wanted = text.trim().toLowerCase();
  if (!wanted || queue.length === 0) return;
  const card = draft.remaining.find((n) => n.toLowerCase() === wanted);
  if (!card) {
    renderLocal(S.rotisserie_local_missing);
    document.getElementById("rot-local-input")?.focus();
    return;
  }
  local.push({ slot: queue[0].slot, card });
  refresh();
  document.getElementById("rot-local-input")?.focus();
}

function initSeatAndLocal() {
  els.me.addEventListener("change", (ev) => {
    if (ev.target.id !== "rot-me-select") return;
    me = ev.target.value;
    store.set(ME_KEY, me || null);
    renderMe();
    buildSortOptions(); // the CubeGPT sort is named after the seat
    renderRemaining();
    renderCombos();
    renderBots();
  });
  els.local.addEventListener("submit", (ev) => {
    ev.preventDefault();
    addLocalPick(document.getElementById("rot-local-input")?.value || "");
  });
  els.local.addEventListener("click", (ev) => {
    const action = ev.target.closest?.("button[data-local]")?.dataset.local;
    if (!action) return;
    local = action === "undo" ? local.slice(0, -1) : [];
    refresh();
  });
}

// The sheet carries no timestamps, so this is when the sync job first observed
// the pick — never presented as when the player actually made it.
function fmtSeen(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getDate())}.${p(d.getMonth() + 1)}. ${p(d.getHours())}:${p(d.getMinutes())}`;
}

// ── 2. Player pools ──
function buildPoolOrderControl() {
  els.poolOrder.innerHTML = POOL_ORDERS.map(
    (o) => `<option value="${o.key}">${esc(o.label())}</option>`,
  ).join("");
  els.poolOrder.value = poolOrder;
  els.poolOrder.addEventListener("change", () => {
    poolOrder = els.poolOrder.value;
    renderPools();
  });
}

function renderPools() {
  els.pools.innerHTML = draft.players
    .map((player) => {
      const names = draft.pools[player] || [];
      if (names.length === 0) {
        return `<section class="rot-pool">
            <h3 class="rot-pool-name">${esc(player)} <span class="rot-pool-count">0</span></h3>
            <p class="empty-state">${esc(S.rotisserie_no_cards)}</p>
          </section>`;
      }
      const entries = names.map((name) => ({ name, card: cards[name] }));
      const columns = groupPool(entries, poolOrder)
        .map(
          (g) => `<div class="rot-col">
              <div class="rot-col-head">${esc(g.label)} <span>${g.entries.length}</span></div>
              <div class="rot-stack">${g.entries.map(cardTile).join("")}</div>
            </div>`,
        )
        .join("");
      return `<section class="rot-pool">
          <h3 class="rot-pool-name">${esc(player)}
            <span class="rot-pool-count">${names.length} ${esc(S.rotisserie_cards_count)}</span>
          </h3>
          <div class="rot-cols">${columns}</div>
        </section>`;
    })
    .join("");
}

// ── Lightbox ──
// Delegated listeners (not per-tile handlers) so this keeps scaling once
// Task 9 adds hundreds more tiles to the page.
function initLightbox() {
  let opener = null;

  function openLightbox(img) {
    opener = img;
    const lbImg = els.lightbox.querySelector("img");
    lbImg.src = img.dataset.full;
    lbImg.alt = img.alt;
    els.lightbox.hidden = false;
  }

  function closeLightbox() {
    if (els.lightbox.hidden) return;
    els.lightbox.hidden = true;
    // Return keyboard focus to whichever tile opened the lightbox, rather
    // than dropping the user back at the top of the document.
    if (opener) opener.focus();
    opener = null;
  }

  document.addEventListener("click", (ev) => {
    const img = ev.target.closest?.("img.rot-card");
    if (img && img.dataset.full) {
      openLightbox(img);
      return;
    }
    closeLightbox();
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      closeLightbox();
      return;
    }
    const img = ev.target.closest?.("img.rot-card");
    if (!img) return;
    if (ev.key === "Enter" || ev.key === " ") {
      // Space would otherwise scroll the page for a focused, non-native
      // "button" element.
      ev.preventDefault();
      if (img.dataset.full) openLightbox(img);
    }
  });
}

// ── 3. Remaining pool browser ──
const filters = { text: "", colours: new Set(), cmc: new Set(), type: "", role: "" };

// Three sorts depend on data that may not be there: Elo needs the draft's Elo
// file, "what the bots would take for this pool" needs the bot panel on and
// its model loaded, and CubeGPT needs the draft to have the site's own model.
// `when` hides a sort until it can work. A card without a value (a custom
// card under Elo, a card the model has no row for under CubeGPT) sorts last.
const byValue = (value) => (a, b) => (value(b.name) ?? -Infinity) - (value(a.name) ?? -Infinity) || byName(a, b);

// CubeGPT: the site's own pick model, the one the practice page drafts with.
// Its value of a card depends on the cards held, so the sort is for the
// remembered seat's pool, or for an empty pool when no seat is chosen. The
// model is fetched the first time the sort is chosen; until it is there the
// list stays in curve order. A sort order only: no number is shown. A fetch
// that fails puts the list back in curve order and says so until the sort
// menu is next used; choosing CubeGPT again tries again.
const gpt = { lib: null, logic: null, model: null, loading: false, failed: false, fit: null, fitKey: null };

async function ensureGpt() {
  if (gpt.model || gpt.loading) return;
  gpt.loading = true;
  try {
    const [lib, logic, resp] = await Promise.all([
      import("./rotisserie-tf-bot.js?v=2"),
      import("./rotisserie-practice-logic.js?v=1"),
      fetch(TF_BOTS_URL),
    ]);
    if (!resp.ok) throw new Error(String(resp.status));
    const model = lib.parseTfModel(await resp.arrayBuffer());
    gpt.lib = lib;
    gpt.logic = logic;
    gpt.model = model;
  } catch (err) {
    console.error(err);
    gpt.failed = true;
    if (remainingSort === "gpt") {
      remainingSort = "curve";
      els.sort.value = remainingSort;
    }
  }
  gpt.loading = false;
  renderRemaining();
}

// name -> value for the seat's pool, for every card of the cube: a card that
// comes back when a local pick is undone then has its value already.
function gptFit() {
  if (!gpt.model) return null;
  const pool = me ? draft.pools[me] || [] : [];
  const key = JSON.stringify([me, pool]);
  if (key !== gpt.fitKey) {
    const names = [...new Set([...draft.remaining, ...Object.values(draft.pools).flat()])];
    const values = gpt.logic.cardValues(gpt.lib, gpt.model, names, pool);
    gpt.fit = new Map(names.map((name, i) => [name, values[i]]));
    gpt.fitKey = key;
  }
  return gpt.fit;
}

// What the list says under its count: that the fetch failed, or, while the
// CubeGPT sort is chosen, that the model is on its way or what its order means.
// The cards still to take that the model has no value for are named, since
// last place would otherwise read as the model's opinion of them.
function gptLine() {
  if (gpt.failed) return `<p class="rot-help">${esc(S.rotisserie_bots_failed)}</p>`;
  if (remainingSort !== "gpt") return "";
  if (!gpt.model) return `<p class="rot-help">${esc(S.rotisserie_practice_loading)}</p>`;
  const left = new Set(draft.remaining);
  const unknown = gpt.model.unknown.filter((name) => left.has(name));
  const note = unknown.length > 0 ? ` ${fill(S.rotisserie_gpt_unknown, { list: unknown.join("; ") })}` : "";
  return `<p class="rot-help">${esc(S.rotisserie_practice_caveat + note)}</p>`;
}

const SORTS = [
  { key: "curve", label: () => S.rotisserie_order_curve, cmp: byCurve },
  { key: "name", label: () => S.rotisserie_sort_name, cmp: byName },
  { key: "colour", label: () => S.rotisserie_order_colour, cmp: byColour },
  { key: "elo", label: () => S.rotisserie_sort_elo, cmp: byValue((n) => elo?.[n]), when: () => elo !== null },
  {
    key: "bots",
    label: () => `${S.rotisserie_sort_bots}: ${bots.seat}`,
    cmp: byValue((n) => bots.fit?.get(n)),
    when: () => bots.on && bots.fit !== null,
  },
  {
    key: "gpt",
    label: () => (me ? `${S.rotisserie_sort_gpt}: ${me}` : S.rotisserie_sort_gpt),
    cmp: byValue((n) => gpt.fit?.get(n)),
    when: () => Boolean(TF_BOTS_URL),
  },
];
let remainingSort = "curve";

// Rebuild the sort menu from the sorts that can work right now; a chosen sort
// that stopped being available falls back to the curve.
function buildSortOptions() {
  const usable = SORTS.filter((s) => !s.when || s.when());
  if (!usable.some((s) => s.key === remainingSort)) remainingSort = "curve";
  els.sort.innerHTML = usable
    .map((s) => `<option value="${s.key}">${esc(S.rotisserie_order_label)}: ${esc(s.label())}</option>`)
    .join("");
  els.sort.value = remainingSort;
}

function matchesFilters({ name, card }) {
  if (filters.text) {
    const haystack = `${name} ${card?.name || ""}`.toLowerCase();
    if (!haystack.includes(filters.text)) return false;
  }
  if (filters.colours.size > 0 && !filters.colours.has(colourGroup(card))) return false;
  if (filters.cmc.size > 0 && !filters.cmc.has(cmcBucket(card))) return false;
  if (filters.type && primaryType(card) !== filters.type) return false;
  if (filters.role && !hasRole(name, filters.role)) return false;
  return true;
}

// Roles say what a card does (counterspell, tutor, reanimation…), from a small
// per-draft file. A card can have several. They are a way to find
// alternatives, not a rating: nothing here says which card is better.
const hasRole = (name, role) => Boolean(roles?.cards?.[name]?.includes(role));

function roleCountLine() {
  if (!filters.role || !roles) return "";
  const label = roles.roles.find((r) => r.key === filters.role)?.label || filters.role;
  const open = draft.remaining.filter((n) => hasRole(n, filters.role)).length;
  const mine = me ? (draft.pools[me] || []).filter((n) => hasRole(n, filters.role)).length : 0;
  const counts = me
    ? fill(S.rotisserie_role_count_me, { mine, open })
    : fill(S.rotisserie_role_count, { open });
  return `<p class="rot-role-count"><b>${esc(label)}</b> · ${esc(counts)}</p>`;
}

function filtersActive() {
  return Boolean(filters.text || filters.colours.size || filters.cmc.size || filters.type || filters.role);
}

function clearFilters() {
  filters.text = "";
  filters.colours.clear();
  filters.cmc.clear();
  filters.type = "";
  filters.role = "";
  els.search.value = "";
  els.typeFilter.value = "";
  if (els.roleFilter) els.roleFilter.value = "";
  for (const btn of document.querySelectorAll(".rot-colour-btn, .rot-cmc-btn")) {
    btn.setAttribute("aria-pressed", "false");
  }
}

function buildFilterControls() {
  els.colourFilters.innerHTML = COLOUR_GROUPS.map(
    (g) =>
      `<button type="button" class="rot-colour-btn" data-colour="${g.key}"
         aria-pressed="false" aria-label="${esc(g.label())}" title="${esc(g.label())}">
         <i class="ms ${g.pip}" aria-hidden="true"></i></button>`,
  ).join("");

  // Mana value buttons: 0–6 and a shared 7+ bucket, multi-select like colours.
  els.cmcFilters.innerHTML = [0, 1, 2, 3, 4, 5, 6, 7]
    .map(
      (n) =>
        `<button type="button" class="rot-cmc-btn" data-cmc="${n}"
           aria-pressed="false">${n === 7 ? "7+" : n}</button>`,
    )
    .join("");

  els.typeFilter.innerHTML =
    `<option value="">${esc(S.rotisserie_type_all)}</option>` +
    TYPES.map((t) => `<option value="${t.key}">${esc(t.label())}</option>`).join("");

  buildSortOptions();

  els.colourFilters.addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-colour]");
    if (!btn) return;
    const key = btn.dataset.colour;
    const on = filters.colours.has(key);
    if (on) filters.colours.delete(key);
    else filters.colours.add(key);
    btn.setAttribute("aria-pressed", String(!on));
    renderRemaining(true);
  });

  els.cmcFilters.addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-cmc]");
    if (!btn) return;
    const key = Number(btn.dataset.cmc);
    const on = filters.cmc.has(key);
    if (on) filters.cmc.delete(key);
    else filters.cmc.add(key);
    btn.setAttribute("aria-pressed", String(!on));
    renderRemaining(true);
  });

  els.typeFilter.addEventListener("change", () => {
    filters.type = els.typeFilter.value;
    renderRemaining(true);
  });

  if (els.roleFilter) {
    if (roles) {
      els.roleFilter.innerHTML =
        `<option value="">${esc(S.rotisserie_role_all)}</option>` +
        roles.roles.map((r) => `<option value="${esc(r.key)}">${esc(r.label)}</option>`).join("");
      els.roleFilter.addEventListener("change", () => {
        filters.role = els.roleFilter.value;
        renderRemaining(true);
      });
    } else {
      els.roleFilter.hidden = true;
    }
  }

  els.sort.addEventListener("change", () => {
    remainingSort = els.sort.value;
    gpt.failed = false; // the failure line has been read; choosing CubeGPT again retries
    renderRemaining(true);
  });

  els.clear.addEventListener("click", () => {
    clearFilters();
    renderRemaining(true);
  });

  let debounce;
  els.search.addEventListener("input", () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => {
      filters.text = els.search.value.trim().toLowerCase();
      renderRemaining(true);
    }, 120);
  });
}

// forceOpen: any filter/sort interaction expands the browser, otherwise typing
// a search into the collapsed <details> would appear to do nothing.
function renderRemaining(forceOpen = false) {
  const entries = draft.remaining.map((name) => ({ name, card: cards[name] }));
  const shown = entries.filter(matchesFilters);
  let sort = SORTS.find((s) => s.key === remainingSort);
  if (remainingSort === "gpt") {
    if (gptFit() === null) {
      sort = null; // curve order while the model is on its way
      ensureGpt();
    }
  }
  shown.sort(sort?.cmp || byCurve);

  els.clear.hidden = !filtersActive();

  const summary = `${shown.length} / ${entries.length} ${esc(S.rotisserie_cards_count)}`;
  const body =
    gptLine() +
    roleCountLine() +
    takenLines() +
    (shown.length === 0
      ? `<p class="empty-state">${esc(S.rotisserie_no_matches)}</p>`
      : `<div class="rot-grid">${shown.map(cardTile).join("")}</div>`);

  // <details> keeps 531 images collapsed on day one without any JS state.
  const open = els.remaining.querySelector("details")?.open || forceOpen ? " open" : "";
  els.remaining.innerHTML = `<details class="rot-remaining"${open}>
      <summary>${summary}</summary>${body}
    </details>`;
}

// A search for a card that is gone should say who has it, not just "no match".
const TAKEN_MIN_CHARS = 3;
const TAKEN_SHOWN = 6;

function takenLines() {
  if (filters.text.length < TAKEN_MIN_CHARS) return "";
  const names = [...new Set(draft.log.map((e) => e.card))].filter((name) =>
    `${name} ${cards[name]?.name || ""}`.toLowerCase().includes(filters.text),
  );
  const lines = names.slice(0, TAKEN_SHOWN).flatMap((name) =>
    takenBy(draft, name).map(
      (t) =>
        `<li>${esc(S.rotisserie_taken)}: <b>${esc(cards[name]?.name || name)}</b> — ${esc(t.player)}
           <span>(${esc(S.rotisserie_round)} ${t.round})</span></li>`,
    ),
  );
  return lines.length > 0 ? `<ul class="rot-taken">${lines.join("")}</ul>` : "";
}

// ── 4. Pick log ──
function renderLog() {
  if (!draft.log || draft.log.length === 0) {
    els.log.innerHTML = `<p class="empty-state">${esc(S.rotisserie_no_cards)}</p>`;
    return;
  }
  els.log.innerHTML = `<ul class="rot-log-list">${draft.log
    .map(
      (e) => `<li>
        <span class="rot-log-round">${esc(S.rotisserie_round)} ${e.round}</span>
        <span class="rot-log-player">${esc(e.player)}</span>
        <span class="rot-log-card">${esc(cards[e.card]?.name || e.card)}${
          e.local ? ` <em class="rot-local-tag">${esc(S.rotisserie_local_tag)}</em>` : ""
        }</span>
      </li>`,
    )
    .join("")}</ul>`;
}

// ── 4b. Combos ──
// Well-known combinations in this cube, with which pieces are still available.
// Public information only (what the cards do together and who holds what);
// the state of each comes from comboStatus in rotisserie-logic.js.
const COMBO_THUMBS = 6;
const COMBO_ORDER = { partial: 0, open: 1, complete: 2, closed: 3 };
let comboFilter = "all";

function comboPiece(piece, index) {
  // Held cards first is wrong for scanning what is left: available first.
  const sorted = piece.cards.slice().sort((a, b) => (a.by === null ? 0 : 1) - (b.by === null ? 0 : 1));
  const thumbs = sorted
    .slice(0, COMBO_THUMBS)
    .map((c) => {
      const card = cards[c.name];
      const label = c.by ? `${card?.name || c.name} — ${c.by}` : card?.name || c.name;
      const state = c.by ? (c.by === me ? " is-mine" : " is-gone") : "";
      return card?.img_small
        ? `<img class="rot-card rot-bot-thumb${state}" loading="lazy" src="${esc(card.img_small)}"
             data-full="${esc(card.img_normal || "")}" alt="${esc(label)}" title="${esc(label)}" tabindex="0" role="button" />`
        : `<span class="rot-combo-name${state}">${esc(label)}</span>`;
    })
    .join("");
  const more = sorted.length > COMBO_THUMBS ? `<span class="rot-combo-more">+${sorted.length - COMBO_THUMBS}</span>` : "";
  const open = piece.cards.filter((c) => c.by === null).length;
  const label = piece.cards.length > 1 ? `<em>${esc(piece.label)} ${open}/${piece.cards.length}</em>` : "";
  const plus = index > 0 ? '<span class="rot-combo-plus">+</span>' : "";
  return `<span class="rot-combo-step">${plus}<span class="rot-combo-piece">${label}${thumbs}${more}</span></span>`;
}

function comboWho(state) {
  return state.players
    .map((p) => {
      const need = p.need
        .map((n) => `${esc(n.label)}${n.open.length === 0 ? ` (${esc(S.rotisserie_combo_none_left)})` : ""}`)
        .join(", ");
      const tail = p.need.length > 0 ? ` · ${esc(S.rotisserie_combo_needs)} ${need}` : "";
      return `<li>${esc(fill(S.rotisserie_combo_has, { who: p.player }))} ${esc(p.have.join(", "))}${tail}</li>`;
    })
    .join("");
}

function renderCombos() {
  if (!els.combos) return;
  if (!combos) {
    els.combos.closest("section").hidden = true;
    return;
  }
  const rows = combos
    .map((combo) => ({ combo, state: comboStatus(draft, combo) }))
    .filter(({ state }) => {
      if (comboFilter === "mine") return state.players.some((p) => p.player === me);
      if (comboFilter === "live") return state.status === "open" || state.status === "partial";
      return true;
    })
    .sort((a, b) => COMBO_ORDER[a.state.status] - COMBO_ORDER[b.state.status]);

  const options = [
    ["all", S.rotisserie_combos_all],
    ["live", S.rotisserie_combos_live],
    ...(me ? [["mine", S.rotisserie_combos_mine]] : []),
  ];
  if (!options.some(([key]) => key === comboFilter)) comboFilter = "all";
  const wasOpen = els.combos.querySelector("details")?.open ? " open" : "";

  const items = rows
    .map(({ combo, state }) => {
      const who = comboWho(state);
      return `<li class="rot-combo is-${state.status}">
          <div class="rot-combo-head">
            <b>${esc(combo.name)}</b>
            <span class="rot-combo-status">${esc(S[`rotisserie_combo_${state.status}`])}</span>
          </div>
          <p class="rot-help">${esc(combo.what)}</p>
          <div class="rot-combo-pieces">${state.pieces.map(comboPiece).join("")}</div>
          ${who ? `<ul class="rot-combo-who">${who}</ul>` : ""}
        </li>`;
    })
    .join("");

  els.combos.innerHTML = `<details class="rot-remaining"${wasOpen}>
      <summary>${rows.length} / ${combos.length}</summary>
      <p class="rot-help">${esc(S.rotisserie_combos_intro)}</p>
      <div class="rot-toolbar">
        <select id="rot-combo-filter" class="mtg-select" aria-label="${esc(S.rotisserie_combos_title)}">
          ${options.map(([key, label]) => `<option value="${key}"${key === comboFilter ? " selected" : ""}>${esc(label)}</option>`).join("")}
        </select>
      </div>
      ${items ? `<ul class="rot-combo-list">${items}</ul>` : `<p class="empty-state">${esc(S.rotisserie_combos_empty)}</p>`}
    </details>`;
}

function initCombos() {
  if (!els.combos) return;
  els.combos.addEventListener("change", (ev) => {
    if (ev.target.id !== "rot-combo-filter") return;
    comboFilter = ev.target.value;
    renderCombos();
  });
}

// ── 5. Draft bots (opt-in) ──
// Cube Cobra's draft-bot model for this cube, run here in the browser. Off
// until the visitor asks: nobody gets machine advice they did not want, and
// the 1.8 MB model is only fetched then. Shows ranks and how often cards
// vanish in simulated continuations, never a bare probability: the model
// learned booster drafts, so its numbers are not forecasts for this draft.
const BOT_TOP = 10;
const BOT_SIMS = 300;
const BOT_GONE_SHOWN = 12;
const BOT_HORIZONS = [8, 16, 24];

const bots = { fit: null, fitKey: "", on: false, lib: null, model: null, error: false, loading: false, seat: "", horizon: "turn", result: null, busy: false, run: 0 };

async function ensureModel() {
  if (bots.model || bots.error || bots.loading) return;
  bots.loading = true;
  try {
    const [lib, resp] = await Promise.all([import("./rotisserie-bots.js?v=2"), fetch(BOTS_URL)]);
    if (!resp.ok) throw new Error(String(resp.status));
    bots.lib = lib;
    bots.model = lib.parseModel(await resp.arrayBuffer());
  } catch (err) {
    console.error(err);
    bots.error = true;
  }
  bots.loading = false;
  renderBots();
}

function botState() {
  const { model } = bots;
  const left = new Int16Array(model.names.length);
  for (const name of draft.remaining) {
    const i = model.index.get(name);
    if (i !== undefined) left[i] += 1;
  }
  const pools = draft.players.map((p) =>
    (draft.pools[p] || []).map((name) => model.index.get(name)).filter((i) => i !== undefined),
  );
  return { left, pools };
}

// The picks to simulate: the other players' picks before the chosen seat's
// next turn, or simply the next N picks.
function botOrder() {
  const slots = bots.horizon === "turn" ? turnInfo(queue, bots.seat).between : queue.slice(0, Number(bots.horizon));
  return slots.map((q) => draft.players.indexOf(q.player));
}

function botThumb(name) {
  const card = cards[name];
  return card?.img_small
    ? `<img class="rot-card rot-bot-thumb" loading="lazy" src="${esc(card.img_small)}"
         data-full="${esc(card.img_normal || "")}" alt="${esc(card.name || name)}" tabindex="0" role="button" />`
    : `<span class="rot-bot-thumb"></span>`;
}

// The bot's preference for every remaining card given the chosen pool, kept
// for the card list's "Bottar" sort. When it changes (seat, picks, panel
// switched on or off) the sort menu and, if that sort is active, the list
// are redrawn.
function setBotFit(fit, key) {
  if (key === bots.fitKey) return;
  const wasSorting = remainingSort === "bots";
  bots.fit = fit;
  bots.fitKey = key;
  buildSortOptions();
  if (wasSorting) renderRemaining();
}

function renderBots() {
  if (!els.bots) return;
  if (!bots.on || !bots.model) setBotFit(null, "");
  const toggle = `<button type="button" class="rot-clear-btn" data-bots="toggle" aria-pressed="${bots.on}">
      ${esc(bots.on ? S.rotisserie_bots_hide : S.rotisserie_bots_show)}</button>`;
  if (!bots.on) {
    els.bots.innerHTML = `<p class="rot-help">${esc(S.rotisserie_bots_intro)}</p>${toggle}`;
    return;
  }
  if (bots.error) {
    els.bots.innerHTML = `${toggle}<p class="rot-help">${esc(S.rotisserie_bots_failed)}</p>`;
    return;
  }
  if (!bots.model) {
    els.bots.innerHTML = `${toggle}<p class="rot-help">${esc(S.rotisserie_bots_loading)}</p>`;
    ensureModel();
    return;
  }

  if (!draft.players.includes(bots.seat)) bots.seat = me || draft.next_player || draft.players[0];
  const { model, lib } = bots;
  const state = botState();
  const seat = draft.players.indexOf(bots.seat);
  const all = lib.rank(model, state.pools[seat], state.left, model.names.length);
  const ranked = all.slice(0, BOT_TOP);
  const best = ranked[0]?.p || 1;
  setBotFit(new Map(all.map((r) => [r.name, r.p])), `${bots.seat}|${draft.remaining.length}|${draft.log[0]?.card || ""}`);
  const result = bots.result;

  const seatOptions = draft.players
    .map((p) => `<option value="${esc(p)}"${p === bots.seat ? " selected" : ""}>${esc(p)}</option>`)
    .join("");
  const goneText = (card) =>
    result ? `<span class="rot-bot-gone">${esc(fill(S.rotisserie_bots_gone, { k: result.gone[card], n: result.sims }))}</span>` : "";
  const rankRows = ranked
    .map(
      (r) => `<li>${botThumb(r.name)}
          <span class="rot-bot-name">${esc(cards[r.name]?.name || r.name)}</span>
          <span class="rot-bot-bar"><i style="width:${Math.max(4, Math.round((100 * r.p) / best))}%"></i></span>
          ${goneText(r.card)}</li>`,
    )
    .join("");

  const order = botOrder();
  const horizonOptions = [`<option value="turn"${bots.horizon === "turn" ? " selected" : ""}>${esc(
    S.rotisserie_bots_horizon_turn,
  )}: ${esc(bots.seat)}</option>`]
    .concat(
      BOT_HORIZONS.map(
        (n) =>
          `<option value="${n}"${String(n) === String(bots.horizon) ? " selected" : ""}>${esc(
            fill(S.rotisserie_bots_horizon_n, { n }),
          )}</option>`,
      ),
    )
    .join("");
  const who = groupQueue(order.map((i) => ({ player: draft.players[i] })))
    .map((g) => `${esc(g.player)}${g.n > 1 ? ` ×${g.n}` : ""}`)
    .join(" · ");

  let goneRows = "";
  if (result) {
    goneRows = Array.from(result.gone, (k, card) => ({ k, card }))
      .filter((r) => r.k > 0)
      .sort((a, b) => b.k - a.k)
      .slice(0, BOT_GONE_SHOWN)
      .map(
        (r) => `<li>${botThumb(model.names[r.card])}
            <span class="rot-bot-name">${esc(cards[model.names[r.card]]?.name || model.names[r.card])}</span>
            <span class="rot-bot-bar"><i style="width:${Math.max(4, Math.round((100 * r.k) / result.sims))}%"></i></span>
            ${goneText(r.card)}</li>`,
      )
      .join("");
  }

  const twinList = Object.entries(model.twins)
    .map(([custom, twin]) => fill(S.rotisserie_bots_twin_pair, { custom, twin }))
    .join(", ");
  els.bots.innerHTML = `${toggle}
    <p class="rot-help">${esc(S.rotisserie_bots_caveat)}
      ${twinList ? esc(fill(S.rotisserie_bots_twins, { list: twinList })) : ""}
      ${model.unknown.length > 0 ? esc(fill(S.rotisserie_bots_unknown, { n: model.unknown.length })) : ""}</p>
    <div class="rot-bots-grid">
      <div>
        <div class="rot-toolbar">
          <label for="rot-bots-seat">${esc(S.rotisserie_bots_seat)}:</label>
          <select id="rot-bots-seat" class="mtg-select">${seatOptions}</select>
        </div>
        <h3 class="rot-bots-head">${esc(S.rotisserie_bots_rank_title)}</h3>
        <p class="rot-help">${esc(fill(S.rotisserie_bots_rank_help, { who: bots.seat }))}</p>
        <ol class="rot-bot-list">${rankRows}</ol>
      </div>
      <div>
        <div class="rot-toolbar">
          <select id="rot-bots-horizon" class="mtg-select" aria-label="${esc(S.rotisserie_bots_sim_title)}">${horizonOptions}</select>
          <button type="button" class="rot-clear-btn" data-bots="run"${order.length === 0 || bots.busy ? " disabled" : ""}>
            ${esc(S.rotisserie_bots_run)}</button>
        </div>
        <h3 class="rot-bots-head">${esc(S.rotisserie_bots_sim_title)}</h3>
        <p class="rot-help">${esc(
          bots.horizon === "turn"
            ? fill(S.rotisserie_bots_sim_help_turn, { who: bots.seat, sims: BOT_SIMS })
            : fill(S.rotisserie_bots_sim_help_n, { n: bots.horizon, sims: BOT_SIMS }),
        )}</p>
        <p class="rot-help" id="rot-bots-progress">${
          order.length === 0
            ? esc(S.rotisserie_bots_none)
            : `${esc(fill(S.rotisserie_bots_order, { n: order.length }))}: ${who}`
        }</p>
        ${
          goneRows
            ? `<h3 class="rot-bots-head">${esc(S.rotisserie_bots_sim_top)}</h3><ol class="rot-bot-list">${goneRows}</ol>`
            : ""
        }
      </div>
    </div>`;
}

async function runBots() {
  const order = botOrder();
  if (!bots.model || bots.busy || order.length === 0) return;
  const run = ++bots.run;
  const state = botState();
  bots.busy = true;
  renderBots();
  const result = await bots.lib.simulate(bots.model, {
    pools: state.pools,
    left: state.left,
    order,
    sims: BOT_SIMS,
    onProgress: (k, n) => {
      const el = document.getElementById("rot-bots-progress");
      if (el && run === bots.run) el.textContent = fill(S.rotisserie_bots_running, { k, n });
    },
  });
  bots.busy = false;
  // The draft moved or the question changed while this ran: drop the answer.
  if (run === bots.run) bots.result = result;
  renderBots();
}

// Any change to the state or the question makes an earlier simulation stale.
function resetBotResult() {
  bots.result = null;
  bots.run += 1;
  bots.busy = false;
}

function initBots() {
  if (!els.bots) return;
  bots.on = store.get(BOTS_KEY) === "1";
  els.bots.addEventListener("click", (ev) => {
    const action = ev.target.closest?.("button[data-bots]")?.dataset.bots;
    if (action === "toggle") {
      bots.on = !bots.on;
      store.set(BOTS_KEY, bots.on ? "1" : null);
      renderBots();
    } else if (action === "run") {
      runBots();
    }
  });
  els.bots.addEventListener("change", (ev) => {
    if (ev.target.id === "rot-bots-seat") bots.seat = ev.target.value;
    else if (ev.target.id === "rot-bots-horizon") bots.horizon = ev.target.value;
    else return;
    resetBotResult();
    renderBots();
  });
}

// ── Boot ──
// Which draft: the template names its data endpoint (/data/rotisserie for
// Meta Memories, /data/rotisserie/<slug> for the others).
const DATA_URL = ROOT?.dataset.rotData || "/data/rotisserie";

async function load() {
  const resp = await fetch(DATA_URL);
  if (!resp.ok) throw new Error(String(resp.status));
  const payload = await resp.json();
  if (!payload.draft || !payload.draft.players || !payload.draft.pools) {
    throw new Error("malformed rotisserie payload");
  }
  published = payload.draft;
  cards = payload.cards || {};
  fetchedAt = Date.now();
}

// Optional per-draft files: without one, its feature is simply not offered.
async function optional(url) {
  if (!url) return null;
  try {
    const resp = await fetch(url);
    return resp.ok ? await resp.json() : null;
  } catch (err) {
    console.error(err);
    return null;
  }
}

async function loadExtras() {
  [elo, roles, combos] = await Promise.all([optional(ELO_URL), optional(ROLES_URL), optional(COMBOS_URL)]);
}

// Recompute the effective state from the published one plus local picks, then
// redraw everything that depends on it. Local picks the sheet has caught up
// with fall away here.
function refresh() {
  const applied = applyLocal(published, local);
  draft = applied.draft;
  local = applied.kept;
  saveLocal();
  queue = upcoming(draft);
  if (me && !draft.players.includes(me)) me = "";
  buildSortOptions();
  renderStatus();
  renderMe();
  renderLocal();
  renderPools();
  renderRemaining();
  renderLog();
  renderCombos();
  resetBotResult();
  renderBots();
}

// A tab left open shows an old draft with no sign of it; refetch when the
// visitor comes back to it.
const REFETCH_AFTER_MS = 2 * 60 * 1000;

function initRefetch() {
  document.addEventListener("visibilitychange", async () => {
    if (document.visibilityState !== "visible" || Date.now() - fetchedAt < REFETCH_AFTER_MS) return;
    try {
      await load();
      refresh();
    } catch (err) {
      console.error(err); // keep showing what we have
    }
  });
}

async function init() {
  els.status.innerHTML = `<p class="empty-state">${esc(S.loading)}</p>`;
  // Render calls live inside this try/catch too: a payload that parses but
  // doesn't match the shape the renderers need (e.g. players present but
  // pools missing) must surface the same error state, not throw past it.
  try {
    await Promise.all([load(), loadExtras()]);
    me = store.get(ME_KEY) || "";
    local = loadLocal();
    buildPoolOrderControl();
    buildFilterControls();
    initSeatAndLocal();
    initBots();
    initCombos();
    initLightbox();
    initRefetch();
    refresh();
  } catch (err) {
    console.error(err);
    els.status.innerHTML = `<p class="empty-state">${esc(S.error)}</p>`;
  }
}

init();
