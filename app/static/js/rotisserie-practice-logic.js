// The practice rotisserie's rules, free of the DOM so node can test them
// (tests/test_rotisserie_practice_logic.py): the pick order, how a bot picks, how
// cards are ranked and which saved drafts may be resumed.

// Bump when the saved draft's shape changes: an older save is dropped, not resumed.
export const SAVE_VERSION = 2;

// Every [round, seat] in draft order. Matches scripts/rotisserie/parse.py
// `pick_slots`: the draft snakes in steps, a step being one round or, from round
// `doubleAfter` on, a pair of rounds that each seat fills both of before passing on.
export function buildSlots(nSeats, nRounds, doubleAfter = null) {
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

// The model's value of each candidate for a seat holding `poolNames`, aligned with
// `candNames`: through the rotisserie layer when the model file carries one, else
// the bare score. -Infinity for a card the model does not know.
export function cardValues(lib, model, candNames, poolNames) {
  const n = candNames.length;
  const out = new Float64Array(n).fill(-Infinity);
  const cIdx = [];
  const pos = [];
  for (let i = 0; i < n; i++) {
    const ci = model.index.get(candNames[i]);
    if (ci != null && model.known[ci]) { cIdx.push(ci); pos.push(i); }
  }
  const pIdx = [];
  for (const name of poolNames) {
    const ci = model.index.get(name);
    if (ci != null && model.known[ci]) pIdx.push(ci);
  }
  const raw = lib.scores(model, pIdx, cIdx);
  const value = model.roto ? lib.rotoValues(model, raw) : raw;
  for (let k = 0; k < cIdx.length; k++) out[pos[k]] = value[cIdx[k]];
  return out;
}

// A bot takes its highest value. On an exact tie (a custom card and its twin) the
// first candidate wins; with no valued card at all the first candidate is taken.
export function greedyIndex(values) {
  let best = -1;
  for (let i = 0; i < values.length; i++) {
    if (Number.isFinite(values[i]) && (best < 0 || values[i] > values[best])) best = i;
  }
  return best < 0 && values.length ? 0 : best;
}

// name -> rank, 1 for the highest value; equal values share a rank, and a card
// without a value has rank null.
export function rankMap(candNames, values) {
  const order = candNames.map((name, i) => ({ name, v: values[i] })).filter((x) => Number.isFinite(x.v));
  order.sort((a, b) => b.v - a.v || a.name.localeCompare(b.name));
  const map = {};
  for (const name of candNames) map[name] = null;
  let prev = null;
  let prevRank = 0;
  order.forEach((it, idx) => {
    const rank = prev !== null && it.v === prev ? prevRank : idx + 1;
    prev = it.v;
    prevRank = rank;
    map[it.name] = rank;
  });
  return map;
}

// The card a bot holding `pool` takes from `remaining` (one entry per copy).
export function botPick(lib, model, remaining, pool) {
  const avail = [...new Set(remaining)];
  if (!avail.length) return null;
  return avail[greedyIndex(cardValues(lib, model, avail, pool))];
}

// A fresh draft. `slots` is cut to the copies there are, so a draft never asks for
// a card the cube does not hold.
export function newDraft({ nSeats, yourSeat, nRounds, doubleAfter, slots, copies }) {
  return {
    v: SAVE_VERSION,
    nSeats,
    yourSeat,
    nRounds,
    doubleAfter,
    slots: slots.slice(0, copies.length).map((s) => [...s]),
    turn: 0,
    remaining: [...copies],
    pools: Array.from({ length: nSeats }, () => []),
    log: [],
    recent: [],
    undo: [],
    done: false,
  };
}

// Whether a saved draft can be resumed on this page: of this version, whole, and
// holding only cards the cube still has (`isCard`), each no more often than the
// cube does (`copies`, one entry per copy).
export function validSaved(saved, isCard, copies) {
  if (!saved || saved.v !== SAVE_VERSION) return false;
  const { nSeats, yourSeat, slots, turn, remaining, pools } = saved;
  if (!Number.isInteger(nSeats) || nSeats < 1) return false;
  if (!Number.isInteger(yourSeat) || yourSeat < 1 || yourSeat > nSeats) return false;
  if (!Array.isArray(slots) || !Array.isArray(remaining) || !Array.isArray(pools)) return false;
  if (pools.length !== nSeats || !pools.every(Array.isArray)) return false;
  if (!Number.isInteger(turn) || turn < 0 || turn > slots.length) return false;
  // finished exactly when every slot is used: a draft at its end that is not marked so has no next turn
  if (Boolean(saved.done) !== (turn === slots.length)) return false;
  const okSeat = (i) => Number.isInteger(i) && i >= 0 && i < nSeats;
  const okSlot = (s) => Array.isArray(s) && s.length === 2 && Number.isInteger(s[0]) && okSeat(s[1]);
  if (!slots.every(okSlot)) return false;
  if (!Array.isArray(saved.log) || !Array.isArray(saved.recent)) return false;
  const held = pools.flat();
  if (held.length !== turn) return false;
  const left = new Map();
  for (const name of copies) left.set(name, (left.get(name) || 0) + 1);
  for (const name of [...remaining, ...held]) {
    if (typeof name !== "string" || !isCard(name)) return false;
    const n = (left.get(name) || 0) - 1;
    if (n < 0) return false;
    left.set(name, n);
  }
  for (const n of left.values()) if (n !== 0) return false;
  return true;
}
