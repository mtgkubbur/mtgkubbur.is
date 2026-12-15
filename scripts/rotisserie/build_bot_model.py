#!/usr/bin/env python3
"""Pack Cube Cobra's draft-bot model, cut to one cube, for the rotisserie page.

The page runs the model in the visitor's browser (app/static/js/rotisserie-bots.js),
so nothing is computed on the server and nothing is asked of Cube Cobra.

Input is an .npz already cut to the cube's cards (made outside this repo from the
files Cube Cobra serves for its own in-browser draft simulator): `ids` (one slug
per card), `known`, `version`, and the weights of the encoder (cards -> 512 -> 256
-> 128) and draft decoder (128 -> 256 -> 512 -> cards). `--names` is a TSV with
`id` and `name` columns that gives each slug its card name.

Also writes `<state>_elo.json` (card name -> Cube Cobra Elo, from the same TSV's
`elo` column) for the page's "sort by Elo".

Custom cards: Cube Cobra files a custom under an unrelated real card, so the cut
model's rows for it mean nothing. Each custom in CUSTOM_TWIN is instead given the
rows of a real "twin" card, read from the full model folder (`--model`, the same
version the .npz was cut from), and the bots then treat it as that card. A custom
without a twin stays unknown: never ranked or taken, and its input row is blanked
so that holding it adds nothing to a pool.

Output layout (little-endian):
    uint32   header length in bytes
    header   UTF-8 JSON, space-padded so the weights start on an even offset
    weights  IEEE half floats, the tensors in the header's order

Dense layers are written one row per *output*, so the browser computes each
output as a dot product over a contiguous row.

    uv run --with numpy python scripts/rotisserie/build_bot_model.py \
        --npz ../rotisserie-tool/data/raw/bot-model-nerva.npz \
        --model ../rotisserie-tool/data/raw/cubecobra-model-20261111-134940 \
        --names ../rotisserie-tool/data/cards.tsv --draft jol
"""

from __future__ import annotations

import argparse
import csv
import json
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))

from scripts.rotisserie import drafts  # noqa: E402

OUT_DIR = REPO / "app" / "static" / "data"

# The sheet's name for a custom card -> the real card Cube Cobra stores it as.
# That stand-in is only a filing slot (its rules text is unrelated), so its rows
# are never used: see CUSTOM_TWIN. Matched by mtg.design image code on 2026-12-15.
CUSTOM_BASE: dict[str, dict[str, str]] = {
    "jol": {
        "Piercing Glare": "Cremate",
        "Demonic Revelation": "Erebos's Intervention",
        "Breath of Belzenlok": "Blessing of Belzenlok",
        "Merchant's Plunder": "Ransack the Lab",
        "Treasure Whelp": "Slumbering Dragon",
        "Excavate": "Excavated Wall",
    },
}

# A custom card -> the real card the bots treat it as: (name, Scryfall oracle id).
# Chosen 2026-12-15 by colour, role and power, then by where Cube Cobra's bots rank
# the candidate from an empty pool and from reanimator, artifact, red-aggro and
# Welder pools. A twin outside the cube is preferred (an in-cube twin ties with the
# custom on every score); Night's Whisper is the one in-cube twin, because the
# out-of-cube candidate (Sign in Blood, {B}{B}) ranks far too low outside black.
# No two customs may share a twin. The rules text each choice rests on:
#   Piercing Glare      {B} instant: surveil 1, draw a card, lose 1 life
#   Breath of Belzenlok {B} sorcery: surveil 2, top card to hand, lose its mana value
#   Demonic Revelation  {X}{B} instant: look at 2X, keep one (two with delirium),
#                       rest to the graveyard, lose X life
#   Merchant's Plunder  {1}{B} sorcery: Ransack the Lab over four cards, two with delirium
#   Treasure Whelp      {R} 1/1 flying Dragon: makes a Treasure on entering
#   Excavate            {R} sorcery: Reanimate for an artifact in any graveyard
CUSTOM_TWIN: dict[str, dict[str, tuple[str, str]]] = {
    "jol": {
        "Piercing Glare": ("Night's Whisper", "7ffae8f8-3006-4969-a339-6d30678f87ea"),
        "Breath of Belzenlok": ("Read the Bones", "5bf4d8d9-a2b2-4dba-ac05-9d4470a89db2"),
        "Demonic Revelation": ("Corpse Churn", "e2aeac0b-af74-4c47-9ac1-51fbf869c95f"),
        "Merchant's Plunder": ("Ransack the Lab", "9b97a7fe-c5d9-4698-a49c-183b3f1ce4db"),
        "Treasure Whelp": ("Goldhound", "b5eb72bb-897f-4911-a797-3153c31df3e0"),
        "Excavate": ("Goblin Engineer", "c1d6cce8-085f-42cb-8b0c-b6fbbf88b16a"),
    },
}

