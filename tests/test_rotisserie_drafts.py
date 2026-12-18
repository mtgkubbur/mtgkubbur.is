"""Multi-draft support: the Lucky Paper 2025 sheet shape (Christmas 2026 on
Nerva's Cube), double picks, numbered cube duplicates, custom cards, and the
per-draft pages/endpoints."""

import json
from pathlib import Path

import fastjsonschema
import pytest
from fastapi.testclient import TestClient

from app import data
from app.main import app
from app.routes.rotisserie import DRAFT_PAGES
from scripts import fetch_rotisserie as build
from scripts.rotisserie import drafts, parse, scryfall

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures" / "rotisserie"
NOW = "2026-12-15T12:00:00Z"
client = TestClient(app)


def _jol_grid() -> parse.DraftGrid:
    text = (FIXTURES / "jol_grid.csv").read_text(encoding="utf-8")
    return parse.parse_grid(text, header_row=2, double_after=2)


def _jol_cube() -> list[str]:
    return parse.parse_cube_list((FIXTURES / "jol_cube.csv").read_text(encoding="utf-8"))


# ── Sheet shape ──────────────────────────────────────────────────────────────
def test_header_row_and_next_pick_marker_are_parsed():
    grid = _jol_grid()
    assert grid.players == ("Ann", "Bea", "Cal", "Dan")  # '◈  Bea  ◈' cleaned
    assert grid.rounds_total == 6
    assert grid.double_after == 2


def test_slots_snake_single_rows_then_pairs():
    """Rows 1-2 single; rows 3-4 and 5-6 are pairs a seat fills both of,
    so the end seat (Dan) takes four in a row across the turn."""
    a, b, c, d = range(4)
    assert parse.pick_slots(_jol_grid()) == [
        (0, a), (0, b), (0, c), (0, d),
        (1, d), (1, c), (1, b), (1, a),
        (2, a), (3, a), (2, b), (3, b), (2, c), (3, c), (2, d), (3, d),
        (4, d), (5, d), (4, c), (5, c), (4, b), (5, b), (4, a), (5, a),
    ]  # fmt: skip


def test_slots_without_double_picks_are_the_plain_snake():
    grid = parse.parse_grid('"","","A","B",""\n"1","→","","",""\n"2","↪","","",""\n')
    assert parse.pick_slots(grid) == [(0, 0), (0, 1), (1, 1), (1, 0)]


def test_double_after_beyond_the_grid_is_rejected():
    with pytest.raises(ValueError, match="double_after"):
        parse.parse_grid('"","","A",""\n"1","→","",""\n', double_after=5)


def test_canonical_cube_names_folds_only_listed_bases():
    assert parse.canonical_cube_names(["Steam Vents", "Steam Vents 2", "Borborygmos 2"]) == [
        "Steam Vents",
        "Steam Vents",
        "Borborygmos 2",  # base not listed: a real name, left alone
    ]


# ── Payload ──────────────────────────────────────────────────────────────────
def test_payload_with_double_picks_and_numbered_duplicates():
    p = build.build_payload(_jol_grid(), _jol_cube(), previous=None, now=NOW, cube_name="Nerva’s Cube")
    build.validate(p, _jol_cube(), previous=None)
    assert p["cube"] == "Nerva’s Cube"
    assert p["picks_total"] == 24
    assert p["picks_made"] == 10
    # Both spellings of the doubled land fold onto one real name; both copies are gone.
    assert p["pools"]["Ann"] == ["Solitude", "Steam Vents", "Steam Vents", "Snapcaster Mage"]
    assert p["pools"]["Dan"] == ["Lightning Bolt", "Treasure Whelp"]
    assert "Steam Vents" not in p["remaining"]
    assert p["cube_size"] == 9
    # Ann took her double pick (rows 3+4); slot 10 is Bea's row-3 cell.
    assert p["next_player"] == "Bea"
    assert p["current_round"] == 3


