"""The unlisted practice rotisserie page."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.strings import STRINGS

client = TestClient(app)
S = STRINGS["is"]

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "app" / "templates" / "rotisserie_practice.html"
_JINJA_SYNTAX = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", re.DOTALL)


def test_jol_practice_page_renders_noindex_with_the_model_url():
    r = client.get("/rotisserie/jol/practice")
    assert r.status_code == 200
    head = re.search(r"<head[^>]*>(.*?)</head>", r.text, re.DOTALL)
    assert head and '<meta name="robots" content="noindex' in head.group(1)
    assert 'data-rot-data="/data/rotisserie/jol"' in r.text
    assert 'data-rot-ns="jol:"' in r.text
    assert "rotisserie_jol_tf_bots.bin" in r.text
    assert "rotisserie_jol_bots.bin" not in r.text, "the page runs the Transformer alone"
    assert "/static/js/rotisserie-practice.js" in r.text
    assert 'href="/rotisserie/jol"' in r.text


def test_jol_status_links_to_practice_and_meta_does_not():
    assert 'href="/rotisserie/jol/practice"' in client.get("/rotisserie/jol").text
    assert 'href="/rotisserie/practice"' not in client.get("/rotisserie").text
    assert client.get("/rotisserie/practice").status_code == 404


@pytest.mark.parametrize("path", ["/", "/throun", "/einvigi", "/kubbar", "/dagatal", "/methods"])
def test_practice_page_is_absent_from_public_pages(path: str):
    assert "/rotisserie/jol/practice" not in client.get(path).text


def test_practice_template_uses_strings_table():
    stripped = _JINJA_SYNTAX.sub("", TEMPLATE_PATH.read_text(encoding="utf-8"))
    for key, val in S.items():
        if key.startswith("rotisserie_practice_") and len(val) >= 5 and "{" not in val:
            assert val not in stripped, f"Literal copy {val!r} ({key}) found in rotisserie_practice.html"


def test_practice_page_has_one_setting_and_shows_the_ranking_by_default():
    html = client.get("/rotisserie/jol/practice").text
    setup = html[html.index('id="rp-setup"') : html.index('id="rp-active"')]
    assert re.findall(r"<(?:select|input)[^>]*id=\"([^\"]+)\"", setup) == ["rp-your-seat"]
    for gone in ("rp-format", "rp-seats", "rp-mode", "rp-seed", "rp-rounds", "rp-packs", "rp-fill-bot", "rp-topk"):
        assert f'id="{gone}"' not in html
    assert re.search(r'<input id="rp-peek" type="checkbox" checked />', html)
    assert S["rotisserie_practice_caveat"] in html


def test_practice_page_tells_players_nothing_of_the_models_insides():
    # owner, 2026-12-17: players need no land offsets, model version or training history
    copy = " ".join(v for k, v in S.items() if k.startswith("rotisserie_practice_")).lower()
    for word in ("transformer", "booster", "lönd", "+"):
        assert word not in copy, word
    js = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "rotisserie-practice.js"
    src = js.read_text(encoding="utf-8")
    assert "offsets" not in src and ".version" not in src


def test_practice_script_imports_exist_with_their_versions():
    js = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
    src = (js / "rotisserie-practice.js").read_text(encoding="utf-8")
    imports = re.findall(r'from "\./([\w-]+\.js)\?v=\d+"', src)
    assert imports == ["rotisserie-practice-logic.js", "rotisserie-tf-bot.js"]
    assert all((js / name).is_file() for name in imports)
    assert "rotisserie-bots.js" not in src, "Cube Cobra's model is not loaded on this page"


STATUS_JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "rotisserie.js"


def test_status_page_offers_the_cubegpt_sort_only_where_the_model_is():
    # the server's half: the model's address is on the page only where the file is
    assert 'data-rot-tf-bots="/static/data/rotisserie_jol_tf_bots.bin?v=' in client.get("/rotisserie/jol").text
    assert 'data-rot-tf-bots=""' in client.get("/rotisserie").text
    assert S["rotisserie_sort_gpt"] == "CubeGPT"
    # the script's half: it reads that address and the sort is on the menu only with one
    src = STATUS_JS.read_text(encoding="utf-8")
    assert 'const TF_BOTS_URL = ROOT?.dataset.rotTfBots || "";' in src
    entry = src[src.index('key: "gpt"') :]
    entry = entry[: entry.index("\n  },")]
    assert re.search(r"when: \(\) => Boolean\(TF_BOTS_URL\),", entry), entry
    assert "fetch(TF_BOTS_URL)" in src


def test_status_script_loads_the_model_with_the_practice_pages_modules():
    # one copy of each module in a browser's cache, and one reading of the model on both pages
    js = STATUS_JS.parent
    src = STATUS_JS.read_text(encoding="utf-8")
    quoted = r'"\./(rotisserie-(?:practice-logic|tf-bot)\.js\?v=\d+)"'
    practice = re.findall(quoted, (js / "rotisserie-practice.js").read_text(encoding="utf-8"))
    assert sorted(re.findall(quoted, src)) == sorted(practice) and len(practice) == 2
    # fetched when the sort is chosen, never with the page: each is named once, inside import(...)
    assert len(re.findall(r"import\(" + quoted + r"\)", src)) == 2


def test_every_string_the_status_script_asks_for_exists():
    keys = set(re.findall(r"\bS\.(\w+)", STATUS_JS.read_text(encoding="utf-8")))
    assert {"rotisserie_sort_gpt", "rotisserie_gpt_unknown", "rotisserie_practice_caveat"} <= keys
    assert not sorted(k for k in keys if k not in S)


def test_the_status_page_names_the_cards_cubegpt_cannot_value():
    src = STATUS_JS.read_text(encoding="utf-8")
    assert "gpt.model.unknown" in src and "S.rotisserie_gpt_unknown" in src
    assert "{list}" in S["rotisserie_gpt_unknown"]


def test_every_string_the_practice_script_asks_for_exists():
    js = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "rotisserie-practice.js"
    used = set(re.findall(r"\bS\.(rotisserie_\w+)", js.read_text(encoding="utf-8")))
    assert used and used <= set(S), sorted(used - set(S))


def test_cube_cobras_model_alone_makes_no_practice_page(monkeypatch):
    """The page runs the Transformer alone: a draft with only Cube Cobra's file gets neither link nor page."""
    from app.routes import rotisserie as route

    real = route._extra_url
    without_tf = lambda slug, suffix: "" if suffix == "_tf_bots.bin" else real(slug, suffix)  # noqa: E731
    monkeypatch.setattr(route, "_extra_url", without_tf)
    assert route._rot("jol")["bots_url"], "the draft still has Cube Cobra's file"
    assert 'href="/rotisserie/jol/practice"' not in client.get("/rotisserie/jol").text
    assert client.get("/rotisserie/jol/practice").status_code == 404
