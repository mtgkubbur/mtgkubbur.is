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

Output layout (little-endian):
    uint32   header length in bytes
    header   UTF-8 JSON, space-padded so the weights start on an even offset
    weights  IEEE half floats, the tensors in the header's order

Dense layers are written one row per *output*, so the browser computes each
output as a dot product over a contiguous row.

    uv run --with numpy python scripts/rotisserie/build_bot_model.py \
        --npz ../rotisserie-tool/data/raw/bot-model-nerva.npz \
        --names ../rotisserie-tool/data/cards.tsv --draft jol
"""

from __future__ import annotations

import argparse
import csv
import json
import struct
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))

from scripts.rotisserie import drafts  # noqa: E402

OUT_DIR = REPO / "app" / "static" / "data"

# The sheet's name for a custom card -> the real card Cube Cobra stores it as.
# The model only knows the real card, so these are marked unknown and the bots
# never rank or take them. Matched by mtg.design image code on 2026-12-15.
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


def site_names(ids: list[str], names_tsv: Path, slug: str, cube: set[str]) -> tuple[list[str], list[str]]:
    """The page's card name for each model id, and the names the model does not know."""
    with names_tsv.open(encoding="utf-8", newline="") as fh:
        by_id = {row["id"]: row["name"] for row in csv.DictReader(fh, delimiter="\t")}
    custom = {base: name for name, base in CUSTOM_BASE.get(slug, {}).items()}
    names = [custom.get(by_id[i], by_id[i]) for i in ids]
    if set(names) != cube:
        raise SystemExit(
            f"model cards do not match the cube: missing {sorted(cube - set(names))}, extra {sorted(set(names) - cube)}"
        )
    return names, sorted(custom.values())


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


def pack(z, names: list[str], unknown: list[str]) -> bytes:
    known = {n for n, k in zip(names, z["known"].tolist(), strict=True) if k} - set(unknown)
    arrays = []
    for _name, key, transpose in TENSORS:
        a = np.asarray(z[key], dtype=np.float32)
        arrays.append(np.ascontiguousarray(a.T if transpose else a))
    header = {
        "format": 1,
        "source": "Cube Cobra draft bots",
        "version": str(z["version"]),
        "names": names,
        "unknown": sorted(set(names) - known),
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
    ap.add_argument("--draft", choices=sorted(drafts.DRAFTS), required=True)
    args = ap.parse_args(argv)
    draft = drafts.DRAFTS[args.draft]

    state = json.loads((REPO / "data" / "kubbur" / draft.state_file).read_text(encoding="utf-8"))
    cube = set(state["remaining"]) | {c for pool in state["pools"].values() for c in pool}

    z = np.load(args.npz)
    names, unknown = site_names(z["ids"].tolist(), args.names, draft.slug, cube)
    blob = pack(z, names, unknown)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / draft.state_file.replace(".json", "_bots.bin")
    out.write_bytes(blob)
    print(f"{out.relative_to(REPO)}: {len(names)} cards, {len(unknown)} unknown, {len(blob) / 1e6:.2f} MB")

    elo = site_elo(args.names, draft.slug, cube)
    elo_out = OUT_DIR / draft.state_file.replace(".json", "_elo.json")
    elo_out.write_text(json.dumps(elo, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{elo_out.relative_to(REPO)}: {len(elo)} cards with an Elo")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
