// MtG Kubbur's standalone IIA DraftTransformer, run in the browser with zero
// dependencies. No DOM in here, so node can import it directly for parity tests
// against PyTorch (tests/test_rotisserie_tf_bot.py).
//
// File layout: scripts/rotisserie/build_tf_bot_model.py (format 2).
// Precomputed per-card embeddings x_c = feat_proj(f_c) + id_emb(row_c) and
// intercepts are stored directly in the binary, and Q_cube = ln_q(x_c) W_q^T + b_q
// is precomputed once on parse so each pick only projects the held pool.
//
// Architecture (Blueprint 2, Pre-LN, strictly IIA):
//   1. [NULL] + pool tokens -> n_pool_layers bidirectional TransformerEncoderLayers
//   2. Candidate cards cross-attend to ln_kv(pool_mem) with residual
//   3. GELU feed-forward with residual, final LayerNorm, bias-free readout + intercept

const INV_SQRT2 = Math.SQRT1_2;
const LN_EPS = 1e-5;

function halfToFloat(h) {
  const sign = h & 0x8000 ? -1 : 1;
  const exp = (h >> 10) & 0x1f;
  const frac = h & 0x3ff;
  if (exp === 0) return sign * 2 ** -14 * (frac / 1024);
  if (exp === 31) return frac ? NaN : sign * Infinity;
  return sign * 2 ** (exp - 15) * (1 + frac / 1024);
}

