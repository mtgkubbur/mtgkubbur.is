"""Tests for the exported IIA DraftTransformer binary and pure-JS forward pass."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS_FILE = ROOT / "app" / "static" / "js" / "rotisserie-tf-bot.js"
BIN_FILE = ROOT / "app" / "static" / "data" / "rotisserie_jol_tf_bots.bin"
STATE_FILE = ROOT / "data" / "kubbur" / "rotisserie_jol.json"

NODE = shutil.which("node") or ("/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").is_file() else None)
needs_node = pytest.mark.skipif(NODE is None, reason="node not installed")

EXPECTED_TWINS = {
    "Piercing Glare": "Night's Whisper",
    "Breath of Belzenlok": "Read the Bones",
    "Demonic Revelation": "Corpse Churn",
    "Merchant's Plunder": "Ransack the Lab",
    "Treasure Whelp": "Goldhound",
    "Excavate": "Goblin Engineer",
}


def _read_header(path: Path) -> tuple[dict, int]:
    raw = path.read_bytes()
    (hdr_len,) = struct.unpack("<I", raw[:4])
    assert (4 + hdr_len) % 4 == 0, "weights must start on a 4-byte boundary"
    header = json.loads(raw[4 : 4 + hdr_len])
    return header, len(raw) - (4 + hdr_len)


CUBEGPT = BIN_FILE.with_name("rotisserie_jol_cubegpt.bin")


@pytest.mark.parametrize("binary", [BIN_FILE, CUBEGPT])
def test_tf_bot_binary_matches_jol_cube_and_layout(binary):
    assert binary.is_file(), f"missing {binary}"
    header, body_bytes = _read_header(binary)
    assert header["format"] == 2
    assert header["dtype"] in ("f4", "f2")
    assert header["d"] % header["heads"] == 0
    assert header["beta"] > 0

    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    cube = set(state["remaining"]) | {c for pool in state["pools"].values() for c in pool}
    assert set(header["names"]) == cube
    assert len(header["names"]) == len(cube)
    assert header["twins"] == EXPECTED_TWINS

    elem_size = 4 if header["dtype"] == "f4" else 2
    expected_elems = 0
    for t in header["tensors"]:
        prod = 1
        for dim in t["shape"]:
            prod *= dim
        expected_elems += prod
    assert body_bytes == expected_elems * elem_size


def _run_node(tmp_path: Path, body: str, binary: Path = BIN_FILE) -> dict:
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    mod = tmp_path / "rotisserie-tf-bot.mjs"
    shutil.copy(JS_FILE, mod)
    script = (
        f'import * as T from "{mod.as_uri()}";\n'
        'import {readFileSync} from "node:fs";\n'
        f"const buf = readFileSync({json.dumps(str(binary))});\n"
        "const model = T.parseTfModel(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength));\n"
        + body
    )
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@needs_node
def test_js_scores_empty_and_nonempty_pool_and_subset_parity(tmp_path: Path):
    res = _run_node(
        tmp_path,
        """
        const s0 = T.scores(model, []);
        const pool = ["Ancestral Recall", "Force of Will", "Piercing Glare"].map((n) => model.index.get(n));
        const s1 = T.scores(model, pool);
        const sub = [0, 12, 55, 200, 400];
        const sSub = T.scores(model, pool, sub);
        const top5 = Array.from(s0, (u, i) => ({ name: model.names[i], u }))
          .filter((x) => Number.isFinite(x.u))
          .sort((a, b) => b.u - a.u)
          .slice(0, 5)
          .map((x) => x.name);
        const left = new Int16Array(model.names.length).fill(1);
        const probs = T.probabilities(model, s1, left);
        let pSum = 0;
        for (let i = 0; i < probs.length; i++) pSum += probs[i];
        const unknownFinite = model.unknown.filter((n) => Number.isFinite(s0[model.index.get(n)]));
        const subMatch = sub.every((i) => sSub[i] === s1[i]);
        const finiteCount = Array.from(s0).filter(Number.isFinite).length;
        console.log(JSON.stringify({
          top5, pSum, unknownFinite, subMatch, finiteCount,
          n: model.names.length, u: model.unknown.length,
        }));
        """,
    )
    assert res["unknownFinite"] == []
    assert res["finiteCount"] == res["n"] - res["u"]
    assert res["subMatch"] is True
    assert abs(res["pSum"] - 1.0) < 1e-9
    assert "Black Lotus" in res["top5"]
    assert "Time Walk" in res["top5"]
    assert "Ancestral Recall" in res["top5"]


def test_tf_bot_binary_carries_the_rotisserie_layer():
    header, _ = _read_header(BIN_FILE)
    roto = header["roto"]
    assert roto["tau"] > 0 and roto["offsets"][0] == 0.0 and len(roto["offsets"]) == 3
    assert len(roto["land_class"]) == len(header["names"])
    by_name = dict(zip(header["names"], roto["land_class"], strict=True))
    assert set(by_name.values()) == {0, 1, 2}
    # a dual, a fetch land and a land that finds any basic are fixing lands; a utility land is not
    assert [by_name[n] for n in ("Tundra", "Arid Mesa", "Prismatic Vista", "Fabled Passage")] == [1, 1, 1, 1]
    assert [by_name[n] for n in ("Strip Mine", "Library of Alexandria")] == [2, 2]
    assert [by_name[n] for n in ("Black Lotus", "Lightning Bolt")] == [0, 0]
    assert all(by_name[n] == 0 for n in header["unknown"])


@needs_node
def test_js_roto_values_are_the_layer_on_the_scores(tmp_path: Path):
    res = _run_node(
        tmp_path,
        """
        const s = T.scores(model, []);
        const v = T.rotoValues(model, s);
        const r = model.roto;
        let worst = 0, kept = true;
        for (let i = 0; i < s.length; i++) {
          const want = r.tau * s[i] + r.offsets[r.landClass[i]];
          if (Number.isFinite(s[i])) worst = Math.max(worst, Math.abs(v[i] - want));
          else kept = kept && v[i] === -Infinity;
        }
        let refused = false;
        try { T.rotoValues({ ...model, roto: null }, s); } catch { refused = true; }
        console.log(JSON.stringify({ worst, kept, refused, tau: r.tau, n: v.length, names: model.names.length }));
        """,
    )
    assert res["worst"] == 0 and res["kept"] is True and res["refused"] is True
    assert res["n"] == res["names"] and res["tau"] > 0


@needs_node
@pytest.mark.parametrize("binary", [BIN_FILE, CUBEGPT])
def test_both_pages_run_cubegpt_2_and_score_as_in_draft_models(tmp_path, binary):
    header, _ = _read_header(binary)
    assert header["version"] == "tf-cubegpt2-cc-ema"
    assert header["roto"]["source"] == "roto-layer-cubegpt2-cc/layer.json"
    # Marvel's cards are printed under other names on Arena; the model still knows them
    assert header["unknown"] == []
    scores = _run_node(
        tmp_path,
        """
        const s = T.scores(model, []);
        console.log(JSON.stringify(["Black Lotus", "Time Walk"].map(n => s[model.index.get(n)])));
        """,
        binary,
    )
    assert scores == pytest.approx([7.40544, 6.47789], abs=0.00002)
