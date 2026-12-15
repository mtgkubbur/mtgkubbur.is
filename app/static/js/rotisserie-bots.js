// Cube Cobra's draft-bot model, run in the browser. No DOM in here, so node
// can import it for tests (tests/test_rotisserie_bots.py).
//
// The model is an autoencoder: a pool (which cards a player holds) goes through
// the encoder to 128 numbers, and the draft decoder turns those into one score
// per card. A bot's pick probability is the softmax of the scores over the cards
// still available. File layout: scripts/rotisserie/build_bot_model.py.
//
// A cube's custom cards are unknown to Cube Cobra. The model file gives each one
// the rows of a real "twin" card (header.twins: custom name -> twin name), so the
// bots treat it as that card. A card with no twin is `unknown`: never ranked or
// taken, and ignored in a pool.
//
// The model learned from booster drafts. Faced with a whole cube it still ranks
// generic power sensibly, but it takes narrow build-around cards far later than
// a rotisserie drafter would: its output is a second opinion, not a forecast.

function halfToFloat(h) {
  const sign = h & 0x8000 ? -1 : 1;
  const exp = (h >> 10) & 0x1f;
  const frac = h & 0x3ff;
  if (exp === 0) return sign * 2 ** -14 * (frac / 1024);
  if (exp === 31) return frac ? NaN : sign * Infinity;
  return sign * 2 ** (exp - 15) * (1 + frac / 1024);
}

export function parseModel(buffer) {
  const view = new DataView(buffer);
  const headerLen = view.getUint32(0, true);
  const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, headerLen)));
  if (header.format !== 1) throw new Error(`bot model: unknown format ${header.format}`);

  const halves = new Uint16Array(buffer.slice(4 + headerLen));
  const w = {};
  let at = 0;
  for (const t of header.tensors) {
    const size = t.shape.reduce((a, b) => a * b, 1);
    const out = new Float32Array(size);
    for (let i = 0; i < size; i++) out[i] = halfToFloat(halves[at + i]);
    w[t.name] = out;
    at += size;
  }
  if (at !== halves.length) throw new Error("bot model: size mismatch");

  const index = new Map(header.names.map((name, i) => [name, i]));
  const known = new Uint8Array(header.names.length).fill(1);
  for (const name of header.unknown) known[index.get(name)] = 0;
  // same[i] is the card that i counts as in a pool: itself, or its twin where the
  // twin is in the cube too (the model's input is 0/1 per real card).
  const twins = header.twins || {};
  const same = Int32Array.from(header.names, (_, i) => i);
  for (const [custom, twin] of Object.entries(twins)) {
    if (index.has(custom) && index.has(twin)) same[index.get(custom)] = index.get(twin);
  }
  return { names: header.names, index, known, same, twins, unknown: header.unknown, version: header.version, w };
}

// out[i] = bias[i] + rows[i]·x, with an optional relu. rows is [nOut][nIn].
function dense(rows, bias, x, nOut, relu) {
  const nIn = x.length;
  const out = new Float32Array(nOut);
  for (let i = 0, at = 0; i < nOut; i++, at += nIn) {
    let sum = bias[i];
    for (let j = 0; j < nIn; j++) sum += rows[at + j] * x[j];
    out[i] = relu && sum < 0 ? 0 : sum;
  }
  return out;
}

// Raw score per card for a pool given as card indexes. A card held twice
// (a second fetch land, or a custom card beside its in-cube twin) counts once,
// as it does on Cube Cobra; a card the model does not know counts for nothing.
export function scores(model, pool) {
  const { w } = model;
  const h = Float32Array.from(w.e1b);
  const held = new Set();
  for (const card of pool) if (model.known[card]) held.add(model.same[card]);
  for (const card of held) {
    const at = card * 512;
    for (let j = 0; j < 512; j++) h[j] += w.e1w[at + j];
  }
  for (let j = 0; j < 512; j++) if (h[j] < 0) h[j] = 0;
  const h2 = dense(w.e3w, w.e3b, h, 256, true);
  const z = dense(w.ebw, w.ebb, h2, 128, false);
  const g1 = dense(w.d1w, w.d1b, z, 256, true);
  const g2 = dense(w.d3w, w.d3b, g1, 512, true);
  return dense(w.drw, w.drb, g2, model.names.length, false);
}

// Pick probability per card: softmax of the scores over the cards with copies
// left that the model knows. `left` is copies left per card index.
export function probabilities(model, s, left) {
  const n = s.length;
  const p = new Float64Array(n);
  let max = -Infinity;
  for (let i = 0; i < n; i++) if (left[i] > 0 && model.known[i] && s[i] > max) max = s[i];
  if (max === -Infinity) return p;
  let total = 0;
  for (let i = 0; i < n; i++) {
    if (left[i] > 0 && model.known[i]) {
      p[i] = Math.exp(s[i] - max);
      total += p[i];
    }
  }
  for (let i = 0; i < n; i++) p[i] /= total;
  return p;
}

// The bot's ranking for one pool: [{card, name, p}], most likely first.
export function rank(model, pool, left, top = 10) {
  const p = probabilities(model, scores(model, pool), left);
  return Array.from(p, (prob, card) => ({ card, name: model.names[card], p: prob }))
    .filter((r) => r.p > 0)
    .sort((a, b) => b.p - a.p)
    .slice(0, top);
}

// Small seeded generator, so the same state and seed give the same simulation.
export function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function sample(p, u) {
  let acc = 0;
  let last = -1;
  for (let i = 0; i < p.length; i++) {
    if (p[i] <= 0) continue;
    acc += p[i];
    last = i;
    if (u < acc) return i;
  }
  return last;
}

// Let the bots make the picks in `order` (seat indexes), `sims` times over.
//   pools: seat index -> card indexes held;  left: copies left per card.
// Returns, per card, in how many simulations a copy was taken (`taken`) and in
// how many no copy was left afterwards (`gone`), plus the first pick's tally.
// Every simulation's first pick by a seat starts from the same pool, so those
// scores are computed once and shared.
export async function simulate(model, { pools, left, order, sims = 300, seed = 1, onProgress }) {
  const n = model.names.length;
  const taken = new Uint32Array(n);
  const gone = new Uint32Array(n);
  const rng = mulberry32(seed);
  const base = new Map();
  const baseScores = (seat) => {
    if (!base.has(seat)) base.set(seat, scores(model, pools[seat] || []));
    return base.get(seat);
  };

  for (let k = 0; k < sims; k++) {
    const lf = Int16Array.from(left);
    const held = new Map();
    const current = new Map();
    const hit = new Uint8Array(n);
    for (const seat of order) {
      // Scores are recomputed only for a seat that picks again in this run.
      let s = current.get(seat);
      if (!s) {
        s = held.has(seat) ? scores(model, held.get(seat)) : baseScores(seat);
        current.set(seat, s);
      }
      const card = sample(probabilities(model, s, lf), rng());
      if (card < 0) break;
      lf[card] -= 1;
      hit[card] = 1;
      const mine = held.get(seat) || (pools[seat] || []).slice();
      mine.push(card);
      held.set(seat, mine);
      current.delete(seat);
    }
    for (let i = 0; i < n; i++) {
      if (hit[i]) taken[i] += 1;
      if (left[i] > 0 && lf[i] <= 0) gone[i] += 1;
    }
    if (onProgress && k % 20 === 19) {
      onProgress(k + 1, sims);
      await new Promise((resolve) => setTimeout(resolve, 0));
    }
  }
  return { sims, taken, gone };
}
