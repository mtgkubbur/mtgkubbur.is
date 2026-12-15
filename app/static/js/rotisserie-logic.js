// Pick order and locally added picks for the rotisserie page. No DOM in here,
// so node can import it for tests (tests/test_rotisserie_logic.py).
//
// A "slot" is one cell of the draft sheet: [row index, player index]. The state
// file lists every slot in draft order (`draft.slots`, from parse.pick_slots,
// which knows about double picks). A state file written before that field
// existed gets a plain snake, which is right for single-pick rounds.

export function slotsOf(draft) {
  if (Array.isArray(draft.slots) && draft.slots.length > 0) return draft.slots;
  const out = [];
  const n = draft.players.length;
  for (let r = 0; r < draft.rounds_total; r++) {
    for (let k = 0; k < n; k++) out.push([r, r % 2 === 0 ? k : n - 1 - k]);
  }
  return out;
}

const key = (r, p) => `${r}:${p}`;

function filledKeys(draft) {
  const at = new Map(draft.players.map((name, i) => [name, i]));
  return new Set((draft.log || []).map((e) => key(e.round - 1, at.get(e.player))));
}

// Empty slots in the order they will be filled: from the first one after the
// last pick to the end, then any earlier holes (a player who missed their
// window catches up later). Mirrors fetch_rotisserie._next_slot.
export function upcoming(draft) {
  const slots = slotsOf(draft);
  const filled = filledKeys(draft);
  let last = -1;
  slots.forEach(([r, p], i) => {
    if (filled.has(key(r, p))) last = i;
  });
  const order = [];
  for (let i = last + 1; i < slots.length; i++) order.push(i);
  for (let i = 0; i <= last; i++) order.push(i);
  return order
    .filter((i) => !filled.has(key(slots[i][0], slots[i][1])))
    .map((i) => ({ slot: i, round: slots[i][0] + 1, player: draft.players[slots[i][1]] }));
}

// Consecutive picks by one player, collapsed: [{player, n}].
export function groupQueue(queue) {
  const out = [];
  for (const q of queue) {
    const tail = out[out.length - 1];
    if (tail && tail.player === q.player) tail.n += 1;
    else out.push({ player: q.player, n: 1 });
  }
  return out;
}

// Where one player stands: `now` picks to make right away (0 if someone else is
// up), and `between`, the other players' picks before this player's next turn
// (after the picks they are making now). `next` is false once they have no
// later turn.
export function turnInfo(queue, player) {
  let now = 0;
  while (now < queue.length && queue[now].player === player) now += 1;
  const rest = queue.slice(now);
  const at = rest.findIndex((q) => q.player === player);
  return { now, between: at === -1 ? rest : rest.slice(0, at), next: at !== -1 };
}

// Lay locally added picks ({slot, card}) over the published state. An entry is
// dropped when its slot has since been filled on the sheet, or when no copy of
// its card is left; nothing is ever shifted to another player.
export function applyLocal(published, local) {
  const draft = {
    ...published,
    pools: Object.fromEntries(Object.entries(published.pools).map(([p, cards]) => [p, cards.slice()])),
    remaining: published.remaining.slice(),
    log: (published.log || []).slice(),
  };
  const slots = slotsOf(draft);
  const filled = filledKeys(draft);
  const kept = [];
  for (const entry of local || []) {
    const slot = slots[entry.slot];
    if (!slot || filled.has(key(slot[0], slot[1]))) continue;
    const at = draft.remaining.indexOf(entry.card);
    if (at === -1) continue;
    const player = draft.players[slot[1]];
    draft.remaining.splice(at, 1);
    draft.pools[player].push(entry.card);
    draft.log.unshift({ round: slot[0] + 1, seq: draft.log.length + 1, player, card: entry.card, local: true });
    filled.add(key(slot[0], slot[1]));
    kept.push({ slot: entry.slot, card: entry.card });
  }
  if (kept.length > 0) {
    const queue = upcoming(draft);
    draft.picks_made = draft.log.length;
    draft.next_player = queue.length > 0 ? queue[0].player : null;
    draft.current_round = queue.length > 0 ? queue[0].round : draft.rounds_total;
  }
  return { draft, kept, dropped: (local || []).length - kept.length };
}

// Who took a card and when, for cards no longer available: [{player, round}].
export function takenBy(draft, card) {
  return (draft.log || [])
    .filter((e) => e.card === card)
    .map((e) => ({ player: e.player, round: e.round, local: Boolean(e.local) }))
    .reverse();
}

// ── Combos ──
// A combo is a list of pieces; each piece is satisfied by any one of its cards
// ({label, any: [names]}). Every card is either still available or in a pool,
// so a combo's state follows from the picks alone:
//   complete  one player holds every piece
//   partial   a player holds a key piece and can still get the rest
//   open      nobody is on it and every piece is still available
//   closed    otherwise (some piece is gone to players who cannot finish it)
// A "key" piece is one with the fewest alternatives (usually a single named
// card). Holding one of seventeen free artifacts does not put a player "on" a
// combo; holding Displacer Kitten does.

export function comboStatus(draft, combo) {
  const open = new Set(draft.remaining);
  const owner = new Map();
  for (const player of draft.players) {
    for (const card of draft.pools[player] || []) if (!owner.has(card)) owner.set(card, player);
  }
  const pieces = combo.pieces.map((piece) => ({
    label: piece.label || "",
    cards: piece.any.map((name) => ({ name, by: open.has(name) ? null : owner.get(name) || null })),
  }));
  const smallest = Math.min(...pieces.map((p) => p.cards.length));
  const isKey = (p) => p.cards.length === smallest;

  const players = [];
  for (const player of draft.players) {
    const have = pieces.map((p) => p.cards.filter((c) => c.by === player).map((c) => c.name));
    if (!pieces.some((p, i) => isKey(p) && have[i].length > 0)) continue;
    const need = pieces
      .map((p, i) => ({ label: p.label || p.cards[0].name, open: p.cards.filter((c) => c.by === null).map((c) => c.name), i }))
      .filter((n) => have[n.i].length === 0);
    players.push({
      player,
      have: have.flat(),
      need: need.map(({ label, open: left }) => ({ label, open: left })),
      complete: need.length === 0,
      blocked: need.some((n) => n.open.length === 0),
    });
  }

  let status = "closed";
  if (players.some((p) => p.complete)) status = "complete";
  else if (players.some((p) => !p.blocked)) status = "partial";
  else if (pieces.every((p) => p.cards.some((c) => c.by === null))) status = "open";
  return { status, pieces, players };
}
