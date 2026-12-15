"""Registry of rotisserie drafts the site publishes.

Standard library only (the gate job imports this on a bare runner python3).

Each draft owns its own pair of JSON files under data/kubbur/. Every file name
must start with "rotisserie": cube_rankings' mirror sync deletes anything else
in that directory (its `--exclude='rotisserie*'`). app/data.py keeps a matching
slug → file map for serving; tests/test_rotisserie_drafts.py pins the two
together.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CustomCard:
    """A card that exists only in this cube, so Scryfall cannot resolve it.

    CubeCobra stores a custom as a real base card (tag "Custom", imgUrl on
    mtg.design) and keeps the base card's name and oracle text; only the sheet
    carries the custom's own name. So the fields here are read off the card
    image itself, and the entry is written into the card cache in place of a
    Scryfall lookup.
    """

    name: str
    mana_cost: str
    cmc: int
    type_line: str
    colors: tuple[str, ...]
    image: str
    rarity: str = "common"

    def cache_entry(self) -> dict:
        return {
            "name": self.name,
            "mana_cost": self.mana_cost,
            "cmc": self.cmc,
            "type_line": self.type_line,
            "colors": list(self.colors),
            "color_identity": list(self.colors),
            "rarity": self.rarity,
            "layout": "normal",
            "produced_mana": [],
            "fetch_types": [],
            "fetch_basics_only": False,
            "img_small": self.image,
            "img_normal": self.image,
            "scryfall_uri": self.image,
            "custom": True,
        }


@dataclass(frozen=True)
class Draft:
    slug: str
    cube_name: str
    sheet_id: str
    grid_gid: str
    list_gid: str
    state_file: str
    cards_file: str
    # "gviz" is the original Meta Memories sheet's endpoint. The newer Lucky
    # Paper template merges header cells, and gviz returns them as formula
    # soup ('Anna Aron Elvar', 'Next Pick: Binni'); the plain CSV export
    # returns the clean per-seat row instead.
    endpoint: str = "gviz"
    header_row: int = 0
    # Per-player pick number after which players take two picks at a time
    # (Lucky Paper's "Double Picks After"); None means single picks throughout.
    double_after: int | None = None
    custom_cards: tuple[CustomCard, ...] = field(default_factory=tuple)
    # (sheet name, Scryfall id) for printings a name lookup cannot find.
    scryfall_pins: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    # Checked by the scheduled poll. A finished draft is checked only on a
    # manual dispatch, so its sheet (unshared, reused, hand-corrected) can
    # never hold up a live draft's sync.
    poll: bool = True

    def url(self, gid: str) -> str:
        base = f"https://docs.google.com/spreadsheets/d/{self.sheet_id}"
        if self.endpoint == "export":
            return f"{base}/export?format=csv&gid={gid}"
        return f"{base}/gviz/tq?tqx=out:csv&gid={gid}"

    @property
    def grid_url(self) -> str:
        return self.url(self.grid_gid)

    @property
    def list_url(self) -> str:
        return self.url(self.list_gid)

    def custom_entries(self) -> dict[str, dict]:
        return {c.name: c.cache_entry() for c in self.custom_cards}

    def pins(self) -> dict[str, str]:
        return dict(self.scryfall_pins)


def _mtg_design(code: str) -> str:
    return f"https://mtg.design/i/{code}.jpg"


META = Draft(
    slug="meta",
    cube_name="Meta Memories",
    sheet_id="1UlGvtJ1Lqzm6XodeSNr5vkvicIsqJAPwwjyRXAqR4XQ",
    grid_gid="1822506900",
    list_gid="0",
    state_file="rotisserie.json",
    cards_file="rotisserie_cards.json",
    poll=False,  # finished 2026-08 (360/360 picks)
)

# Christmas 2026 rotisserie on Nerva's Cube (cubecobra.com/cube/list/nerva).
# Custom cards read off their mtg.design images on 2026-12-15.
JOL = Draft(
    slug="jol",
    cube_name="Nerva’s Cube",
    sheet_id="1DI94bMvwoxqiwasxZUtglQLli_FxXpK4NsIx2ews-Ls",
    grid_gid="1822506900",
    list_gid="227188001",
    state_file="rotisserie_jol.json",
    cards_file="rotisserie_jol_cards.json",
    endpoint="export",
    header_row=2,
    double_after=25,
    custom_cards=(
        CustomCard("Piercing Glare", "{B}", 1, "Instant", ("B",), _mtg_design("qqtm36")),
        CustomCard("Demonic Revelation", "{X}{B}", 1, "Instant", ("B",), _mtg_design("wkbi66")),
        CustomCard("Breath of Belzenlok", "{B}", 1, "Sorcery", ("B",), _mtg_design("uodn55"), "rare"),
        CustomCard("Merchant's Plunder", "{1}{B}", 2, "Sorcery", ("B",), _mtg_design("eubi95")),
        CustomCard("Treasure Whelp", "{R}", 1, "Creature — Dragon", ("R",), _mtg_design("pbgr07"), "rare"),
        CustomCard("Excavate", "{R}", 1, "Sorcery", ("R",), _mtg_design("dyce46")),
    ),
    # Through the Omenpaths printings; Scryfall's oracle names are the
    # Spider-Man ones (Hobgoblin, Mantled Marauder / Spider-Woman, Stunning Savior).
    scryfall_pins=(
        ("Cam and Farrik, Havoc Duo", "a4c5097b-204f-4dd1-b2f7-81555c408dd7"),
        ("Makdee and Itla, Skysnarers", "fbf1ea21-2e90-4792-b399-111ff70a9d06"),
    ),
)

DRAFTS: dict[str, Draft] = {d.slug: d for d in (META, JOL)}
DEFAULT = META.slug
