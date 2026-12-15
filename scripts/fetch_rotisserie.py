#!/usr/bin/env python3
"""Build data/kubbur/rotisserie.json and rotisserie_cards.json from the sheet.

Fail-loud by design: the source sheet is edited by hand, so invalid data must
turn the build red rather than overwrite good published state.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.rotisserie import drafts, parse, scryfall  # noqa: E402, I001

logger = logging.getLogger("rotisserie")

ROOT = Path(__file__).resolve().parent.parent
KUBBUR = ROOT / "data" / "kubbur"
STATE_PATH = KUBBUR / drafts.META.state_file
CARDS_PATH = KUBBUR / drafts.META.cards_file

CUBE_NAME = drafts.META.cube_name

# The deckbuilder (/rotisserie/deck) lets players add basic lands, so the card
# cache always carries the five basics even though the cube lists none.
BASIC_LANDS = ("Plains", "Island", "Swamp", "Mountain", "Forest")


def cache_names(cube_names: list[str]) -> list[str]:
    """Cube names plus the five basics, deduped in cube order."""
    return list(dict.fromkeys([*cube_names, *BASIC_LANDS]))


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load(path: Path) -> dict | None:
    """Load a committed JSON state file.

    Returns None only when the file is absent - the legitimate first-run case.
    A file that exists but cannot be read or parsed raises instead of
    returning None: this builder's only safety baseline is the previous
    state, and validate()'s retraction/mutation/player-set checks all become
    no-ops when previous is None, so a corrupt file must abort the build
    rather than silently disable them.

    This deliberately differs from scripts/rotisserie_changed.py's
    committed_digest(), which treats "corrupt" the same as "absent". That
    gate's question is "does this need rebuilding?", where corrupt means
    yes; this builder's question is "is it safe to overwrite the published
    state?", where corrupt means no. Do not "harmonise" the two.
    """
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError(f"{path}: exists but is unreadable/unparseable: {exc}") from exc


def build_payload(
    grid: parse.DraftGrid,
    cube_names: list[str],
    previous: dict | None,
    now: str,
    cube_name: str = CUBE_NAME,
) -> dict:
    # The digest hashes the list as the sheet has it; everything downstream
    # works on canonical names ('Steam Vents 2' -> 'Steam Vents').
    source_digest = parse.state_digest(grid, cube_names)
    cube_names = parse.canonical_cube_names(cube_names)

    # Fold 'Explore 1'/'Explore 2'-style duplicate disambiguation onto the
    # cube's names before anything downstream sees the picks; the digest
    # stays raw-cell-based, so renaming a cell still triggers a rebuild.
    cube_counts = Counter(cube_names)
    picks = [replace(p, card=parse.normalise_card(p.card, cube_counts)) for p in parse.pick_sequence(grid)]

    pools: dict[str, list[str]] = {p: [] for p in grid.players}
    for pick in picks:
        pools[pick.player].append(pick.card)

    # A pick's identity is its grid cell (round, player), not (player, card):
    # the cube lists "Explore" twice, so keying on card would collide a
    # player's two same-named picks and let the second silently inherit the
    # first's first_seen.
    seen: dict[tuple[int, str], tuple[str, str]] = {}
    for entry in (previous or {}).get("log", []):
        if entry.get("first_seen"):
            seen[(entry.get("round"), entry.get("player"))] = (entry.get("card"), entry["first_seen"])

    log = []
    for pick in picks:
        prior = seen.get((pick.round, pick.player))
        # Preserve first_seen only if that cell's card is unchanged; a cell
        # whose card changed is a different pick and gets a fresh timestamp.
        first_seen = prior[1] if prior is not None and prior[0] == pick.card else now
        log.append(
            {
                "round": pick.round,
                "seq": pick.seq,
                "player": pick.player,
                "card": pick.card,
                "first_seen": first_seen,
            }
        )
    log.reverse()  # newest first

    remaining_counter = Counter(cube_names) - Counter(c for pool in pools.values() for c in pool)
    remaining = [n for n in dict.fromkeys(cube_names) for _ in range(remaining_counter[n])]

    picks_total = grid.rounds_total * len(grid.players)
    picks_made = len(picks)
    slots = parse.pick_slots(grid)

    return {
        "generated_at": now,
        "source_digest": source_digest,
        "cube": cube_name,
        "cube_size": len(set(cube_names)),
        "rounds_total": grid.rounds_total,
        "picks_total": picks_total,
        "picks_made": picks_made,
        "current_round": _current_round(grid, slots),
        "next_player": _next_player(grid, slots),
        "players": list(grid.players),
        # Every [row, player index] cell in draft order, so the page can show
        # whose turns are coming without re-deriving the double-pick snake.
        "slots": [[r, p] for r, p in slots],
        "pools": pools,
        "remaining": remaining,
        "log": log,
    }


def _next_slot(grid: parse.DraftGrid, slots: list[tuple[int, int]]) -> tuple[int, int] | None:
    """The first empty slot after the last filled one, in draft order.

    Not slots[picks_made]: the Lucky Paper rules let a player who misses the
    12-hour window catch up later, and while that hole is open a count-based
    index would name the player who has just picked. Falls back to the
    earliest hole once everything after it is filled; None when complete.
    """
    filled = [i for i, (r, p) in enumerate(slots) if grid.cells[r][p]]
    start = filled[-1] + 1 if filled else 0
    for i in [*range(start, len(slots)), *range(start)]:
        r, p = slots[i]
        if not grid.cells[r][p]:
            return slots[i]
    return None


def _current_round(grid: parse.DraftGrid, slots: list[tuple[int, int]]) -> int:
    slot = _next_slot(grid, slots)
    return grid.rounds_total if slot is None else slot[0] + 1


def _next_player(grid: parse.DraftGrid, slots: list[tuple[int, int]]) -> str | None:
    slot = _next_slot(grid, slots)
    return None if slot is None else grid.players[slot[1]]


def validate(payload: dict, cube_names: list[str], previous: dict | None) -> None:
    cube_counts = Counter(parse.canonical_cube_names(cube_names))
    drafted = Counter(c for pool in payload["pools"].values() for c in pool)

    unknown = sorted(set(drafted) - set(cube_counts))
    if unknown:
        raise ValueError(f"picked card(s) not in the cube list: {unknown[:10]}")

    for card, count in drafted.items():
        if count > cube_counts[card]:
            raise ValueError(f"{card!r} drafted {count} time(s) but the cube lists {cube_counts[card]}")

    if not payload["players"]:
        raise ValueError("no players parsed from the draft grid")

    if previous:
        old_players = set(previous.get("players") or [])
        if old_players and old_players != set(payload["players"]):
            raise ValueError(f"player set changed: {sorted(old_players)} -> {sorted(payload['players'])}")

        # Identity is the grid cell (round, player), not (player, card): two
        # cells can share a card name (the cube lists "Explore" twice), which
        # would hide a retraction - or a mutation - behind an unrelated pick.
        old_cells = {(e["round"], e["player"]): e["card"] for e in previous.get("log", [])}
        new_cells = {(e["round"], e["player"]): e["card"] for e in payload["log"]}

        retracted = sorted(old_cells.keys() - new_cells.keys())
        if retracted:
            raise ValueError(f"previously observed pick(s) disappeared (retracted): {retracted[:10]}")

        mutated = sorted(cell for cell in old_cells.keys() & new_cells.keys() if old_cells[cell] != new_cells[cell])
        if mutated:
            changes = [f"{cell}: {old_cells[cell]!r} -> {new_cells[cell]!r}" for cell in mutated[:10]]
            raise ValueError(
                f"previously observed pick(s) were mutated, not retracted (card changed at the same cell): {changes}"
            )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--draft", choices=sorted(drafts.DRAFTS), default=drafts.DEFAULT)
    args = ap.parse_args(argv)
    draft = drafts.DRAFTS[args.draft]
    state_path, cards_path = KUBBUR / draft.state_file, KUBBUR / draft.cards_file

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    grid = parse.parse_grid(
        parse.fetch_csv(draft.grid_url), header_row=draft.header_row, double_after=draft.double_after
    )
    raw_cube = parse.parse_cube_list(parse.fetch_csv(draft.list_url))
    cube_names = parse.canonical_cube_names(raw_cube)

    dupes = sorted(n for n, c in Counter(cube_names).items() if c > 1)
    if dupes:
        logger.warning("cube list has duplicate row(s) for: %s", dupes)

    previous = _load(state_path)
    payload = build_payload(grid, raw_cube, previous, _now(), cube_name=draft.cube_name)
    validate(payload, raw_cube, previous)

    cards = scryfall.merge_cache(
        _load(cards_path) or {}, cache_names(cube_names), overrides=draft.custom_entries(), pins=draft.pins()
    )

    KUBBUR.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cards_path.write_text(json.dumps(cards, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    card_count = sum(1 for name in cards if name != scryfall.CACHE_META_KEY)
    logger.info(
        "[%s] picks %d/%d, round %d, next %s, %d remaining, %d cards cached",
        draft.slug,
        payload["picks_made"],
        payload["picks_total"],
        payload["current_round"],
        payload["next_player"],
        len(payload["remaining"]),
        card_count,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
