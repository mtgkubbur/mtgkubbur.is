"""/spila — an unlisted page that sends friends on to the table where they can play the cube player.

The game runs on a Fly server of its own (app mtgkubbur-table, code in player/online of the parent folder):
it needs a core to think with, and a crash there must not touch this site. The password is asked for there.
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.strings import STRINGS
from app.templating import templates

router = APIRouter()
_S = STRINGS["is"]
TABLE_URL = "https://mtgkubbur-table.fly.dev/"


@router.get("/spila", response_class=HTMLResponse)
async def spila(request: Request):
    ctx = {"page": "spila", "header_h1": _S["spila_title"], "header_desc": _S["spila_desc"], "table_url": TABLE_URL}
    return templates.TemplateResponse(request, "spila.html", ctx)
