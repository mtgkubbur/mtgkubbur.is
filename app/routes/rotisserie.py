"""Rotisserie draft pages — unlisted.

Deliberately absent from the nav and marked noindex. No authentication: the
source Google Sheets are already world-readable, so the pages disclose nothing
new and auth would be theatre. See the design spec for the full reasoning.

One status page + deckbuilder pair per draft. The original Meta Memories draft
keeps the bare /rotisserie URLs (links to it are out in the wild, and its
deckbuilder state lives under the un-namespaced localStorage keys).
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import STATIC_DIR
from app.strings import STRINGS
from app.templating import templates

router = APIRouter()
_S = STRINGS["is"]

# slug -> page config. `ns` namespaces the deckbuilder's localStorage keys:
# several players are in more than one draft, and their decks must not mix.
DRAFT_PAGES: dict[str, dict[str, str]] = {
    "meta": {
        "base": "/rotisserie",
        "data_url": "/data/rotisserie",
        "ns": "",
        "title": "rotisserie_title",
        "desc": "rotisserie_desc",
        "deck_desc": "rotisserie_deck_desc",
    },
    "jol": {
        "base": "/rotisserie/jol",
        "data_url": "/data/rotisserie/jol",
        "ns": "jol:",
        "title": "rotisserie_jol_title",
        "desc": "rotisserie_jol_desc",
        "deck_desc": "rotisserie_jol_deck_desc",
    },
}


def _extra_url(slug: str, suffix: str) -> str:
    """An optional per-draft file from scripts/rotisserie/build_bot_model.py:
    the draft-bot model (`_bots.bin`), the Elo table (`_elo.json`), the role
    tags (`_roles.json`) or the combo list (`_combos.json`).
    "" when it has not been built, which hides the feature on the page."""
    name = f"rotisserie{suffix}" if slug == "meta" else f"rotisserie_{slug}{suffix}"
    path = STATIC_DIR / "data" / name
    if not path.is_file():
        return ""
    return f"/static/data/{name}?v={int(path.stat().st_mtime)}"


def _rot(slug: str) -> dict[str, str]:
    cfg = DRAFT_PAGES[slug]
    return {
        "bots_url": _extra_url(slug, "_bots.bin"),
        "elo_url": _extra_url(slug, "_elo.json"),
        "roles_url": _extra_url(slug, "_roles.json"),
        "combos_url": _extra_url(slug, "_combos.json"),
        "slug": slug,
        "home_url": cfg["base"],
        "deck_url": f"{cfg['base']}/deck",
        "data_url": cfg["data_url"],
        "ns": cfg["ns"],
    }


def _status_page(slug: str):
    cfg = DRAFT_PAGES[slug]

    async def page(request: Request):
        ctx = {
            "page": "rotisserie",
            "header_h1": _S[cfg["title"]],
            "header_desc": _S[cfg["desc"]],
            "rot": _rot(slug),
        }
        return templates.TemplateResponse(request, "rotisserie.html", ctx)

    return page


def _deck_page(slug: str):
    cfg = DRAFT_PAGES[slug]

    async def page(request: Request):
        ctx = {
            "page": "rotisserie_deck",
            "header_h1": _S["rotisserie_deck_title"],
            "header_desc": _S[cfg["deck_desc"]],
            "rot": _rot(slug),
        }
        return templates.TemplateResponse(request, "rotisserie_deck.html", ctx)

    return page


for _slug, _cfg in DRAFT_PAGES.items():
    router.add_api_route(_cfg["base"], _status_page(_slug), methods=["GET"], response_class=HTMLResponse)
    router.add_api_route(f"{_cfg['base']}/deck", _deck_page(_slug), methods=["GET"], response_class=HTMLResponse)