def test_log_seq_follows_double_pick_order():
    p = build.build_payload(_jol_grid(), _jol_cube(), previous=None, now=NOW)
    oldest_first = [(e["seq"], e["player"], e["card"]) for e in reversed(p["log"])]
    assert oldest_first[4:] == [
        (5, "Dan", "Treasure Whelp"),  # snake turn: Dan picks twice in a row
        (6, "Cal", "Path to Exile"),
        (7, "Bea", "Counterspell"),
        (8, "Ann", "Steam Vents"),  # typed "Steam Vents 2" in the sheet
        (9, "Ann", "Steam Vents"),  # ...and straight into her double pick
        (10, "Ann", "Snapcaster Mage"),
    ]


def test_validate_rejects_a_third_copy_of_a_doubled_card():
    text = (FIXTURES / "jol_grid.csv").read_text(encoding="utf-8").replace("5,↪,,", "5,↪,Steam Vents,")
    grid = parse.parse_grid(text, header_row=2, double_after=2)
    p = build.build_payload(grid, _jol_cube(), previous=None, now=NOW)
    with pytest.raises(ValueError, match="Steam Vents"):
        build.validate(p, _jol_cube(), previous=None)


# ── Card cache ───────────────────────────────────────────────────────────────
def test_custom_cards_are_never_sent_to_scryfall(monkeypatch):
    asked: list[list[str]] = []

    def fake_build_cache(names):
        asked.append(list(names))
        return {n: {"name": n} for n in names}

    monkeypatch.setattr(scryfall, "build_cache", fake_build_cache)
    custom = drafts.JOL.custom_entries()
    cache = scryfall.merge_cache({}, ["Lightning Bolt", "Excavate"], overrides=custom)
    assert asked == [["Lightning Bolt"]]
    assert cache["Excavate"] == custom["Excavate"]


def test_custom_override_replaces_a_stale_cached_entry():
    stale = {
        "Excavate": {"name": "Excavate", "img_normal": "old"},
        scryfall.CACHE_META_KEY: {"version": scryfall.CACHE_VERSION},
    }
    cache = scryfall.merge_cache(stale, ["Excavate"], overrides=drafts.JOL.custom_entries())
    assert cache["Excavate"]["img_normal"] == "https://mtg.design/i/dyce46.jpg"


def test_pinned_printings_keep_the_sheet_name(monkeypatch):
    card = {"name": "Hobgoblin, Mantled Marauder", "mana_cost": "{1}{R}", "cmc": 2, "type_line": "Legendary Creature",
            "colors": ["R"], "image_uris": {"small": "s", "normal": "n"}}  # fmt: skip
    monkeypatch.setattr(scryfall, "fetch_by_id", lambda _id: card)
    monkeypatch.setattr(scryfall, "build_cache", lambda names: pytest.fail(f"name lookup for {names}"))
    cache = scryfall.merge_cache({}, ["Cam and Farrik, Havoc Duo"], pins=drafts.JOL.pins())
    assert cache["Cam and Farrik, Havoc Duo"]["name"] == "Cam and Farrik, Havoc Duo"
    assert cache["Cam and Farrik, Havoc Duo"]["img_normal"] == "n"


def test_custom_entries_satisfy_the_card_schema():
    schema = json.loads((ROOT / "data" / "kubbur-schemas" / "rotisserie_cards.schema.json").read_text(encoding="utf-8"))
    validate = fastjsonschema.compile(schema)
    validate({**drafts.JOL.custom_entries(), scryfall.CACHE_META_KEY: {"version": scryfall.CACHE_VERSION}})


# ── Registries agree ─────────────────────────────────────────────────────────
def test_every_draft_file_survives_the_cube_rankings_mirror_sync():
    """cube_rankings rsyncs data/kubbur/ with --delete --exclude='rotisserie*'."""
    for d in drafts.DRAFTS.values():
        assert d.state_file.startswith("rotisserie") and d.cards_file.startswith("rotisserie")


def test_app_and_build_registries_agree():
    assert data.ROTISSERIE_FILES == {s: (d.state_file, d.cards_file) for s, d in drafts.DRAFTS.items()}
    assert set(DRAFT_PAGES) == set(drafts.DRAFTS)