# (tensor name, npz key, transpose?) in file order. e1w stays one row per card.
TENSORS = (
    ("e1w", "e1w", False),
    ("e1b", "e1b", False),
    ("e3w", "e3w", True),
    ("e3b", "e3b", False),
    ("ebw", "ebw", True),
    ("ebb", "ebb", False),
    ("d1w", "d1w", True),
    ("d1b", "d1b", False),
    ("d3w", "d3w", True),
    ("d3b", "d3b", False),
    ("drw", "drw", True),
    ("drb", "drb", False),
)


@dataclass(frozen=True)
class TwinRows:
    """A real card's rows in the full model: into the encoder's first layer
    (`e1w`), and out of the draft decoder's last (`drw` weights, `drb` bias)."""

    name: str
    e1w: np.ndarray
    drw: np.ndarray
    drb: float


def _tfjs_weights(folder: Path, wanted: set[str]) -> dict[str, np.ndarray]:
    """The named tensors ("<layer>/<MatMul|BiasAdd>") of a TensorFlow.js model folder."""
    group = json.loads((folder / "model.json").read_text(encoding="utf-8"))["weightsManifest"][0]
    buf = b"".join((folder / path).read_bytes() for path in group["paths"])
    out, at = {}, 0
    for w in group["weights"]:
        size = int(np.prod(w["shape"]))
        key = "/".join(w["name"].split("/")[-3:-1])
        if key in wanted:
            out[key] = np.frombuffer(buf, dtype="<f4", count=size, offset=at).reshape(w["shape"])
        at += 4 * size
    if at != len(buf) or set(out) != wanted:
        raise SystemExit(f"{folder}: unexpected weight files (read {sorted(out)}, {at} of {len(buf)} bytes)")
    return out


def twin_rows(model_dir: Path, slug: str, version: str) -> dict[str, TwinRows]:
    """Each custom card's twin rows, from the full model the .npz was cut from."""
    twins = CUSTOM_TWIN.get(slug, {})
    if not twins:
        return {}
    if model_dir.name.removeprefix("cubecobra-model-") != version:
        raise SystemExit(f"{model_dir.name} is not the model version the .npz was cut from ({version})")
    column = {
        oracle: int(i)
        for i, oracle in json.loads((model_dir / "indexToOracleMap.json").read_text(encoding="utf-8")).items()
    }
    e1w = _tfjs_weights(model_dir / "encoder", {"encoder_e1/MatMul"})["encoder_e1/MatMul"]
    dec = _tfjs_weights(model_dir / "draft_decoder", {"draft_reconstruction/MatMul", "draft_reconstruction/BiasAdd"})
    out = {}
    for custom, (name, oracle) in twins.items():
        if oracle not in column:
            raise SystemExit(f"{name} (twin of {custom}) is not in the model")
        col = column[oracle]
        out[custom] = TwinRows(
            name=name,
            e1w=np.array(e1w[col]),
            drw=np.array(dec["draft_reconstruction/MatMul"][:, col]),
            drb=float(dec["draft_reconstruction/BiasAdd"][col]),
        )
    return out


