"""The practice rotisserie's rules (rotisserie-practice-logic.js), run through node."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.rotisserie import drafts, parse

ROOT = Path(__file__).resolve().parent.parent
JS_DIR = ROOT / "app" / "static" / "js"
BIN_FILE = ROOT / "app" / "static" / "data" / "rotisserie_jol_tf_bots.bin"
STATE_FILE = ROOT / "data" / "kubbur" / "rotisserie_jol.json"

NODE = shutil.which("node") or ("/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").is_file() else None)
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def run_node(tmp_path: Path, body: str) -> dict:
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    logic, bot = tmp_path / "logic.mjs", tmp_path / "bot.mjs"
    shutil.copy(JS_DIR / "rotisserie-practice-logic.js", logic)
    shutil.copy(JS_DIR / "rotisserie-tf-bot.js", bot)
    script = (
        f'import * as L from "{logic.as_uri()}";\n'
        f'import * as T from "{bot.as_uri()}";\n'
        'import {readFileSync} from "node:fs";\n'
        f"const buf = readFileSync({json.dumps(str(BIN_FILE))});\n"
        "const model = T.parseTfModel(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength));\n"
        f"const state = JSON.parse(readFileSync({json.dumps(str(STATE_FILE))}, 'utf8'));\n"
        "const copies = [...state.remaining, ...Object.values(state.pools).flat()];\n" + body
    )
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.parametrize(
    ("players", "rounds", "double_after"),
    [(8, 45, 25), (8, 45, None), (8, 44, 25), (3, 7, 2), (2, 5, 0), (5, 4, 4)],
)
def test_the_pick_order_is_the_sheet_parsers(tmp_path: Path, players: int, rounds: int, double_after: int | None):
    grid = parse.DraftGrid(
        players=tuple(f"p{i}" for i in range(players)),
        rounds_total=rounds,
        cells=tuple(("",) * players for _ in range(rounds)),
        double_after=double_after,
    )
    want = [list(slot) for slot in parse.pick_slots(grid)]
    call = f"L.buildSlots({players}, {rounds}, {json.dumps(double_after)})"
    res = run_node(tmp_path, f"console.log(JSON.stringify({call}));")
    assert res == want


def test_the_page_knows_the_christmas_drafts_double_picks():
    """The page falls back to its own slots when the state file carries none; the round
    after which picks pair up is written in the script and must be the registry's."""
    src = (JS_DIR / "rotisserie-practice.js").read_text(encoding="utf-8")
    assert f"jol: {drafts.DRAFTS['jol'].double_after} " in src


def test_a_bot_takes_its_highest_value_and_ranks_follow_values(tmp_path: Path):
    res = run_node(
        tmp_path,
        """
        const inf = -Infinity;
        console.log(JSON.stringify({
          best: L.greedyIndex([1, 5, 3]),
          tie: L.greedyIndex([2, 7, 7, 1]),
          skipsUnknown: L.greedyIndex([inf, -3, inf]),
          noneValued: L.greedyIndex([inf, inf]),
          empty: L.greedyIndex([]),
          ranks: L.rankMap(["a", "b", "c", "d", "e"], [1, 7, inf, 7, 3]),
        }));
        """,
    )
    assert res["best"] == 1
    assert res["tie"] == 1, "the first of two equal values"
    assert res["skipsUnknown"] == 1
    assert res["noneValued"] == 0 and res["empty"] == -1
    assert res["ranks"] == {"b": 1, "d": 1, "e": 3, "a": 4, "c": None}


def test_values_go_through_the_rotisserie_layer(tmp_path: Path):
    res = run_node(
        tmp_path,
        """
        // the model knows the whole cube, so one card is made unknown here
        model.known[model.index.get("Flame Slash")] = 0;
        const names = model.names;
        const pool = ["Ancestral Recall", "Force of Will"];
        const raw = T.scores(model, pool.map((n) => model.index.get(n)));
        const value = L.cardValues(T, model, names, pool);
        const r = model.roto;
        let worst = 0;
        for (let i = 0; i < names.length; i++) {
          if (!model.known[i]) continue;
          worst = Math.max(worst, Math.abs(value[i] - (r.tau * raw[i] + r.offsets[r.landClass[i]])));
        }
        // a subset of the candidates, in another order, gets the same values
        const some = ["Tundra", "Black Lotus", "Strip Mine", "Flame Slash", "Lightning Bolt"];
        const sub = L.cardValues(T, model, some, pool);
        const subSame = some.every((n, k) => Object.is(sub[k], value[model.index.get(n)]));
        const bare = { ...model, roto: null };
        const noLayer = L.cardValues(T, bare, ["Tundra"], pool)[0] === raw[model.index.get("Tundra")];
        const top = (v) => names.map((n, i) => [n, v[i]]).filter((x) => Number.isFinite(x[1]))
          .sort((a, b) => b[1] - a[1]).slice(0, 30).map((x) => x[0]);
        const lands = (list) => list.filter((n) => r.landClass[model.index.get(n)] > 0).length;
        console.log(JSON.stringify({
          worst, subSame, noLayer,
          unknown: value[model.index.get("Flame Slash")] === -Infinity,
          landsValue: lands(top(value)), landsRaw: lands(top(raw)),
          top5: top(value).filter((n) => !pool.includes(n)).slice(0, 5),
          tundra: value[model.index.get("Tundra")] - r.tau * raw[model.index.get("Tundra")],
          strip: value[model.index.get("Strip Mine")] - r.tau * raw[model.index.get("Strip Mine")],
        }));
        """,
    )
    assert res["worst"] < 1e-9
    assert res["subSame"] is True and res["noLayer"] is True
    assert res["unknown"] is True
    assert res["tundra"] == pytest.approx(0.5519617114324892) and res["strip"] == pytest.approx(0.6840990182680017)
    assert res["landsValue"] > res["landsRaw"], "the layer moves lands up the order"
    assert res["top5"][:2] == ["Black Lotus", "Time Walk"]