// Abramowitz & Stegun 7.1.26 (max error ~1.5e-7); matches torch.nn.GELU(approximate="none").
function erfApprox(x) {
  const sign = x < 0 ? -1 : 1;
  const ax = Math.abs(x);
  const t = 1 / (1 + 0.3275911 * ax);
  const y =
    1 -
    (((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t) *
      Math.exp(-ax * ax);
  return sign * y;
}

function gelu(x) {
  return 0.5 * x * (1 + erfApprox(x * INV_SQRT2));
}

function layerNormRow(src, sOff, dst, dOff, w, b, d) {
  let mean = 0;
  for (let i = 0; i < d; i++) mean += src[sOff + i];
  mean /= d;
  let varSum = 0;
  for (let i = 0; i < d; i++) {
    const diff = src[sOff + i] - mean;
    varSum += diff * diff;
  }
  const inv = 1 / Math.sqrt(varSum / d + LN_EPS);
  for (let i = 0; i < d; i++) {
    dst[dOff + i] = (src[sOff + i] - mean) * inv * w[i] + b[i];
  }
}

// dst[dOff + o] = b[bOff + o] + sum_i src[sOff + i] * w[wOff + o*nIn + i]
function linearRow(src, sOff, dst, dOff, w, wOff, b, bOff, nIn, nOut, addResidual = false, res = null, rOff = 0) {
  for (let o = 0; o < nOut; o++) {
    let sum = b ? b[bOff + o] : 0;
    const row = wOff + o * nIn;
    for (let i = 0; i < nIn; i++) sum += src[sOff + i] * w[row + i];
    dst[dOff + o] = addResidual ? res[rOff + o] + sum : sum;
  }
}

// Precompute Q_cube = ln_q(x_cube) W_q^T + b_q for all known cards.
function precomputeQueries(w, n, d, known) {
  const qCube = new Float32Array(n * d);
  const tmp = new Float32Array(d);
  for (let i = 0; i < n; i++) {
    if (!known[i]) continue;
    layerNormRow(w.x_cube, i * d, tmp, 0, w.ln_q_w, w.ln_q_b, d);
    linearRow(tmp, 0, qCube, i * d, w.c_in_w, 0, w.c_in_b, 0, d, d);
  }
  return qCube;
}

export function parseTfModel(buffer) {
  const view = new DataView(buffer);
  const headerLen = view.getUint32(0, true);
  const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, headerLen)));
  if (header.format !== 2) throw new Error(`tf bot model: unknown format ${header.format}`);

  const dtype = header.dtype || "f4";
  const body = buffer.slice(4 + headerLen);
  const flat = dtype === "f4" ? new Float32Array(body) : null;
  const halves = dtype === "f2" ? new Uint16Array(body) : null;
  if (!flat && !halves) throw new Error(`tf bot model: unknown dtype ${dtype}`);

  const w = {};
  let at = 0;
  for (const t of header.tensors) {
    const size = t.shape.reduce((a, b) => a * b, 1);
    if (flat) {
      w[t.name] = flat.subarray(at, at + size);
    } else {
      const out = new Float32Array(size);
      for (let i = 0; i < size; i++) out[i] = halfToFloat(halves[at + i]);
      w[t.name] = out;
    }
    at += size;
  }
  const total = flat ? flat.length : halves.length;
  if (at !== total) throw new Error("tf bot model: size mismatch");

  const n = header.names.length;
  const d = header.d;
  const index = new Map(header.names.map((name, i) => [name, i]));
  const known = new Uint8Array(n).fill(1);
  for (const name of header.unknown || []) {
    if (index.has(name)) known[index.get(name)] = 0;
  }
  const trained = new Uint8Array(known);
  for (const name of header.untrained || []) {
    if (index.has(name)) trained[index.get(name)] = 0;
  }
  // The run's rotisserie layer, when the file carries one: see rotoValues().
  let roto = null;
  if (header.roto) {
    const { tau, offsets, land_class: landClass } = header.roto;
    const ok =
      tau > 0 && Array.isArray(offsets) && offsets.every(Number.isFinite) &&
      Array.isArray(landClass) && landClass.length === n &&
      landClass.every((c) => Number.isInteger(c) && c >= 0 && c < offsets.length);
    if (!ok) throw new Error("tf bot model: bad rotisserie layer");
    roto = {
      tau,
      offsets: Float64Array.from(offsets),
      landClass: Uint8Array.from(landClass),
      source: header.roto.source || "",
    };
  }
  const qCube = precomputeQueries(w, n, d, known);
  const layers = [];
  for (let l = 0; l < header.n_pool_layers; l++) {
    layers.push({
      ln1W: w[`p${l}_ln1_w`],
      ln1B: w[`p${l}_ln1_b`],
      inW: w[`p${l}_in_w`],
      inB: w[`p${l}_in_b`],
      outW: w[`p${l}_out_w`],
      outB: w[`p${l}_out_b`],
      ln2W: w[`p${l}_ln2_w`],
      ln2B: w[`p${l}_ln2_b`],
      ff1W: w[`p${l}_ff1_w`],
      ff1B: w[`p${l}_ff1_b`],
      ff2W: w[`p${l}_ff2_w`],
      ff2B: w[`p${l}_ff2_b`],
    });
  }

  return {
    names: header.names,
    index,
    known,
    trained,
    twins: header.twins || {},
    unknown: header.unknown || [],
    untrained: header.untrained || [],
    version: header.version,
    beta: header.beta ?? 1.0,
    roto,
    d,
    heads: header.heads,
    dFf: header.d_ff,
    nPoolLayers: header.n_pool_layers,
    w,
    layers,
    qCube,
    // Scratch buffers reused across calls to keep GC quiet during multi-bot turns.
    _ctx: new Float32Array(d),
    _h: new Float32Array(d),
    _ln: new Float32Array(d),
    _ff: new Float32Array(header.d_ff),
  };
}

