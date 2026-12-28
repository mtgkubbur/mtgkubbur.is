"""/kvold — the learned player plays whole nights of the Christmas rotisserie against itself, to watch (unlisted).

/kvold and /kvold/<night> show every result; a result opens /kvold/<night>/<row>-<column>, that match play by play
with both hands open, seen from the row's side. Nothing is worked out here and no player runs: the plays are files in
data/kvold, made by scripts/kvold/export.py. No password, as for the draft's own pages: no public page links here.
"""

import gzip
import hashlib
import json
from functools import cache, lru_cache

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.config import DATA_DIR
from app.strings import STRINGS
from app.templating import templates

router = APIRouter()
_S = STRINGS["is"]
NIGHTS_DIR = DATA_DIR / "kvold"
SEATS = range(1, 9)
# Narrow places and the plays themselves use these; the plays' files have the same words.
SHORT = {
    1: "aggro",
    2: "Nadu",
    3: "draw-go",
    4: "red-green",
    5: "artifacts",
    6: "Tinker",
    7: "white-black",
    8: "reanimator",
}


@lru_cache(maxsize=1)
def nights() -> dict[int, dict]:
    """number -> its decks, results and places. The files change only with a deploy."""
    return {n["night"]: n for n in json.loads((NIGHTS_DIR / "nights.json").read_text(encoding="utf-8"))}


def _night(number: int) -> dict:
    if number not in nights():
        raise HTTPException(status_code=404)
    return nights()[number]


def _pair(pair: str) -> tuple[int, int]:
    """'3-6' as two different seats."""
    if len(pair) != 3 or pair[1] != "-" or not (pair[0] + pair[2]).isascii() or not (pair[0] + pair[2]).isdigit():
        raise HTTPException(status_code=404)
    row, column = int(pair[0]), int(pair[2])
    if row == column or row not in SEATS or column not in SEATS:
        raise HTTPException(status_code=404)
    return row, column


@cache
def _address(number: int, low: int, high: int) -> str:
    """Where the plays of a match are. A new version of the file has a new address, so nobody sees old plays."""
    file = NIGHTS_DIR / str(number) / f"{low}-{high}.json.gz"
    return f"/data/kvold/{number}/{low}-{high}?v={hashlib.md5(file.read_bytes()).hexdigest()[:8]}"


def _grid(night: dict) -> list[dict]:
    """The results by row, each cell from its row's side."""
    rows = []
    for r in SEATS:
        cells = []
        for c in SEATS:
            if r == c:
                cells.append(None)
                continue
            mine, theirs = night["results"][f"{r}-{c}"] if r < c else reversed(night["results"][f"{c}-{r}"])
            cells.append(
                {
                    "mine": mine,
                    "theirs": theirs,
                    "won": mine > theirs,
                    "column": c,
                    "href": f"/kvold/{night['night']}/{r}-{c}",
                }
            )
        rows.append({"seat": r, "cells": cells})
    return rows


@router.get("/kvold", response_class=HTMLResponse)
async def first_night(request: Request):
    return _overview(request, _night(min(nights())))


@router.get("/kvold/{number}", response_class=HTMLResponse)
async def one_night(request: Request, number: int):
    return _overview(request, _night(number))


def _overview(request: Request, night: dict):
    ctx = {
        "page": "kvold",
        "header_h1": _S["kvold_title"],
        "header_desc": _S["kvold_desc"],
        "night": night["night"],
        "numbers": sorted(nights()),
        "decks": {int(k): v for k, v in night["decks"].items()},
        "short": SHORT,
        "rows": _grid(night),
        "places": night["places"],
    }
    return templates.TemplateResponse(request, "kvold.html", ctx)


@router.get("/kvold/{number}/{pair}", response_class=HTMLResponse)
async def match_page(request: Request, number: int, pair: str):
    night, (row, column) = _night(number), _pair(pair)
    low, high = sorted((row, column))
    decks = {int(k): v for k, v in night["decks"].items()}
    ctx = {
        "title": f"{decks[row]} against {decks[column]}",
        "home_url": f"/kvold/{number}",
        "match": {"url": _address(number, low, high), "row": row, "decks": decks, "short": SHORT},
    }
    return templates.TemplateResponse(request, "kvold_match.html", ctx)


@router.get("/data/kvold/{number}/{pair}")
async def match_data(request: Request, number: int, pair: str):
    """A match as it was written down, packed already: some 20 kB instead of 350."""
    _night(number)
    row, column = _pair(pair)
    file = NIGHTS_DIR / str(number) / f"{row}-{column}.json.gz"
    if not file.is_file():
        raise HTTPException(status_code=404)
    body, headers = file.read_bytes(), {"Cache-Control": "public, max-age=86400", "Vary": "Accept-Encoding"}
    if "gzip" in request.headers.get("accept-encoding", ""):
        headers["Content-Encoding"] = "gzip"
    else:
        body = gzip.decompress(body)
    return Response(body, media_type="application/json", headers=headers)
