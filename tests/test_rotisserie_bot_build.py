"""Packing the draft-bot model for the page: custom cards and their twins.

The build script is run by hand with numpy (`uv run --with numpy ...`), which is
not a dependency of the site, so these tests are skipped where numpy is absent:

    uv run --extra dev --extra data --with numpy pytest tests/test_rotisserie_bot_build.py
"""

import json
import struct

import pytest

np = pytest.importorskip("numpy")

from scripts.rotisserie import build_bot_model as build  # noqa: E402
from scripts.rotisserie import drafts  # noqa: E402

NAMES = ["Real A", "Custom With Twin", "Real B", "Custom Without Twin"]


def cut_model() -> dict:
    """A four-card model with small layers; every value survives a half float."""
    n, h = len(NAMES), 3
    rng = np.random.default_rng(1)

    def ints(*shape):
        return rng.integers(-8, 8, size=shape).astype(np.float32)

    return {
        "known": np.array([True, True, True, True]),
        "version": np.array("test"),
        "e1w": ints(n, h),
        "e1b": ints(h),
        "e3w": ints(h, h),
        "e3b": ints(h),
        "ebw": ints(h, h),
        "ebb": ints(h),
        "d1w": ints(h, h),
        "d1b": ints(h),
        "d3w": ints(h, h),
        "d3b": ints(h),
        "drw": ints(h, n),
        "drb": ints(n),
    }


def unpack(blob: bytes) -> tuple[dict, dict[str, np.ndarray]]:
    (length,) = struct.unpack("<I", blob[:4])
    header = json.loads(blob[4 : 4 + length])
    flat = np.frombuffer(blob[4 + length :], dtype="<f2").astype(np.float32)
    arrays, at = {}, 0
    for t in header["tensors"]:
        size = int(np.prod(t["shape"]))
        arrays[t["name"]] = flat[at : at + size].reshape(t["shape"])
        at += size
    assert at == len(flat)
    return header, arrays


def twin() -> build.TwinRows:
    return build.TwinRows(
        name="Real Twin",
        e1w=np.array([20, 21, 22], dtype=np.float32),
        drw=np.array([30, 31, 32], dtype=np.float32),
        drb=40.0,
    )


def test_pack_gives_a_custom_card_its_twins_rows():
    z = cut_model()
    header, w = unpack(build.pack(z, NAMES, ["Custom Without Twin"], {"Custom With Twin": twin()}))
    assert header["twins"] == {"Custom With Twin": "Real Twin"}
    assert header["unknown"] == ["Custom Without Twin"]
    assert w["e1w"][1].tolist() == [20, 21, 22]
    assert w["drw"][1].tolist() == [30, 31, 32]  # one row per output card after the transpose
    assert w["drb"][1] == 40
    # The other cards keep their own rows.
    assert w["e1w"][0].tolist() == z["e1w"][0].tolist()
    assert w["drw"][2].tolist() == z["drw"][:, 2].tolist()
    assert w["drb"][2] == z["drb"][2]


def test_pack_blanks_the_input_row_of_a_card_the_model_does_not_know():
    """The cut model keeps the stand-in's learned row under the custom's name; it
    must not reach the page, where it would count as that unrelated card."""
    z = cut_model()
    assert z["e1w"][3].any()
    _, w = unpack(build.pack(z, NAMES, ["Custom Without Twin"], {"Custom With Twin": twin()}))
    assert w["e1w"][3].tolist() == [0, 0, 0]


def test_pack_without_twins_matches_the_old_layout():
    header, _ = unpack(build.pack(cut_model(), NAMES, ["Custom Without Twin"]))
    assert header["twins"] == {}
    assert header["format"] == 1


def test_twin_table_names_only_registered_custom_cards():
    for slug, twins in build.CUSTOM_TWIN.items():
        customs = {c.name for c in drafts.DRAFTS[slug].custom_cards}
        assert set(twins) <= customs
        assert set(twins) <= set(build.CUSTOM_BASE[slug])
        # Two customs sharing a twin would be the same card to the bots.
        assert len({name for name, _ in twins.values()}) == len(twins)