function encodePool(model, pool) {
  const { w, d, heads, dFf, layers } = model;
  const hd = d / heads;
  const scale = 1 / Math.sqrt(hd);

  // [NULL] followed by every known card in the pool (duplicates kept, matching PyTorch).
  const held = [];
  for (let i = 0; i < pool.length; i++) {
    const c = pool[i];
    if (c >= 0 && c < model.names.length && model.known[c]) held.push(c);
  }
  const m = 1 + held.length;
  let x = new Float32Array(m * d);
  x.set(w.null_tok, 0);
  for (let i = 0; i < held.length; i++) {
    x.set(w.x_cube.subarray(held[i] * d, (held[i] + 1) * d), (i + 1) * d);
  }

  if (layers.length > 0) {
    const norm = new Float32Array(m * d);
    const qkv = new Float32Array(m * 3 * d);
    const ctx = new Float32Array(d);
    const logits = new Float32Array(m);
    const ff = new Float32Array(dFf);

    for (const ly of layers) {
      // Pre-LN self-attention
      for (let i = 0; i < m; i++) {
        layerNormRow(x, i * d, norm, i * d, ly.ln1W, ly.ln1B, d);
        linearRow(norm, i * d, qkv, i * 3 * d, ly.inW, 0, ly.inB, 0, d, 3 * d);
      }
      const next = new Float32Array(x);
      for (let i = 0; i < m; i++) {
        const qBase = i * 3 * d;
        for (let h = 0; h < heads; h++) {
          const ho = h * hd;
          let mx = -Infinity;
          for (let j = 0; j < m; j++) {
            const kBase = j * 3 * d + d + ho;
            let dot = 0;
            for (let t = 0; t < hd; t++) dot += qkv[qBase + ho + t] * qkv[kBase + t];
            const val = dot * scale;
            logits[j] = val;
            if (val > mx) mx = val;
          }
          let sumExp = 0;
          for (let j = 0; j < m; j++) {
            const e = Math.exp(logits[j] - mx);
            logits[j] = e;
            sumExp += e;
          }
          const invSum = 1 / sumExp;
          for (let t = 0; t < hd; t++) {
            let acc = 0;
            for (let j = 0; j < m; j++) acc += logits[j] * qkv[j * 3 * d + 2 * d + ho + t];
            ctx[ho + t] = acc * invSum;
          }
        }
        linearRow(ctx, 0, next, i * d, ly.outW, 0, ly.outB, 0, d, d, true, x, i * d);
      }
      x = next;

      // Pre-LN GELU FFN
      const next2 = new Float32Array(x);
      for (let i = 0; i < m; i++) {
        layerNormRow(x, i * d, norm, i * d, ly.ln2W, ly.ln2B, d);
        linearRow(norm, i * d, ff, 0, ly.ff1W, 0, ly.ff1B, 0, d, dFf);
        for (let k = 0; k < dFf; k++) ff[k] = gelu(ff[k]);
        linearRow(ff, 0, next2, i * d, ly.ff2W, 0, ly.ff2B, 0, dFf, d, true, x, i * d);
      }
      x = next2;
    }
  }

  // Project ln_kv(mem) into K and V for cross-attention.
  const kMem = new Float32Array(m * d);
  const vMem = new Float32Array(m * d);
  const kvNorm = new Float32Array(d);
  for (let i = 0; i < m; i++) {
    layerNormRow(x, i * d, kvNorm, 0, w.ln_kv_w, w.ln_kv_b, d);
    linearRow(kvNorm, 0, kMem, i * d, w.c_in_w, d * d, w.c_in_b, d, d, d);
    linearRow(kvNorm, 0, vMem, i * d, w.c_in_w, 2 * d * d, w.c_in_b, 2 * d, d, d);
  }
  return { m, kMem, vMem };
}

