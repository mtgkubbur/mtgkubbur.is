"""/kvold: the nights that the network plays against itself, from files alone."""

import gzip
import json
import re
from itertools import combinations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routes.kvold import NIGHTS_DIR, SHORT, nights

client = TestClient(app)
PAIRS = [f"{a}-{b}" for a, b in combinations(range(1, 9), 2)]
HOSTS = ("https://cards.scryfall.io/", "https://mtg.design/")


def told(night, pair):
    return json.loads(gzip.decompress((NIGHTS_DIR / str(night) / f"{pair}.json.gz").read_bytes()))


@pytest.mark.parametrize("path", ["/kvold", "/kvold/1", "/kvold/3", "/kvold/1/3-6", "/kvold/2/6-3"])
def test_pages_open_and_stay_out_of_search(path):
    r = client.get(path)
    assert r.status_code == 200
    assert 'content="noindex, nofollow"' in r.text


def test_no_public_page_links_to_it():
    for path in ("/", "/throun", "/kubbar", "/dagatal", "/einvigi", "/spila", "/rotisserie/jol"):
        r = client.get(path)
        assert r.status_code == 200 and "/kvold" not in r.text


@pytest.mark.parametrize("night", sorted(nights()))
def test_a_night_shows_every_result_from_both_sides(night):
    html = client.get(f"/kvold/{night}").text
    cells = re.findall(r'<a href="/kvold/(\d+)/(\d-\d)" class="(\w+)" title="[^"]*">(\d)–(\d)</a>', html)
    want = {}
    for pair, (x, y) in nights()[night]["results"].items():
        want[pair], want[pair[::-1]] = (x, y), (y, x)
    assert len(cells) == 56 and {n for n, *_ in cells} == {str(night)}
    assert {pair: (int(x), int(y)) for _, pair, _, x, y in cells} == want
    assert all((how == "won") == (x > y) for _, _, how, x, y in cells)


@pytest.mark.parametrize("night", sorted(nights()))
def test_the_files_hold_what_the_index_says(night):
    index = nights()[night]
    assert sorted(index["results"]) == PAIRS
    won = {s: 0 for s in SHORT}
    for pair in PAIRS:
        m, (a, b) = told(night, pair), map(int, pair.split("-"))
        assert m["seats"] == [a, b] and m["score"] == index["results"][pair] and max(m["score"]) == 2
        assert [sum(g["won"] == s for g in m["games"]) for s in (0, 1)] == m["score"]
        won[a if m["score"][0] == 2 else b] += 1
        # Every card and token that is ever shown has art from a host that we know, but for a nameless emblem.
        assert all(u.startswith(HOSTS) for n, u in m["pictures"].items() if n != "an emblem")
        frames = [f for g in m["games"] for f in g["frames"]]
        shown = {c for f in frames for z in ("hand", "grave", "exile", "beside") for side in f[z] for c in side}
        shown |= {q["name"] for f in frames for side in f["board"] for q in side}
        assert shown <= set(m["pictures"])
    assert {p["deck"]: p["won"] for p in index["places"]} == won


@pytest.mark.parametrize("night", sorted(nights()))
def test_every_step_tells_something_and_none_sounds_like_the_engine(night):
    for pair in PAIRS:
        for g in told(night, pair)["games"]:
            assert all(f["did"] for f in g["frames"][1:])
            assert g["frames"][-1]["did"][-1]["text"].startswith("wins the game")
            words = " | ".join(d["text"] for f in g["frames"] for d in f["did"])
            assert not re.search(r"…|\bnull\b|undefined| ors |Lose Focus with X|discards No\b", words)


@pytest.mark.parametrize("night", sorted(nights()))
def test_a_play_stands_beside_the_table_of_its_own_turn(night):
    """The lands that paid for a spell must be seen tapped: a table from a later turn has them untapped again."""
    for pair in PAIRS:
        for n, g in enumerate(told(night, pair)["games"], 1):
            for k, f in enumerate(g["frames"]):
                turns = {d["turn"] for d in f["did"]} - {0}  # the opening hands are kept before turn 1
                assert turns <= {f["turn"]}, f"{pair}, game {n}, play {k}"
            last, loser = g["frames"][-1], 1 - g["won"]
            assert last["final"] and (last["life"][loser] <= 0 or not last["library"][loser]), f"{pair}, game {n}"


def test_supreme_verdict_is_paid_with_lands_and_mana_drain_pays_only_the_rest():
    """Seen by a visitor: the lands looked untapped, as if two colourless mana had paid for {1}{W}{W}{U}."""
    frames = told(1, "2-3")["games"][1]["frames"]
    k = next(k for k, f in enumerate(frames) if any(d["text"].startswith("casts Supreme Verdict") for d in f["did"]))
    assert frames[k - 1]["mana"][1] == [0, 0, 0, 0, 0, 2]
    lands = [[bool(q.get("tapped")) for q in f["board"][1] if q.get("land")] for f in frames[k - 1 : k + 1]]
    assert lands == [[False] * 3, [True] * 3]


def test_nothing_of_the_workshop_is_in_the_files():
    text = (NIGHTS_DIR / "nights.json").read_text(encoding="utf-8")
    text += "".join(json.dumps(told(n, p)) for n in nights() for p in PAIRS)
    for word in ("/Users/", ".pt", "christmas-warmup", "@"):
        assert word not in text


def test_a_match_comes_packed_once_and_unpacked_on_request():
    packed = client.get("/data/kvold/1/3-6")
    assert packed.headers["content-encoding"] == "gzip" and packed.headers["content-type"] == "application/json"
    assert int(packed.headers["content-length"]) < 60_000
    plain = client.get("/data/kvold/1/3-6", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
    assert packed.json() == plain.json() == told(1, "3-6")


@pytest.mark.parametrize(
    "path",
    ["/kvold/99", "/kvold/0", "/kvold/1/3-3", "/kvold/1/0-9", "/kvold/1/33-6", "/kvold/1/²-6"]
    + ["/data/kvold/99/1-2", "/data/kvold/1/6-3", "/data/kvold/1/a-b", "/data/kvold/1/%2e%2e%2fnights"],
)
def test_what_is_not_there_is_a_404(path):
    assert client.get(path).status_code == 404


def test_the_match_page_knows_its_side_and_the_version_of_its_file():
    for path, row in (("/kvold/1/3-6", 3), ("/kvold/1/6-3", 6)):
        html = client.get(path).text
        about = json.loads(html.split('id="about">')[1].split("</script>")[0])
        assert about["row"] == row and re.fullmatch(r"/data/kvold/1/3-6\?v=[0-9a-f]{8}", about["url"])
        assert client.get(about["url"]).json() == told(1, "3-6")
