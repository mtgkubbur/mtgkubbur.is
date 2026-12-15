"""Parse the rotisserie Google Sheet.

Standard library only: the GitHub Actions gate job runs this with the runner's
preinstalled python3, with no dependency installation at all. Do not add imports
outside the stdlib.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

SHEET_ID = "1UlGvtJ1Lqzm6XodeSNr5vkvicIsqJAPwwjyRXAqR4XQ"
GRID_GID = "1822506900"
LIST_GID = "0"

USER_AGENT = "mtgkubbur.is/0.1 (+https://mtgkubbur.is; rotisserie draft page)"

# Column layout of the draft grid, verified 2026-08-01.
_ROUND_COL = 0
_FIRST_PLAYER_COL = 2
# Column layout of the cube list.
_CARD_COL = 1

_MAX_PLAYER_NAME = 40


@dataclass(frozen=True)
class Pick:
    round: int
    seq: int
    player: str
    card: str


@dataclass(frozen=True)
class DraftGrid:
    players: tuple[str, ...]
    rounds_total: int  # numbered grid rows = picks per player
    cells: tuple[tuple[str, ...], ...]  # cells[round_index][player_index]
    # Rows after this many are taken two at a time (Lucky Paper "Double Picks
    # After"); None = single picks throughout, the Meta Memories shape.
    double_after: int | None = None


def csv_url(gid: str, sheet_id: str = SHEET_ID) -> str:
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?tqx=out:csv&gid={gid}"


def fetch_csv(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https host
        return resp.read().decode("utf-8")


def _collapse_repeated_suffix(text: str) -> str:
    """Collapse a doubled trailing name back to a single copy.

    The header cell is formula output, and its shape has already changed twice
    under us: broken formulas produced '#REF! Name', and repairing them made
    the lookup double up instead ('Name Name', with any leading boilerplate
    such as the merged sheet title left in front, undoubled). This is a
    defence against a moving target, not gratuitous cleverness: it finds the
    longest trailing word-sequence that repeats immediately before itself and
    keeps only the trailing copy, discarding everything before it - the same
    "discard everything before the real name" policy as the '#REF!' strip
    above. Longer sequences are checked before shorter ones so a two-word
    name collapses to itself rather than being chopped mid-name.
    """
    words = text.split()
    total = len(words)
    for k in range(total // 2, 0, -1):
        if words[total - 2 * k : total - k] == words[total - k :]:
            return " ".join(words[total - k :])
    return text


def clean_player_name(raw: str) -> str:
    """Strip the broken-formula and merged-title prefixes off a header cell.

    The live sheet has yielded this in two shapes so far. Broken formulas:
    '#REF! Örvar', with the first column also carrying a merged sheet title
    that bleeds in: 'Rotisserie Draft - Meta memories #REF! Binni'. Repaired
    formulas: the name doubled instead of erroring, e.g. 'Örvar Örvar', or
    'Rotisserie Draft - Meta memories Binni Binni' for the first column. A
    fully repaired, undoubled sheet yields a bare name, which must pass
    through untouched.
    """
    # The Lucky Paper template frames the seat that picks next: '◈  Anna  ◈'.
    text = raw.replace("◈", " ").strip()
    marker = "#REF!"
    if marker in text:
        text = text.rsplit(marker, 1)[1].strip()
    return _collapse_repeated_suffix(text)


def _rows(csv_text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(csv_text)))


def parse_grid(csv_text: str, header_row: int = 0, double_after: int | None = None) -> DraftGrid:
    rows = _rows(csv_text)
    if len(rows) <= header_row:
        raise ValueError("draft grid: empty CSV")

    header = rows[header_row]
    raw_names: list[str] = []
    for col in range(_FIRST_PLAYER_COL, len(header)):
        if not header[col].strip():
            break
        raw_names.append(header[col])
    if not raw_names:
        raise ValueError("draft grid: no player columns found in header row")

    players: list[str] = []
    raw_by_name: dict[str, str] = {}
    for raw in raw_names:
        name = clean_player_name(raw)
        if not name or len(name) > _MAX_PLAYER_NAME:
            raise ValueError(f"draft grid: unparsable player name {raw!r}")
        if name in raw_by_name:
            raise ValueError(
                f"draft grid: duplicate player name {name!r} from header cells "
                f"{raw_by_name[name]!r} and {raw!r} - the cleaning logic has failed "
                "against a new header shape"
            )
        raw_by_name[name] = raw
        players.append(name)

    cells: list[tuple[str, ...]] = []
    for row in rows[header_row + 1 :]:
        if len(row) <= _ROUND_COL or not row[_ROUND_COL].strip().isdigit():
            continue
        slice_ = row[_FIRST_PLAYER_COL : _FIRST_PLAYER_COL + len(players)]
        padded = [*(c.strip() for c in slice_), *([""] * (len(players) - len(slice_)))]
        cells.append(tuple(padded))

    if not cells:
        raise ValueError("draft grid: no numbered round rows found")

    if double_after is not None and not 0 <= double_after <= len(cells):
        raise ValueError(f"draft grid: double_after={double_after} outside 0..{len(cells)} rows")

    return DraftGrid(
        players=tuple(players), rounds_total=len(cells), cells=tuple(cells), double_after=double_after
    )


def parse_cube_list(csv_text: str) -> list[str]:
    """Card names in sheet order, duplicates preserved (the cube lists Explore twice)."""
    names: list[str] = []
    for row in _rows(csv_text)[1:]:
        if len(row) > _CARD_COL and row[_CARD_COL].strip():
            names.append(row[_CARD_COL].strip())
    if not names:
        raise ValueError("cube list: no card names found")
    return names


def normalise_card(card: str, cube_counts: Mapping[str, int]) -> str:
    """Collapse a numbered duplicate pick ('Explore 1') to its cube name.

    The cube lists Explore twice, and when both copies were drafted the grid
    disambiguated them as 'Explore 1' and 'Explore 2' - names exact-match
    validation rejects (live incident 2026-08-04). Only that narrow shape is
    collapsed: the full name must not itself be a cube card, the stripped
    base must be one listed more than once (numbering a unique card is an
    anomaly, not a convention), and the copy number must be within the listed
    count. Everything else passes through untouched for validate() to reject
    loudly.
    """
    if card in cube_counts:
        return card
    base, sep, num = card.rpartition(" ")
    if sep and num.isdigit() and cube_counts.get(base, 0) >= 2 and 1 <= int(num) <= cube_counts[base]:
        return base
    return card


def canonical_cube_names(names: Sequence[str]) -> list[str]:
    """Fold a list's own duplicate numbering ('Steam Vents 2') onto the base name.

    The Lucky Paper template requires unique names, so Nerva's Cube lists its
    second copies as 'Steam Vents 2' etc. Canonicalising makes the list look
    like Meta Memories' (a name listed twice), so normalise_card() maps either
    spelling of a pick onto it and the card cache needs one real name. Only
    folds when the base name is itself listed: a real card whose name ends in
    a number is left alone.
    """
    listed = set(names)
    out: list[str] = []
    for name in names:
        base, sep, num = name.rpartition(" ")
        out.append(base if sep and num.isdigit() and base in listed else name)
    return out


def pick_slots(grid: DraftGrid) -> list[tuple[int, int]]:
    """Every (row_index, player_index) cell in draft order, filled or not.

    The draft snakes in steps: a step is one row, or - after double_after
    rows - a pair of rows that each player fills both of before passing on
    (so the end seats take four in a row). Odd steps run left-to-right, even
    steps reverse. Within a pair, a player's upper cell comes first.
    """
    n_rows, n_players = grid.rounds_total, len(grid.players)
    single = n_rows if grid.double_after is None else grid.double_after
    steps = [[r] for r in range(single)]
    steps += [list(range(r, min(r + 2, n_rows))) for r in range(single, n_rows, 2)]

    slots: list[tuple[int, int]] = []
    for step_index, rows in enumerate(steps):
        order = range(n_players) if step_index % 2 == 0 else reversed(range(n_players))
        for player_index in order:
            slots.extend((r, player_index) for r in rows)
    return slots


def pick_sequence(grid: DraftGrid) -> list[Pick]:
    """Filled cells in draft order (see pick_slots), numbered by seq."""
    picks: list[Pick] = []
    seq = 0
    for row_index, player_index in pick_slots(grid):
        card = grid.cells[row_index][player_index]
        if not card:
            continue
        seq += 1
        picks.append(Pick(round=row_index + 1, seq=seq, player=grid.players[player_index], card=card))
    return picks


def state_digest(grid: DraftGrid, cube_names: Sequence[str]) -> str:
    """Digest the normalised state only.

    Deliberately excludes the sheet's status block and raw header text, so
    repairing '#REF!' cells does not read as a pick. Raw-byte hashing would
    also work today but is brittle against that churn.
    """
    canonical = json.dumps(
        {
            "players": list(grid.players),
            "cells": [list(row) for row in grid.cells],
            "cube": list(cube_names),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