// Raw unscaled utility per card for `pool` (array of card indexes).
// Pass `candidates` (iterable of card indexes) to skip already-taken cards.
// Unknown or skipped cards receive -Infinity.
export function scores(model, pool, candidates = null) {
  const { w, d, heads, dFf, known, qCube, _ctx, _h, _ln, _ff } = model;
  const n = model.names.length;
  const out = new Float32Array(n).fill(-Infinity);
  const hd = d / heads;
  const scale = 1 / Math.sqrt(hd);

  const { m, kMem, vMem } = encodePool(model, pool);
  const logits = new Float32Array(m);

  const cInW = w.c_out_w;
  const cInB = w.c_out_b;
  const ff1W = w.ff1_w;
  const ff1B = w.ff1_b;
  const ff2W = w.ff2_w;
  const ff2B = w.ff2_b;
  const readW = w.readout_w;

  const scoreOne = (ci) => {
    if (!known[ci]) return;
    const qBase = ci * d;
    for (let h = 0; h < heads; h++) {
      const ho = h * hd;
      let mx = -Infinity;
      for (let j = 0; j < m; j++) {
        const kBase = j * d + ho;
        let dot = 0;
        for (let t = 0; t < hd; t++) dot += qCube[qBase + ho + t] * kMem[kBase + t];
        const val = dot * scale;
        logits[j] = val;
        if (val > mx) mx = val;
      }
      let sumExp = 0;
      for (let j = 0; j < m; j++) {
        const e = Math.exp(logits[j] - mx);
        logits[j] = e;
        sumExp += e;
      }
      const invSum = 1 / sumExp;
      for (let t = 0; t < hd; t++) {
        let acc = 0;
        for (let j = 0; j < m; j++) acc += logits[j] * vMem[j * d + ho + t];
        _ctx[ho + t] = acc * invSum;
      }
    }
    linearRow(_ctx, 0, _h, 0, cInW, 0, cInB, 0, d, d, true, w.x_cube, qBase);
    layerNormRow(_h, 0, _ln, 0, w.ln_ff_w, w.ln_ff_b, d);
    linearRow(_ln, 0, _ff, 0, ff1W, 0, ff1B, 0, d, dFf);
    for (let k = 0; k < dFf; k++) _ff[k] = gelu(_ff[k]);
    linearRow(_ff, 0, _h, 0, ff2W, 0, ff2B, 0, dFf, d, true, _h, 0);
    layerNormRow(_h, 0, _ln, 0, w.ln_out_w, w.ln_out_b, d);
    let u = w.intercept[ci];
    for (let i = 0; i < d; i++) u += _ln[i] * readW[i];
    out[ci] = u;
  };

  if (candidates) {
    for (const ci of candidates) scoreOne(ci);
  } else {
    for (let ci = 0; ci < n; ci++) scoreOne(ci);
  }
  return out;
}

// A card's value in a rotisserie: `tau * u + offset` of its land class (no land, a land
// of two or more colours, another land), where `u` is scores()' output. The three
// numbers were fitted to rotisserie picks on these frozen weights, so they belong to
// this file's model and to rotisserie drafts only: a booster pack is read with `beta`.
// Cards without a score (unknown, or not among the candidates) stay at -Infinity.
export function rotoValues(model, s) {
  const r = model.roto;
  if (!r) throw new Error("tf bot model: no rotisserie layer");
  const out = new Float64Array(s.length).fill(-Infinity);
  for (let i = 0; i < s.length; i++) {
    if (Number.isFinite(s[i])) out[i] = r.tau * s[i] + r.offsets[r.landClass[i]];
  }
  return out;
}

// Calibrated softmax probabilities over cards with copies left.
export function probabilities(model, s, left, beta = null) {
  const n = s.length;
  const p = new Float64Array(n);
  const b = beta ?? model.beta ?? 1.0;
  let max = -Infinity;
  for (let i = 0; i < n; i++) {
    if (left[i] > 0 && Number.isFinite(s[i])) {
      const v = s[i] * b;
      if (v > max) max = v;
    }
  }
  if (max === -Infinity) return p;
  let total = 0;
  for (let i = 0; i < n; i++) {
    if (left[i] > 0 && Number.isFinite(s[i])) {
      p[i] = Math.exp(s[i] * b - max);
      total += p[i];
    }
  }
  if (total > 0) for (let i = 0; i < n; i++) p[i] /= total;
  return p;
}