def site_names(ids: list[str], names_tsv: Path, slug: str, cube: set[str]) -> tuple[list[str], list[str]]:
    """The page's card name for each model id, and the custom cards without a twin,
    which the model cannot know."""
    with names_tsv.open(encoding="utf-8", newline="") as fh:
        by_id = {row["id"]: row["name"] for row in csv.DictReader(fh, delimiter="\t")}
    custom = {base: name for name, base in CUSTOM_BASE.get(slug, {}).items()}
    names = [custom.get(by_id[i], by_id[i]) for i in ids]
    if set(names) != cube:
        raise SystemExit(
            f"model cards do not match the cube: missing {sorted(cube - set(names))}, extra {sorted(set(names) - cube)}"
        )
    return names, sorted(set(custom.values()) - set(CUSTOM_TWIN.get(slug, {})))


def site_elo(names_tsv: Path, slug: str, cube: set[str]) -> dict[str, int]:
    """Cube Cobra's Elo per card name, for the page's sort. A custom card has
    only its stand-in's Elo, which says nothing about it, so it gets none."""
    stand_ins = set(CUSTOM_BASE.get(slug, {}).values())
    with names_tsv.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    return {
        r["name"]: round(float(r["elo"]))
        for r in rows
        if r["name"] in cube and r["name"] not in stand_ins and r.get("elo")
    }


def pack(z, names: list[str], unknown: list[str], twins: dict[str, TwinRows] | None = None) -> bytes:
    twins = twins or {}
    known = {n for n, k in zip(names, z["known"].tolist(), strict=True) if k} - set(unknown)
    index = {n: i for i, n in enumerate(names)}
    tensors = {key: np.array(z[key], dtype=np.float32) for _name, key, _t in TENSORS}
    for custom, rows in twins.items():
        i = index[custom]
        tensors["e1w"][i] = rows.e1w
        tensors["drw"][:, i] = rows.drw
        tensors["drb"][i] = rows.drb
    known |= set(twins)
    for name in set(names) - known:
        tensors["e1w"][index[name]] = 0  # a stand-in's row, or none: it must add nothing to a pool
    arrays = [np.ascontiguousarray(tensors[key].T if transpose else tensors[key]) for _name, key, transpose in TENSORS]
    header = {
        "format": 1,
        "source": "Cube Cobra draft bots",
        "version": str(z["version"]),
        "names": names,
        "unknown": sorted(set(names) - known),
        "twins": {custom: rows.name for custom, rows in sorted(twins.items())},
        "tensors": [{"name": n, "shape": list(a.shape)} for (n, _k, _t), a in zip(TENSORS, arrays, strict=True)],
    }
    raw = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    raw += b" " * ((4 + len(raw)) % 2)
    body = b"".join(a.astype("<f2").tobytes() for a in arrays)
    return struct.pack("<I", len(raw)) + raw + body


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--npz", type=Path, required=True)
    ap.add_argument("--names", type=Path, required=True)
    ap.add_argument("--model", type=Path, help="full model folder; needed when the draft's custom cards have twins")
    ap.add_argument("--draft", choices=sorted(drafts.DRAFTS), required=True)
    args = ap.parse_args(argv)
    draft = drafts.DRAFTS[args.draft]

    state = json.loads((REPO / "data" / "kubbur" / draft.state_file).read_text(encoding="utf-8"))
    cube = set(state["remaining"]) | {c for pool in state["pools"].values() for c in pool}

    z = np.load(args.npz)
    names, unknown = site_names(z["ids"].tolist(), args.names, draft.slug, cube)
    if CUSTOM_TWIN.get(draft.slug) and args.model is None:
        raise SystemExit(f"--model is required: {draft.slug} has custom cards with twins")
    twins = twin_rows(args.model, draft.slug, str(z["version"])) if args.model else {}
    blob = pack(z, names, unknown, twins)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / draft.state_file.replace(".json", "_bots.bin")
    out.write_bytes(blob)
    print(f"{out.relative_to(REPO)}: {len(names)} cards, {len(unknown)} unknown, {len(blob) / 1e6:.2f} MB")
    for custom, rows in sorted(twins.items()):
        print(f"  {custom} scored as {rows.name}")

    elo = site_elo(args.names, draft.slug, cube)
    elo_out = OUT_DIR / draft.state_file.replace(".json", "_elo.json")
    elo_out.write_text(json.dumps(elo, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{elo_out.relative_to(REPO)}: {len(elo)} cards with an Elo")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
