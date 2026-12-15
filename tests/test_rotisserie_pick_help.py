"""Pick help on the rotisserie page: turn order, local picks and the draft bots.

The page logic lives in two DOM-free ES modules, exercised here through node
(skipped where node is not installed). The bot model's numbers are pinned to
values read from Cube Cobra's own /api/draftbots/predict on 2026-12-15.
"""

import json
import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from scripts import fetch_rotisserie
from scripts.rotisserie import drafts, parse

ROOT = Path(__file__).parent.parent
JS = ROOT / "app" / "static" / "js"
MODEL = ROOT / "app" / "static" / "data" / "rotisserie_jol_bots.bin"
STATE = ROOT / "data" / "kubbur" / "rotisserie_jol.json"

client = TestClient(app)
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

PLAYERS = ("A", "B", "C", "D", "E", "F", "G", "H")

# The Christmas cube's custom cards and the real card the bots treat each one as.
TWINS = {
    "Piercing Glare": "Night's Whisper",
    "Breath of Belzenlok": "Read the Bones",
    "Demonic Revelation": "Corpse Churn",
    "Merchant's Plunder": "Ransack the Lab",
    "Treasure Whelp": "Goldhound",
    "Excavate": "Goblin Engineer",
}


def node(script: str, payload: dict | None = None):
    """Run an ES-module script; it prints one JSON value."""
    prelude = f"const IN = {json.dumps(payload or {})};\n"
    out = subprocess.run(
        ["node", "--input-type=module", "-e", prelude + script],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def grid(picks: int = 0, rounds: int = 45, double_after: int | None = 25) -> parse.DraftGrid:
    """An 8-player grid with the first `picks` slots filled, in draft order."""
    cells = [[""] * len(PLAYERS) for _ in range(rounds)]

    def make():
        return parse.DraftGrid(
            players=PLAYERS, rounds_total=rounds, cells=tuple(map(tuple, cells)), double_after=double_after
        )

    empty = make()
    for n, (r, p) in enumerate(parse.pick_slots(empty)[:picks]):
        cells[r][p] = f"Card {n}"
    return make()


def payload(picks: int = 0, **kwargs) -> dict:
    cube = [f"Card {n}" for n in range(360)] + ["Twin", "Twin"]
    return fetch_rotisserie.build_payload(grid(picks, **kwargs), cube, None, "2026-12-17T10:00:00Z")


LOGIC = f'import * as L from "{(JS / "rotisserie-logic.js").as_uri()}";\n'
BOTS = (
    f'import * as B from "{(JS / "rotisserie-bots.js").as_uri()}";\n'
    'import {readFileSync} from "node:fs";\n'
    f"const buf = readFileSync({json.dumps(str(MODEL))});\n"
    "const model = B.parseModel(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength));\n"
)


# ── the published pick order ──


def test_payload_lists_every_slot_in_draft_order():
    p = payload()
    assert p["slots"] == [[r, i] for r, i in parse.pick_slots(grid())]
    assert len(p["slots"]) == 360


def test_double_picks_put_the_end_seat_on_three_then_four_in_a_row():
    """Round 25 ends on the last seat, who then opens the first double step."""
    order = [PLAYERS[i] for _, i in payload()["slots"]]
    assert order[192:204] == ["A", "B", "C", "D", "E", "F", "G", "H", "H", "H", "G", "G"]
    assert order[214:220] == ["A", "A", "A", "A", "B", "B"]


def test_published_state_validates_with_slots():
    import fastjsonschema

    schema = json.loads((ROOT / "data" / "kubbur-schemas" / "rotisserie.schema.json").read_text(encoding="utf-8"))
    fastjsonschema.compile(schema)(payload(5))


# ── turn order and local picks (JS) ──


@needs_node
def test_upcoming_follows_the_published_slots():
    p = payload(3)
    got = node(LOGIC + "console.log(JSON.stringify(L.upcoming(IN).slice(0, 12).map(q => q.player)))", p)
    assert got == ["D", "E", "F", "G", "H", "H", "G", "F", "E", "D", "C", "B"]


@needs_node
def test_a_state_file_without_slots_falls_back_to_a_plain_snake():
    p = payload(0)
    del p["slots"]
    got = node(LOGIC + "console.log(JSON.stringify(L.upcoming(IN).slice(6, 10).map(q => q.player)))", p)
    assert got == ["G", "H", "H", "G"]


@needs_node
def test_turn_info_counts_cards_not_players():
    script = LOGIC + (
        "const q = L.upcoming(IN.p); const out = {};"
        "for (const who of ['C', 'D', 'H']) {"
        " const t = L.turnInfo(q, who); out[who] = [t.now, t.between.length, t.next]; }"
        "console.log(JSON.stringify(out))"
    )
    # After 3 picks D is up: C waits 10 cards, H is 4 away and then picks twice.
    assert node(script, {"p": payload(3)}) == {"C": [0, 10, True], "D": [1, 8, True], "H": [0, 4, True]}
    # In the double-pick phase a seat's turn is two cards: after pick 202 (H's
    # third in a row) G takes two, and 26 cards go before G is up again.
    assert node(script, {"p": payload(202)})["H"] == [0, 28, True]
    late = node(script, {"p": payload(202)})
    assert late["C"][0] == 0 and late["D"][0] == 0


@needs_node
def test_group_queue_collapses_a_players_consecutive_picks():
    got = node(LOGIC + "console.log(JSON.stringify(L.groupQueue(L.upcoming(IN)).slice(0, 3)))", payload(199))
    assert got == [{"player": "H", "n": 3}, {"player": "G", "n": 2}, {"player": "F", "n": 2}]


@needs_node
def test_local_picks_go_to_the_next_seats_and_update_the_state():
    script = LOGIC + (
        "const q = L.upcoming(IN.p);"
        "const r = L.applyLocal(IN.p, [{slot: q[0].slot, card: 'Twin'}, {slot: q[1].slot, card: 'Twin'}]);"
        "console.log(JSON.stringify({kept: r.kept.length, d: r.draft.pools.D, e: r.draft.pools.E,"
        " left: r.draft.remaining.filter(c => c === 'Twin').length, made: r.draft.picks_made,"
        " next: r.draft.next_player, flagged: r.draft.log.filter(e => e.local).length,"
        " untouched: IN.p.pools.D.length}))"
    )
    got = node(script, {"p": payload(3)})
    assert got == {
        "kept": 2,
        "d": ["Twin"],
        "e": ["Twin"],
        "left": 0,
        "made": 5,
        "next": "F",
        "flagged": 2,
        "untouched": 0,
    }


@needs_node
def test_local_picks_fall_away_once_the_sheet_catches_up():
    """Entered at pick 3; by the next sync the sheet holds picks 4 and 5."""
    before, after = payload(3), payload(5)
    script = LOGIC + (
        "const q = L.upcoming(IN.before);"
        "const local = [{slot: q[0].slot, card: 'Twin'}, {slot: q[1].slot, card: 'Card 300'},"
        " {slot: q[2].slot, card: 'Card 301'}];"
        "const r = L.applyLocal(IN.after, local);"
        "console.log(JSON.stringify({kept: r.kept, dropped: r.dropped, f: r.draft.pools.F,"
        " twins: r.draft.remaining.filter(c => c === 'Twin').length}))"
    )
    got = node(script, {"before": before, "after": after})
    assert got["dropped"] == 2
    assert got["kept"] == [{"slot": 5, "card": "Card 301"}]
    assert got["f"] == ["Card 301"]
    assert got["twins"] == 2  # the sheet's pick 4 was another card: nothing is double-counted


@needs_node
def test_a_local_pick_of_a_card_that_is_gone_is_dropped():
    script = LOGIC + (
        "const q = L.upcoming(IN.p);"
        "const r = L.applyLocal(IN.p, [{slot: q[0].slot, card: 'Card 0'}]);"
        "console.log(JSON.stringify({kept: r.kept.length, made: r.draft.picks_made}))"
    )
    assert node(script, {"p": payload(3)}) == {"kept": 0, "made": 3}


@needs_node
def test_taken_by_names_the_owner():
    got = node(LOGIC + "console.log(JSON.stringify(L.takenBy(IN, 'Card 1')))", payload(3))
    assert got == [{"player": "B", "round": 1, "local": False}]


# ── the bot model ──


def model_header() -> dict:
    raw = MODEL.read_bytes()
    (length,) = struct.unpack("<I", raw[:4])
    return json.loads(raw[4 : 4 + length].decode("utf-8"))


def test_model_file_covers_exactly_the_cube():
    state = json.loads(STATE.read_text(encoding="utf-8"))
    cube = set(state["remaining"]) | {c for pool in state["pools"].values() for c in pool}
    header = model_header()
    assert set(header["names"]) == cube
    assert len(header["names"]) == len(cube)
    assert set(header["unknown"]) <= cube


def test_model_file_size_matches_its_header():
    raw = MODEL.read_bytes()
    (length,) = struct.unpack("<I", raw[:4])
    count = 0
    for t in model_header()["tensors"]:
        n = 1
        for dim in t["shape"]:
            n *= dim
        count += n
    assert len(raw) == 4 + length + 2 * count
    assert (4 + length) % 2 == 0


@needs_node
def test_model_reproduces_cube_cobras_own_numbers():
    script = BOTS + (
        "const left = new Int16Array(model.names.length).fill(1);"
        "const out = {};"
        "for (const [k, pool] of Object.entries(IN)) {"
        "  const r = B.rank(model, pool.map(n => model.index.get(n)), left, 600);"
        "  out[k] = Object.fromEntries(r.map(x => [x.name, x.p]));"
        "}"
        "console.log(JSON.stringify(out))"
    )
    got = node(
        script,
        {
            "empty": [],
            "reanimator": ["Entomb", "Reanimate", "Underground Sea"],
            "artifacts": ["Tolarian Academy", "Tinker", "Mox Sapphire"],
        },
    )
    tol = 2e-3
    assert got["empty"]["Black Lotus"] == pytest.approx(0.3394, abs=tol)
    assert got["empty"]["Time Walk"] == pytest.approx(0.1000, abs=tol)
    assert got["empty"]["Ancestral Recall"] == pytest.approx(0.0991, abs=tol)
    assert got["reanimator"]["Black Lotus"] == pytest.approx(0.4877, abs=tol)
    assert got["reanimator"]["Mox Jet"] == pytest.approx(0.0743, abs=tol)
    assert got["artifacts"]["Mox Sapphire"] == pytest.approx(0.2046, abs=tol)
    assert got["artifacts"]["Sol Ring"] == pytest.approx(0.1572, abs=tol)
    assert sum(got["empty"].values()) == pytest.approx(1.0, abs=1e-9)


@needs_node
def test_bots_never_rank_a_card_that_is_gone_or_unknown():
    script = BOTS + (
        "const left = new Int16Array(model.names.length).fill(1);"
        "left[model.index.get('Black Lotus')] = 0;"
        "const names = B.rank(model, [], left, 600).map(x => x.name);"
        "console.log(JSON.stringify({lotus: names.includes('Black Lotus'), n: names.length,"
        " custom: model.unknown.filter(u => names.includes(u)), unknown: model.unknown.length}))"
    )
    got = node(script)
    assert got["lotus"] is False
    assert got["custom"] == []
    assert got["n"] == 555 - 1 - got["unknown"]


def test_every_custom_card_has_a_twin_and_none_is_unknown():
    header = model_header()
    assert header["twins"] == TWINS
    assert header["unknown"] == []
    assert set(TWINS) == {c.name for c in drafts.JOL.custom_cards}


@needs_node
def test_a_custom_card_scores_exactly_as_its_in_cube_twin():
    """Night's Whisper is in the cube, so Piercing Glare must tie with it for every
    pool, and holding both must count as holding one (the model's input is 0/1)."""
    script = BOTS + (
        "const ix = (n) => model.index.get(n);"
        "const [glare, whisper] = [ix('Piercing Glare'), ix(\"Night's Whisper\")];"
        "const pools = IN.map((p) => p.map(ix));"
        "const same = pools.map((p) => { const s = B.scores(model, p); return s[glare] === s[whisper]; });"
        "const one = B.scores(model, [whisper]);"
        "const both = B.scores(model, [whisper, glare]);"
        "const custom = B.scores(model, [glare]);"
        "const eq = (a, b) => a.every((x, i) => x === b[i]);"
        "console.log(JSON.stringify({same, bothIsOne: eq(one, both), customIsTwin: eq(one, custom)}))"
    )
    got = node(script, [[], ["Entomb", "Reanimate", "Underground Sea"], ["Tolarian Academy", "Tinker", "Mox Sapphire"]])
    assert got["same"] == [True, True, True]
    assert got["bothIsOne"] and got["customIsTwin"]


@needs_node
def test_out_of_cube_twins_follow_their_archetype():
    """Excavate (as Goblin Engineer) and Treasure Whelp (as Goldhound) are wanted by
    the decks their twins belong to and by nobody from an empty pool."""
    script = BOTS + (
        "const left = new Int16Array(model.names.length).fill(1);"
        "const out = {};"
        "for (const [k, pool] of Object.entries(IN)) {"
        "  const names = B.rank(model, pool.map(n => model.index.get(n)), left, 600).map(x => x.name);"
        "  out[k] = {excavate: names.indexOf('Excavate') + 1, whelp: names.indexOf('Treasure Whelp') + 1};"
        "}"
        "console.log(JSON.stringify(out))"
    )
    got = node(
        script,
        {
            "empty": [],
            "welder": ["Goblin Welder", "Daretti, Scrap Savant", "Mox Ruby"],
            "aggro": ["Ragavan, Nimble Pilferer", "Monastery Swiftspear", "Dragon's Rage Channeler"],
        },
    )
    assert 0 < got["welder"]["excavate"] < 60
    assert got["empty"]["excavate"] > 200
    assert 0 < got["aggro"]["whelp"] < 160
    assert got["empty"]["whelp"] > 400


@needs_node
def test_a_card_the_model_does_not_know_adds_nothing_to_a_pool():
    """Before the twins, a drafted custom card fed its unrelated Cube Cobra stand-in
    into the pool. An unknown card must leave the scores as they were."""
    script = BOTS + (
        "const lotus = model.index.get('Black Lotus');"
        "const before = B.scores(model, [lotus]);"
        "model.known[lotus] = 0;"
        "const after = B.scores(model, [lotus]);"
        "const empty = B.scores(model, []);"
        "const eq = (a, b) => a.every((x, i) => x === b[i]);"
        "console.log(JSON.stringify({changedWhenKnown: !eq(before, empty), ignoredWhenUnknown: eq(after, empty)}))"
    )
    got = node(script)
    assert got["changedWhenKnown"] and got["ignoredWhenUnknown"]


@needs_node
def test_simulation_is_repeatable_and_takes_one_card_per_pick():
    script = BOTS + (
        "const left = new Int16Array(model.names.length).fill(1);"
        "const fetch = model.index.get('Polluted Delta'); left[fetch] = 2;"
        "const pools = [[], [], [], []];"
        "const order = [0, 1, 2, 3, 3, 2, 1, 0];"
        "const run = (seed) => B.simulate(model, {pools, left, order, sims: 60, seed});"
        "const [a, b, c] = [await run(7), await run(7), await run(8)];"
        "const sum = (xs) => xs.reduce((x, y) => x + y, 0);"
        "console.log(JSON.stringify({same: String(a.taken) === String(b.taken),"
        " differs: String(a.taken) !== String(c.taken),"
        " taken: sum(Array.from(a.taken)), goneLeTaken: Array.from(a.gone).every((g, i) => g <= a.taken[i]),"
        " lotus: a.gone[model.index.get('Black Lotus')], startLeft: left[fetch]}))"
    )
    got = node(script)
    assert got["same"] and got["differs"]
    assert got["taken"] == 60 * 8  # single-copy cards: one distinct card per pick
    assert got["goneLeTaken"]
    assert got["lotus"] >= 55  # eight bot picks from a full cube: Lotus goes almost every time
    assert got["startLeft"] == 2  # the caller's counts are not consumed


# ── the page ──


def test_christmas_page_has_the_new_mount_points_and_model_link():
    body = client.get("/rotisserie/jol").text
    for token in ('id="rot-me"', 'id="rot-local"', 'id="rot-bots"', 'data-rot-ns="jol:"', "rotisserie_jol_bots.bin?v="):
        assert token in body, token


def test_a_draft_without_a_model_gets_no_bot_panel():
    body = client.get("/rotisserie").text
    assert 'id="rot-bots"' not in body
    assert 'data-rot-bots=""' in body
    assert 'id="rot-me"' in body


def test_model_file_is_served():
    r = client.get("/static/data/rotisserie_jol_bots.bin")
    assert r.status_code == 200
    assert len(r.content) == MODEL.stat().st_size


# ── Elo for the card list's sort ──


def test_elo_file_covers_the_cube_except_custom_cards():
    state = json.loads(STATE.read_text(encoding="utf-8"))
    cube = set(state["remaining"]) | {c for pool in state["pools"].values() for c in pool}
    elo = json.loads((MODEL.parent / "rotisserie_jol_elo.json").read_text(encoding="utf-8"))
    assert set(elo) <= cube
    # A custom card has no Elo of its own, even where the bots score it as a twin.
    assert cube - set(elo) == {c.name for c in drafts.JOL.custom_cards}
    assert max(elo, key=elo.get) == "Black Lotus"
    assert all(isinstance(v, int) and 500 < v < 4000 for v in elo.values())


def test_page_links_the_elo_file_only_where_it_exists():
    assert "rotisserie_jol_elo.json?v=" in client.get("/rotisserie/jol").text
    assert 'data-rot-elo=""' in client.get("/rotisserie").text


# ── role tags and combos ──

ROLES = MODEL.parent / "rotisserie_jol_roles.json"
COMBOS = MODEL.parent / "rotisserie_jol_combos.json"


def cube_names() -> set[str]:
    state = json.loads(STATE.read_text(encoding="utf-8"))
    return set(state["remaining"]) | {c for pool in state["pools"].values() for c in pool}


def test_role_file_uses_known_roles_and_cube_cards():
    data = json.loads(ROLES.read_text(encoding="utf-8"))
    keys = [r["key"] for r in data["roles"]]
    assert len(keys) == len(set(keys)) and all(r["label"] for r in data["roles"])
    assert set(data["cards"]) <= cube_names()
    for name, roles in data["cards"].items():
        assert roles and set(roles) <= set(keys), name
    # Every role is worth a menu entry.
    used = {r for roles in data["cards"].values() for r in roles}
    assert used == set(keys)
    assert "counter" in data["cards"]["Force of Will"]
    assert "reanimation" in data["cards"]["Reanimate"]


def test_combo_file_names_only_cube_cards():
    combos = json.loads(COMBOS.read_text(encoding="utf-8"))
    cube = cube_names()
    ids = [c["id"] for c in combos]
    assert len(ids) == len(set(ids))
    for combo in combos:
        assert combo["name"] and combo["what"] and len(combo["pieces"]) >= 2, combo["id"]
        for piece in combo["pieces"]:
            assert piece["any"] and set(piece["any"]) <= cube, (combo["id"], set(piece["any"]) - cube)
            assert len(piece["any"]) == len(set(piece["any"])), combo["id"]
            assert len(piece["any"]) == 1 or piece["label"], combo["id"]


def test_page_links_roles_and_combos_only_where_they_exist():
    jol, meta = client.get("/rotisserie/jol").text, client.get("/rotisserie").text
    for token in (
        "rotisserie_jol_roles.json?v=",
        "rotisserie_jol_combos.json?v=",
        'id="rot-role-filter"',
        'id="rot-combos"',
    ):
        assert token in jol, token
    for token in ('id="rot-role-filter"', 'id="rot-combos"'):
        assert token not in meta, token


COMBO = {
    "id": "x",
    "name": "X",
    "what": "",
    "pieces": [
        {"label": "", "any": ["Card 300"]},
        {"label": "Mana", "any": ["Card 301", "Card 302"]},
        {"label": "Fodder", "any": ["Card 310", "Card 311", "Card 312", "Card 313", "Card 314"]},
    ],
}


def combo_state(picks: dict[str, list[str]]) -> dict:
    """comboStatus for COMBO after the given players took the given cards."""
    p = payload(0)
    for player, taken in picks.items():
        for card in taken:
            p["pools"][player].append(card)
            p["remaining"].remove(card)
    script = LOGIC + (
        "const s = L.comboStatus(IN.p, IN.combo);"
        "const who = s.players.map(x => [x.player, x.have, x.need.map(n => n.open.length), x.blocked]);"
        "console.log(JSON.stringify({status: s.status, players: who}))"
    )
    return node(script, {"p": p, "combo": COMBO})


@needs_node
def test_combo_is_open_until_someone_holds_a_key_piece():
    assert combo_state({}) == {"status": "open", "players": []}
    # One of five fodder cards is not a key piece: nobody is "on" the combo.
    assert combo_state({"A": ["Card 310"]}) == {"status": "open", "players": []}


@needs_node
def test_combo_is_partial_for_the_holder_of_a_key_piece():
    got = combo_state({"B": ["Card 300"], "A": ["Card 301"]})
    assert got["status"] == "partial"
    # B has the single piece and still has one mana card and five fodder cards to choose from.
    # A holds one of two mana cards, which is not a key piece: A is not listed.
    assert got["players"] == [["B", ["Card 300"], [1, 5], False]]


@needs_node
def test_combo_closes_when_the_last_alternative_goes_elsewhere():
    got = combo_state({"B": ["Card 300"], "A": ["Card 301"], "C": ["Card 302"]})
    assert got == {"status": "closed", "players": [["B", ["Card 300"], [0, 5], True]]}


@needs_node
def test_combo_is_complete_when_one_player_holds_every_piece():
    got = combo_state({"B": ["Card 300", "Card 302", "Card 314"]})
    assert got["status"] == "complete"
    assert got["players"] == [["B", ["Card 300", "Card 302", "Card 314"], [], False]]
