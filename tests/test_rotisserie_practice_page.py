"""The unlisted practice rotisserie & booster drafter page."""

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


def test_jol_practice_page_renders_noindex_with_bot_urls():
    r = client.get("/rotisserie/jol/practice")
    assert r.status_code == 200
    head = re.search(r"<head[^>]*>(.*?)</head>", r.text, re.DOTALL)
    assert head and '<meta name="robots" content="noindex' in head.group(1)
    assert 'data-rot-data="/data/rotisserie/jol"' in r.text
    assert 'data-rot-ns="jol:"' in r.text
    assert "rotisserie_jol_tf_bots.bin" in r.text
    assert "rotisserie_jol_bots.bin" in r.text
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
