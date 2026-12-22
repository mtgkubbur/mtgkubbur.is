#!/usr/bin/env python3
"""Pack a standalone IIA DraftTransformer checkpoint, cut to one cube, for the browser.

Runs in the visitor's browser (app/static/js/rotisserie-tf-bot.js) with zero
server-side ML dependencies. Precomputes each cube card's token embedding
``x_c = feat_proj(f_c) + id_emb(row_c)`` and intercept offline, then writes the
small transformer weights into a single little-endian binary file alongside
Cube Cobra's ``rotisserie_<slug>_bots.bin``.

Only standalone, order-invariant IIA checkpoints are supported (``use_base=False``,
``when_taken=False``, ``pack_attn=False``), so the same exported file serves
both 555-card rotisserie drafts and 15-card booster practice drafts.

The status page's CubeGPT sort has a file of its own (``--cubegpt``). It is
CubeGPT 2, read through its rotisserie layer, as the practice page's file is;
rebuild both if the cube changes:

    ../draft_models/.venv/bin/python scripts/rotisserie/build_tf_bot_model.py \\
        --cubegpt --draft jol --beta 0.88 \\
        --weights ../draft_models/runs/tf-cubegpt2-cc/weights.pt \\
        --layer ../draft_models/results/roto-layer-cubegpt2-cc/layer.json

A checkpoint with a list block has its static list attention folded into the
tokens once for the full cube.

Custom cards reuse ``CUSTOM_TWIN`` from ``build_bot_model.py``. Cards present in
Scryfall / ``indexToOracleMap.json`` with ``row_of_card == 0`` (below the
checkpoint's ``min_offers`` threshold) are still scored from their Scryfall
features and listed in ``header.untrained``. Cards absent from
``indexToOracleMap.json`` entirely go into ``header.unknown`` (never ranked or
taken, and ignored in a pool).

Output layout (little-endian):
    uint32   header length in bytes
    header   UTF-8 JSON, space-padded so ``4 + len(header)`` is 4-byte aligned
    weights  contiguous ``<f4`` (default) or ``<f2`` tensors in header order

``--layer`` adds the run's rotisserie layer (``draft_models``' ``rotolayer``:
``value = tau * u + offset`` by land class, fitted to rotisserie picks on these
frozen weights) to the header as ``roto``: the multiplier, the offsets by class
and every cube card's class. A rotisserie reads the model through it; a booster
draft never does. The layer belongs to one run and one set of weights (averaged
or raw), and the export refuses any other.

Re-export after a better model finishes training (run with ``draft_models`` venv
so ``torch``, ``numpy`` and ``draftmodels`` are available):

    ../draft_models/.venv/bin/python scripts/rotisserie/build_tf_bot_model.py \\
        --weights ../draft_models/runs/tf-cubegpt2-cc/weights.pt \\
        --layer ../draft_models/results/roto-layer-cubegpt2-cc/layer.json \\
        --draft jol --beta 0.88
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import struct
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote

import numpy as np

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))

from scripts.rotisserie import build_bot_model, drafts  # noqa: E402

OUT_DIR = REPO / "app" / "static" / "data"
DEFAULT_DRAFT_MODELS = REPO.parent / "draft_models"

SKIP_LAYOUTS = {"token", "double_faced_token", "emblem", "art_series", "planar", "scheme", "vanguard"}
SKIP_SETS = {"memorabilia"}


def _load_scryfall_oracles(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Map full card name and front-face name to canonical Oracle id (skipping tokens/art)."""
    by_name: dict[str, str] = {}
    by_front: dict[str, str] = {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            c = json.loads(line)
            if c.get("layout", "") in SKIP_LAYOUTS or c.get("set_type", "") in SKIP_SETS:
                continue
            oid = c.get("oracle_id") or ((c.get("card_faces") or [{}])[0].get("oracle_id"))
            name = c.get("name", "")
            if not oid or not name:
                continue
            by_name.setdefault(name, oid)
            if " // " in name:
                by_front.setdefault(name.split(" // ")[0], oid)
    return by_name, by_front


def _page_of(name: str) -> str:
    """The last part of a card's Scryfall address: its name in small letters and hyphens."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain.lower().replace("'", "")).strip("-")


def _oracle_by_address(address: str, by_page: dict[str, str]) -> str | None:
    """The Oracle id behind a Scryfall address, which ends in the card's real name
    whatever is printed on it: Marvel's cards go by other names on Arena."""
    if "scryfall.com/card/" not in address:
        return None
    return by_page.get(_page_of(unquote(address.split("?")[0].rstrip("/").split("/")[-1])))


def _as_np(tensor) -> np.ndarray:
    return np.ascontiguousarray(tensor.detach().cpu().numpy(), dtype=np.float32)


def pack_transformer(
    ckpt: dict,
    names: list[str],
    card_indices: list[int | None],
    *,
    version: str,
    twins: dict[str, str],
    beta: float = 1.0,
    use_ema: bool = True,
    dtype: str = "f4",
    roto: dict | None = None,
) -> bytes:
    """Pack a DraftTransformer checkpoint dict into the format-2 binary blob.

    ``roto`` is the rotisserie layer for these weights: ``tau`` (above zero),
    ``offsets`` (one per land class, the first for cards that are no land) and
    ``land_class`` (a class per name, in the order of ``names``). A card the
    model does not know gets class 0; it has no score to shift.
    """
    if dtype not in ("f4", "f2"):
        raise ValueError(f"Unsupported dtype {dtype!r}; expected 'f4' or 'f2'")
    cfg = dict(ckpt["config"])
    if cfg.get("use_base"):
        raise ValueError("Frozen-base checkpoints are not supported; pass a standalone checkpoint")
    if cfg.get("when_taken"):
        raise ValueError("when_taken checkpoints are booster-only; pass an IIA checkpoint")
    if cfg.get("pack_attn"):
        raise ValueError("pack_attn checkpoints are not IIA; pass an IIA checkpoint")

    has_ema = ckpt.get("ema_state_dict") is not None
    sd = ckpt["ema_state_dict"] if (use_ema and has_ema) else ckpt["state_dict"]

    d = int(cfg["d"])
    heads = int(cfg["heads"])
    d_ff = int(cfg["d_ff"])
    n_pool_layers = int(cfg.get("n_pool_layers", 0))

    feat = _as_np(sd["feat"])  # [V, F]
    row_of_card = sd["row_of_card"].detach().cpu().numpy().astype(np.int64)  # [V]
    feat_w = _as_np(sd["feat_proj.weight"])  # [D, F]
    feat_b = _as_np(sd["feat_proj.bias"])  # [D]
    id_emb = _as_np(sd["id_emb.weight"])  # [R, D]
    inter_w = _as_np(sd["intercept.weight"])[:, 0]  # [R]

    n_cards = len(names)
    x_cube = np.zeros((n_cards, d), dtype=np.float32)
    intercept = np.zeros((n_cards,), dtype=np.float32)
    unknown: list[str] = []
    untrained: list[str] = []

    for i, (name, ci) in enumerate(zip(names, card_indices, strict=True)):
        if ci is None or ci < 0 or ci >= len(row_of_card):
            unknown.append(name)
            continue
        row = int(row_of_card[ci])
        x_cube[i] = feat[ci] @ feat_w.T + feat_b + id_emb[row]
        intercept[i] = float(inter_w[row])
        if row == 0:
            untrained.append(name)

    if cfg.get("list_block", "off") != "off":
        import torch
        from draftmodels.transformer import Config, DraftTransformer

        # Held and offered tokens both attend to the same fixed, distinct list.
        # Keep the browser independent of list attention and of training code.
        model = DraftTransformer(Config(**cfg), feat, row_of_card)
        model.load_state_dict(sd)
        model.eval()
        known = [i for i, ci in enumerate(card_indices) if ci is not None and 0 <= ci < len(row_of_card)]
        ids, inverse = np.unique([card_indices[i] for i in known], return_inverse=True)
        listed = torch.tensor(ids[None], dtype=torch.long)
        real = torch.ones_like(listed, dtype=torch.bool)
        with torch.no_grad():
            x = model.embed(listed)
            x = x + model.list_block(x, listed, listed, real, model.embed, real)
            x_cube[known] = _as_np(x[0])[inverse]

    tensors: list[tuple[str, np.ndarray]] = [
        ("x_cube", x_cube),
        ("intercept", intercept),
        ("null_tok", _as_np(sd["null"])),
    ]
    for layer in range(n_pool_layers):
        p = f"pool_layers.{layer}"
        tensors.extend(
            [
                (f"p{layer}_ln1_w", _as_np(sd[f"{p}.norm1.weight"])),
                (f"p{layer}_ln1_b", _as_np(sd[f"{p}.norm1.bias"])),
                (f"p{layer}_in_w", _as_np(sd[f"{p}.self_attn.in_proj_weight"])),
                (f"p{layer}_in_b", _as_np(sd[f"{p}.self_attn.in_proj_bias"])),
                (f"p{layer}_out_w", _as_np(sd[f"{p}.self_attn.out_proj.weight"])),
                (f"p{layer}_out_b", _as_np(sd[f"{p}.self_attn.out_proj.bias"])),
                (f"p{layer}_ln2_w", _as_np(sd[f"{p}.norm2.weight"])),
                (f"p{layer}_ln2_b", _as_np(sd[f"{p}.norm2.bias"])),
                (f"p{layer}_ff1_w", _as_np(sd[f"{p}.linear1.weight"])),
                (f"p{layer}_ff1_b", _as_np(sd[f"{p}.linear1.bias"])),
                (f"p{layer}_ff2_w", _as_np(sd[f"{p}.linear2.weight"])),
                (f"p{layer}_ff2_b", _as_np(sd[f"{p}.linear2.bias"])),
            ]
        )

    tensors.extend(
        [
            ("ln_q_w", _as_np(sd["ln_q.weight"])),
            ("ln_q_b", _as_np(sd["ln_q.bias"])),
            ("ln_kv_w", _as_np(sd["ln_kv.weight"])),
            ("ln_kv_b", _as_np(sd["ln_kv.bias"])),
            ("c_in_w", _as_np(sd["cross.in_proj_weight"])),
            ("c_in_b", _as_np(sd["cross.in_proj_bias"])),
            ("c_out_w", _as_np(sd["cross.out_proj.weight"])),
            ("c_out_b", _as_np(sd["cross.out_proj.bias"])),
            ("ln_ff_w", _as_np(sd["ln_ff.weight"])),
            ("ln_ff_b", _as_np(sd["ln_ff.bias"])),
            ("ff1_w", _as_np(sd["ffn.0.weight"])),
            ("ff1_b", _as_np(sd["ffn.0.bias"])),
            ("ff2_w", _as_np(sd["ffn.3.weight"])),
            ("ff2_b", _as_np(sd["ffn.3.bias"])),
            ("ln_out_w", _as_np(sd["ln_out.weight"])),
            ("ln_out_b", _as_np(sd["ln_out.bias"])),
            ("readout_w", _as_np(sd["readout.weight"])[0]),
        ]
    )

    if roto is not None:
        tau, offsets = float(roto["tau"]), [float(x) for x in roto["offsets"]]
        land_class = [int(c) for c in roto["land_class"]]
        if not (np.isfinite([tau, *offsets]).all() and tau > 0):
            raise ValueError("The layer's multiplier must be above zero and every number finite")
        if len(land_class) != n_cards or any(not 0 <= c < len(offsets) for c in land_class):
            raise ValueError("The layer needs one land class per card, each with an offset")
        if offsets[0] != 0.0:
            raise ValueError("A card that is no land has no offset")
        gone = set(unknown)
        land_class = [0 if name in gone else c for name, c in zip(names, land_class, strict=True)]
        roto = {"tau": tau, "offsets": offsets, "land_class": land_class, "source": str(roto.get("source", ""))}

    header = {
        "format": 2,
        "dtype": dtype,
        "source": "MtG Kubbur DraftTransformer",
        "version": version,
        "d": d,
        "heads": heads,
        "d_ff": d_ff,
        "n_pool_layers": n_pool_layers,
        "beta": float(beta),
        "names": names,
        "unknown": sorted(unknown),
        "untrained": sorted(untrained),
        "twins": dict(sorted(twins.items())),
        **({"roto": roto} if roto is not None else {}),
        "tensors": [{"name": name, "shape": list(arr.shape)} for name, arr in tensors],
    }
    raw = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    pad = (-len(raw) - 4) % 4
    raw += b" " * pad
    np_dtype = "<f4" if dtype == "f4" else "<f2"
    body = b"".join(arr.astype(np_dtype).tobytes() for _, arr in tensors)
    return struct.pack("<I", len(raw)) + raw + body


def main(argv: list[str] | None = None) -> int:
    import torch

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--weights", type=Path, required=True, help="path to DraftTransformer weights.pt")
    ap.add_argument("--cubegpt", action="store_true", help="write the status page sort model separately")
    ap.add_argument("--draft", choices=sorted(drafts.DRAFTS), required=True)
    ap.add_argument("--beta", type=float, default=1.0, help="calibrated inverse-temperature multiplier")
    ap.add_argument("--layer", type=Path, help="the run's rotisserie layer (draft_models' layer.json)")
    ap.add_argument("--version", default="", help="override version label (default: run folder + -ema)")
    ap.add_argument("--dtype", choices=("f4", "f2"), default="f4")
    ap.add_argument("--no-ema", action="store_true", help="export raw state_dict even when ema_state_dict exists")
    ap.add_argument("--index-map", type=Path, default=DEFAULT_DRAFT_MODELS / "data/raw/indexToOracleMap.json")
    ap.add_argument("--scryfall", type=Path, default=DEFAULT_DRAFT_MODELS / "data/raw/scryfall/oracle-cards.jsonl.gz")
    args = ap.parse_args(argv)

    draft = drafts.DRAFTS[args.draft]
    state = json.loads((REPO / "data" / "kubbur" / draft.state_file).read_text(encoding="utf-8"))
    cards_path = REPO / "data" / "kubbur" / draft.cards_file
    cards_meta = json.loads(cards_path.read_text(encoding="utf-8")) if cards_path.exists() else {}
    names = sorted(set(state["remaining"]) | {c for pool in state["pools"].values() for c in pool})

    oracle_to_idx = {oid: int(i) for i, oid in json.loads(args.index_map.read_text(encoding="utf-8")).items()}
    by_name, by_front = _load_scryfall_oracles(args.scryfall)
    by_page = {_page_of(name): oid for name, oid in by_name.items()}
    twin_spec = build_bot_model.CUSTOM_TWIN.get(draft.slug, {})

    card_indices: list[int | None] = []
    twins: dict[str, str] = {}
    for name in names:
        if name in twin_spec:
            twin_name, oid = twin_spec[name]
            twins[name] = twin_name
        else:
            full = (cards_meta.get(name) or {}).get("name") or name
            oid = by_name.get(full) or by_front.get(full) or by_name.get(name) or by_front.get(name)
            oid = oid or _oracle_by_address((cards_meta.get(name) or {}).get("scryfall_uri") or "", by_page)
        card_indices.append(oracle_to_idx.get(oid) if oid else None)

    ckpt = torch.load(args.weights, map_location="cpu", weights_only=True)
    use_ema = (not args.no_ema) and (ckpt.get("ema_state_dict") is not None)
    run_name = args.weights.parent.name
    version = args.version or (f"{run_name}-ema" if use_ema else run_name)

    roto = None
    if args.layer:
        layer = json.loads(args.layer.read_text(encoding="utf-8"))
        weights = "ema" if use_ema else "raw"
        if args.weights.name != "weights.pt":
            # the layer is fitted to the run's kept pass, which is what `rotolayer.load_run` reads
            raise SystemExit(f"{args.weights}: a layer goes with the run's weights.pt, not with another pass")
        if (layer.get("run"), layer.get("weights")) != (run_name, weights):
            raise SystemExit(
                f"{args.layer}: fitted to {layer.get('run')} ({layer.get('weights')}), not to {run_name} ({weights})"
            )
        from draftmodels.rotolayer import card_land_classes  # needs draft_models' environment

        classes = card_land_classes(args.index_map.parent)
        roto = {
            "tau": layer["tau"],
            "offsets": [0.0, layer["fix"], layer["other"]],
            "land_class": [0 if ci is None else int(classes[ci]) for ci in card_indices],
            "source": f"{args.layer.parent.name}/{args.layer.name}",
        }

    blob = pack_transformer(
        ckpt,
        names,
        card_indices,
        version=version,
        twins=twins,
        beta=args.beta,
        use_ema=use_ema,
        dtype=args.dtype,
        roto=roto,
    )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    suffix = "_cubegpt.bin" if args.cubegpt else "_tf_bots.bin"
    out = OUT_DIR / draft.state_file.replace(".json", suffix)
    out.write_bytes(blob)

    (hdr_len,) = struct.unpack("<I", blob[:4])
    hdr = json.loads(blob[4 : 4 + hdr_len])
    print(
        f"{out.relative_to(REPO)}: {len(names)} cards, {len(hdr['unknown'])} unknown, "
        f"{len(hdr['untrained'])} untrained, {len(blob) / 1024:.1f} KB ({args.dtype}, {version}, beta={args.beta})"
    )
    if hdr["unknown"]:
        print(f"  unknown: {', '.join(hdr['unknown'])}")
    if "roto" in hdr:
        r = hdr["roto"]
        counts = [r["land_class"].count(c) for c in range(len(r["offsets"]))]
        print(f"  rotisserie layer: tau={r['tau']:.4f}, offsets={r['offsets']}, cards by land class={counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