def test_a_whole_draft_of_bots_takes_only_cards_left_and_is_the_same_every_time(tmp_path: Path):
    res = run_node(
        tmp_path,
        """
        const shape = { nSeats: 8, yourSeat: 3, nRounds: 45, doubleAfter: 25, slots: L.buildSlots(8, 45, 25) };
        const play = () => {
          const d = L.newDraft({ ...shape, copies });
          const taken = [];
          let bad = 0;
          while (d.turn < d.slots.length) {
            const seat = d.slots[d.turn][1];
            const name = L.botPick(T, model, d.remaining, d.pools[seat]);
            const at = d.remaining.indexOf(name);
            if (at < 0 || !model.known[model.index.get(name)]) bad += 1;
            d.remaining.splice(at, 1);
            d.pools[seat].push(name);
            taken.push(name);
            d.turn += 1;
          }
          d.done = true;
          return { d, taken, bad };
        };
        const a = play();
        const b = play();
        const isLand = (n) => model.roto.landClass[model.index.get(n)] > 0;
        const first = (k) => a.taken.slice(0, k);
        // the same draft with the bare score, for the lands taken early
        const bare = { ...model, roto: null };
        const d2 = L.newDraft({ ...shape, copies });
        const taken2 = [];
        while (d2.turn < 120) {
          const seat = d2.slots[d2.turn][1];
          const name = L.botPick(T, bare, d2.remaining, d2.pools[seat]);
          d2.remaining.splice(d2.remaining.indexOf(name), 1);
          d2.pools[seat].push(name);
          taken2.push(name);
          d2.turn += 1;
        }
        console.log(JSON.stringify({
          picks: a.taken.length, bad: a.bad, same: JSON.stringify(a.taken) === JSON.stringify(b.taken),
          pools: a.d.pools.map((p) => p.length), left: a.d.remaining.length, copies: copies.length,
          first8: first(8), landsEarly: first(120).filter(isLand).length, landsEarlyBare: taken2.filter(isLand).length,
          valid: L.validSaved(JSON.parse(JSON.stringify(a.d)), (n) => model.index.has(n), copies),
        }));
        """,
    )
    assert res["picks"] == 360 and res["bad"] == 0
    assert res["pools"] == [45] * 8 and res["left"] == res["copies"] - 360
    assert res["same"] is True, "greedy bots make the same draft every time"
    assert res["first8"][0] == "Black Lotus"
    assert res["landsEarly"] > res["landsEarlyBare"], "with the layer the bots take lands earlier"
    assert res["valid"] is True


def test_only_a_whole_draft_of_this_shape_is_resumed(tmp_path: Path):
    res = run_node(
        tmp_path,
        """
        const isCard = (n) => model.index.has(n);
        const fresh = () => {
          const slots = L.buildSlots(8, 45, 25);
          const d = L.newDraft({ nSeats: 8, yourSeat: 2, nRounds: 45, doubleAfter: 25, slots, copies });
          for (let k = 0; k < 5; k++) {
            const seat = d.slots[d.turn][1];
            d.pools[seat].push(d.remaining.shift());
            d.turn += 1;
          }
          return JSON.parse(JSON.stringify(d));
        };
        const check = (change) => { const d = fresh(); change(d); return L.validSaved(d, isCard, copies); };
        console.log(JSON.stringify({
          whole: check(() => {}),
          none: L.validSaved(null, isCard, copies),
          oldShape: check((d) => { delete d.v; d.format = "rotisserie"; d.seatBots = ["blend"]; }),
          booster: L.validSaved({ format: "booster", pools: [[]], nSeats: 1 }, isCard, copies),
          strangeCard: check((d) => { d.remaining[0] = "No Such Card"; }),
          extraCopy: check((d) => { d.remaining.push(d.pools[0][0]); }),
          lostCard: check((d) => { d.remaining.pop(); }),
          turnOff: check((d) => { d.turn += 1; }),
          seatOut: check((d) => { d.yourSeat = 9; }),
          spectate: check((d) => { d.yourSeat = 0; }),
          badSlot: check((d) => { d.slots[3] = [3, 8]; }),
          halfSeat: check((d) => { d.slots[3] = [3, 0.5]; }),
          doneEarly: check((d) => { d.done = true; }),
          atTheEndNotDone: (() => {
            const d = fresh();
            while (d.turn < d.slots.length) { d.pools[d.slots[d.turn][1]].push(d.remaining.shift()); d.turn += 1; }
            return L.validSaved(d, isCard, copies);
          })(),
        }));
        """,
    )
    assert res.pop("whole") is True
    assert res == dict.fromkeys(res, False), res