def test_meta_draft_keeps_its_original_urls_and_storage_keys():
    assert drafts.META.grid_url.endswith("/gviz/tq?tqx=out:csv&gid=1822506900")
    assert DRAFT_PAGES["meta"]["base"] == "/rotisserie"
    assert DRAFT_PAGES["meta"]["ns"] == ""


def test_draft_namespaces_are_distinct():
    namespaces = [cfg["ns"] for cfg in DRAFT_PAGES.values()]
    assert len(set(namespaces)) == len(namespaces)


# ── Pages and endpoints ──────────────────────────────────────────────────────
def test_jol_pages_render_and_point_at_their_own_draft():
    body = client.get("/rotisserie/jol").text
    assert "Jóla-rotisserie" in body
    assert 'data-rot-data="/data/rotisserie/jol"' in body
    assert 'href="/rotisserie/jol/deck"' in body
    assert '<meta name="robots" content="noindex' in body

    deck = client.get("/rotisserie/jol/deck").text
    assert 'href="/rotisserie/jol"' in deck
    assert 'data-rot-data="/data/rotisserie/jol"' in deck
    assert 'data-rot-ns="jol:"' in deck
    assert 'data-rot-deck="/rotisserie/jol/deck"' in deck


def test_meta_pages_are_unchanged_in_what_they_point_at():
    assert 'data-rot-data="/data/rotisserie"' in client.get("/rotisserie").text
    deck = client.get("/rotisserie/deck").text
    assert 'data-rot-ns=""' in deck and 'href="/rotisserie"' in deck


def test_jol_data_endpoint_serves_its_own_files():
    r = client.get("/data/rotisserie/jol")
    assert r.status_code == 200
    payload = r.json()
    assert payload["draft"]["cube"] == "Nerva’s Cube"
    assert "Excavate" in payload["cards"]


def test_unknown_draft_slug_is_404():
    assert client.get("/data/rotisserie/nope").status_code == 404
    assert client.get("/rotisserie/nope").status_code == 404


@pytest.mark.parametrize("path", ["/", "/throun", "/einvigi", "/kubbar", "/dagatal", "/methods"])
def test_jol_pages_are_absent_from_public_pages(path):
    body = client.get(path).text
    assert "/rotisserie/jol" not in body


def test_next_player_skips_past_a_missed_pick():
    """Aron Freyr misses his pick; Binni picks anyway. Next is Aron Elvar, not
    Binni (the review's live-grid repro, 2026-12-15)."""
    grid = parse.parse_grid(
        '"","","Anna","Aron Freyr","Binni","Aron Elvar",""\n"1","→","Solitude","","Lightning Bolt","",""\n'
    )
    p = build.build_payload(grid, ["Solitude", "Lightning Bolt"], previous=None, now=NOW)
    assert p["next_player"] == "Aron Elvar"
    assert p["current_round"] == 1


def test_next_player_returns_to_the_hole_once_everything_after_is_filled():
    grid = parse.parse_grid('"","","A","B",""\n"1","→","Solitude","",""\n"2","↪","Opt","Ponder",""\n')
    p = build.build_payload(grid, ["Solitude", "Opt", "Ponder"], previous=None, now=NOW)
    assert p["next_player"] == "B"
    assert p["current_round"] == 1


def test_only_live_drafts_are_polled_on_the_schedule():
    from scripts import rotisserie_changed as gate

    assert [d.slug for d in gate.drafts_to_check("schedule")] == ["jol"]
    assert [d.slug for d in gate.drafts_to_check("workflow_dispatch")] == ["meta", "jol"]


def test_gate_isolates_a_broken_sheet(monkeypatch, tmp_path):
    from scripts import rotisserie_changed as gate

    def fake_digest(draft):
        if draft.slug == "meta":
            raise OSError("HTTP Error 404")
        return "sha256:new"

    monkeypatch.setattr(gate, "current_digest", fake_digest)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert gate.main() == 0
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines[:3] == ["changed=true", "drafts=jol", "failed=meta"]
    # the fourth line says whether to keep polling; it follows the committed state, not this test
    assert lines[3:] in (["live=true"], ["live=false"])
