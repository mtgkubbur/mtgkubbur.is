"""The nights that the network has played out with itself, as the files that /kvold reads.

    python scripts/kvold/export.py NIGHT_FOLDER [NIGHT_FOLDER ...]      numbered in that order, from --first (1)

A night folder comes from night.py of the learned player (its own repository): night.json with the results, and
A-B.show.json.gz with every play of a match and the whole table after it. No table and no result is changed here. This
script adds art for what Scryfall can't find by name (the cube's own cards, tokens, the backs of cards), says every play
as a player would (and says nothing that the tables before and after contradict), and writes an index of the results.
Standard library only. It asks Scryfall once for the tokens' art. Numbers that are online stay as they are, for links to
a match carry them: a later night gets the next number.
"""

# ruff: noqa: E501  (the long lines are the engine's sentences, better read whole)
import argparse
import collections
import gzip
import json
import pathlib
import re
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "kvold"
CARDS = ROOT / "data" / "kubbur" / "rotisserie_jol_cards.json"  # the draft's cards, the cube's own ones with their art
API = "https://api.scryfall.com/cards"
SHORT = {
    1: "aggro",
    2: "Nadu",
    3: "draw-go",
    4: "red-green",
    5: "artifacts",
    6: "Tinker",
    7: "white-black",
    8: "reanimator",
}  # as in app/routes/kvold.py

# ---- The engine's rules text, as a player would say it --------------------------------------------------------------
CUT = r".*?(?=\)(?:,|$)|$)"  # the rest of a sentence that was cut off, up to the bracket that closes it
KINDS = r"(\w+(?: or \w+)+)"
ONE = r"\b(1) ((?:(?!from\b|to\b|the\b|target\b|of\b|each\b|and\b|or\b|with\b)[\w+/−-]+ ){0,3}?)(card|counter|token)s\b"
WORDS = [
    # Whole abilities that nobody would say like this; most were cut off in the middle.
    (
        r"Choose 0 cards from the top 3 cards of its library: Do nothing\b" + CUT,
        "look at the top 3 cards and put them back in any order",
    ),
    (
        r"Choose 1 cards from the cards exiled with this permanent: If the number of land\b" + CUT,
        "put an exiled card into the graveyard: a Treasure for a land, a Rogue for another card",
    ),
    (
        r"Choose up to 1 noncreature nonland cards from the top 4 cards of its library: Return the\b" + CUT,
        "look at the top 4 cards for a noncreature, nonland card",
    ),
    (
        r"Draw 3 cards\. Choose 1 cards from its hand: Put the selected card on top of its owner's\b" + CUT,
        "draw 3 cards, then put 2 back on top",
    ),
    (
        r"Choose up to 1 cards from the top card of target player's library: Put the selected card\b" + CUT,
        "look at the top card of a library, which may go to the bottom",
    ),
    (
        r"Target \(artifact or creature\) permanent loses all abilities\. Target \(artifact or\b" + CUT,
        "target artifact or creature becomes a 3/3 Elk without abilities",
    ),
    (
        r"Choose 1 target \(artifact or creature\) permanent it controls\. Exchange control of all\b" + CUT,
        "exchange control of its artifact or creature and a creature with power 3 or less",
    ),
    (
        r"Choose up to 1 artifact cards with mana value 1 or less from its library: Reveal the\b" + CUT,
        "search for an artifact card with mana value 1 or less",
    ),
    (
        r"Create 1 Cat Warrior token\. For each Cat Warrior token created this way, if the number of\b" + CUT,
        "create a Cat Warrior; with another red permanent, damage for each creature it controls",
    ),
    (
        r"Untap target \(artifact or creature\) permanent\. If that target is an artifact \(creature\)\W" + CUT,
        "untap target artifact or creature; an artifact creature gets a +1/+1 counter",
    ),
    (
        r"Whenever a creature attacks it ors? a planeswalker it controls until its next turn, It\b" + CUT,
        "creatures that attack it or its planeswalkers get -1/-0 until its next turn",
    ),
    (
        r"Draw a card\. At the beginning of each player's end step \(the next time only\), It may\b" + CUT,
        "draw a card; untap up to 2 lands at the end step",
    ),
    (r"Roll a d6\. If the result is at least 1 and\b" + CUT, "roll a die"),
    (
        r"Return target \(artifact or creature or enchantment\) permanent to its owner's hand\. Draw a\b" + CUT,
        "return target artifact, creature or enchantment to its owner's hand and draw a card",
    ),
    (
        r"Exile target card from a graveyard\. If a \(artifact or\b" + CUT,
        "exile target card from a graveyard; for a permanent card it gets a +1/+1 counter",
    ),
    (
        r"Put 1 \+1/\+1 counters on target creature\. Target creature gains first strike until end of\b" + CUT,
        "target creature gets a +1/+1 counter, and first strike until end of turn",
    ),
    (
        r"Get an emblem with “At the beginning of combat on its turn, put three \+1/\+1 counters on\b" + CUT,
        "an emblem: three +1/+1 counters on an artifact at each of its combats",
    ),
    (
        r"Get an emblem with “Whenever it draws a card, exile target permanent an opponent\b" + CUT,
        "an emblem: whenever it draws a card, exile target permanent of the opponent",
    ),
    (
        r"Shuffle its library\. Exile the top card of its library\. It may play it this turn\b" + CUT,
        "shuffle, exile the top card and play it for free this turn",
    ),
    (r"If this is Spirit permanent: This becomes Kithkin Spirit Warrior\. This\b" + CUT, "it becomes a 4/4"),
    (
        r"Return target \(instant or sorcery\) card in its graveyard to its owner's hand\. If that\b" + CUT,
        "return target instant or sorcery card from its graveyard to its hand",
    ),
    (
        r"target opponent reveals their hand\. It chooses a \(instant or sorcery\) card from it; that\b" + CUT,
        "the opponent discards an instant or sorcery card of its choice",
    ),
    (
        r"each opponent chooses 1 from among each nontoken creature they control\. Then: each\b" + CUT,
        "each opponent sacrifices a nontoken creature",
    ),
    (
        r"Draw a card\. If the number of cards drawn this way is at least 1: Discard a card",
        "draw a card, then discard a card",
    ),
    (r"target opponent loses 2 life\. It gains 2 life", "drain 2 life"),
    (
        r"At the beginning of its upkeep: It loses the number of burden counters of this life",
        "At the beginning of its upkeep: It loses 1 life for each burden counter on this",
    ),
    (
        r"Put 1 burden counters on this\. Draw the number of burden counters of this cards",
        "put a burden counter on this, then draw a card for each of them",
    ),
    (r"each player sacrifices the remembered objects they control", "what it brought into play is sacrificed"),
    (
        r"Mill the amount of the triggering event \(damage dealt or life lost\) cards\b.*$",
        "mill that many cards, one of them may go to the hand",
    ),
    (
        r"If the number of that permanent now in a graveyard is greater than 0: It may exile that permanent with this\b.*$",
        "It may exile the discarded card with this",
    ),
    (
        r"Choose up to 1 (\w+) or (\w+) cards from its library: Put the selected card onto the battlefield\b.*$",
        r"search for a \1 or \2 and put it into play",
    ),
    (
        r"It may choose 0–1 Equipment cards from its library: Reveal the selected card\b.*$",
        "it may search for an Equipment card",
    ),
    (
        r"Repeat the number of spells cast before the triggering spell this turn times: Copy it\b.*$",
        "copy it for each spell cast before it this turn",
    ),
    (
        r"If it isn't the case that this spell was cast from a graveyard and its escape cost was paid\b.*$",
        "sacrifice it unless it escaped",
    ),
    (
        r"Whenever a card that is this permanent is put into a graveyard from anywhere \(while this is in its graveyard\): this object's owner shuffles",
        "When this is put into a graveyard from anywhere: its owner shuffles",
    ),
    (
        r"Flip a coin\. If it isn't the case that it wins the flip: Deal 3 damage to it",
        "flip a coin; if it loses the flip, 3 damage to it",
    ),
    (
        r"Reveal the top card of its library\. Return cards moved by the latest mill or discard to its owner's hand\b.*$",
        "the top card of its library goes to the hand and costs life equal to its mana value",
    ),
    (
        r"\b([Ii])ts controller does this: It gains life equal to target creature's power",
        r"\1ts controller gains life equal to its power",
    ),
    (r"\beach opponent does this: Exile its graveyard", "each opponent's graveyard is exiled"),
    (r"\bthat player does this: It may\b", "that player may"),
    (r" does this: ", ": "),
    # Single words.
    (r"\b([Ii]t) ors\b", r"\1 or"),
    (r"\b([Ii]t)'ve\b", r"\1 has"),
    (r"\bdrews\b", "drew"),
    (r"\btarget any target\b", "any target"),
    (r" removed energy\b", " energy"),
    (r"(-\d+)/\+0\b", r"\1/-0"),
    (r" — event: .*$", ""),
    (r"\(artifact or battle or creature or enchantment or land or planeswalker\) card(s?)", r"permanent card\1"),
    (
        r"\b(?:white or blue or black or red or green|white or black or blue or red or green) permanent",
        "coloured permanent",
    ),
    (rf"\({KINDS}\) permanents?\b", r"\1"),
    (rf"\({KINDS}\) (card|spell)", r"\1 \2"),
    (
        r"\b([Aa]) (?=(?:artifact|enchantment|instant|opponent|equipped|emblem|Island|energy|untapped|Elemental|Eldrazi|Illusion|Inkling|Orc|Incubator)\b)",
        r"\1n ",
    ),
    (ONE, r"\1 \2\3"),
]
# A choice on the way (`SOURCE: WORDS`). The engine often names the card that asked before, so the few that can't be
# told apart lose the name, and those that only one card of these decks offers get the right one.
CHOICES = [
    (r"^.+?: Assign (\d+) to (.+?) \(target \d+, \d+ remaining\)$", r"assigns \1 damage to \2"),
    (
        r"^.+?: (Search|Shuffle) its library$",
        lambda m: {"Search": "searches", "Shuffle": "shuffles"}[m[1]] + " its library",
    ),
    (
        r"^.+?: On (top|the bottom)$",
        lambda m: f"puts it on {'the top' if m[1] == 'top' else 'the bottom'} of the library",
    ),
    (
        r"^.+?: (Destroy target artifact or enchantment|It gains 4 life|Put 2 \+1/\+1 counters on this)$",
        r"Knight of Autumn: \1",
    ),
    (r"^(.+): Dauthi Voidwalker: Exile instead$", r"\1 is exiled instead, by Dauthi Voidwalker"),
    (r"^discards No$", "discards nothing"),
    (r"\b([\w-]+) takes ([^;]+); \2 from the hand is exiled", r"\1 exiles \2 from the hand"),
    (r"\b([\w-]+) and \1$", r"\1"),  # `aimed at reanimator and reanimator`
]
WORDS, CHOICES = ([(re.compile(a), b) for a, b in x] for x in (WORDS, CHOICES))
WRONG = re.compile(
    r"\bit ors\b|\b[Ii]t've\b|\btarget any target\b|\b1 (?:\+1/\+1 )?(?:cards|counters|tokens)\b|\ba (?:artifact|enchantment|instant|opponent)\b|\bnull\b|\bNone\b|undefined|\bdrews\b|\bdoes this:|\bobject \d"
)


def said(text):
    for a, b in WORDS + CHOICES:
        text = a.sub(b, text)
    return text


# ---- Plays that say what didn't happen ------------------------------------------------------------------------------
LOOTS = {
    "The Echoverse Fulcrum",
    "Smuggler's Copter",
    "Sphinx of False Conclusions",
    "Currency Converter",
    "Jace, Vryn's Prodigy",
}  # draw a card, then discard one
CHANNELS = {
    "Boseiju, Who Endures",
    "Otawara, Soaring City",
}  # any other card of these decks that is used by discarding it is cycled
CHOSEN = re.compile(r"(finds|takes|keeps|puts|searches|shuffles) ")
fixes = collections.Counter()


def mended(game, names, cards):
    """The plays put right by the tables before and after them. `names`: the two decks, `cards`: every card of the match."""
    frames, aimed = game["frames"], set()

    def say(d, rule, text):
        fixes[rule] += 1
        d["text"] = text

    for i, f in enumerate(frames):
        p, did = frames[i - 1] if i else f, f["did"]
        now = {k["id"] for k in f["stack"]}
        left = [k for k in p["stack"] if k["id"] not in now]
        abilities, had = {k["name"] for k in left if not k["spell"]}, {q["id"] for b in p["board"] for q in b}
        busy = abilities | {m[1] for d in did if (m := re.match(r"(?:uses )?(.+?)(?:: | \(|$)", d["text"]))}
        for d in list(did):
            side, text = d["side"], d["text"]
            if m := re.fullmatch(r"(.+) resolves", text):
                if any(k["name"] == m[1] and k["spell"] and not k["targets"] and k["id"] in aimed for k in left):
                    say(d, "no target left", f"{m[1]} has no target left and does nothing")
            elif m := re.fullmatch(
                r"takes (.+)", text
            ):  # an imprint on Chrome Mox, or a card taken out of the other hand
                gone = re.compile(re.escape(m[1]) + " from the hand (is|are) exiled")
                if out := next((e for e in did if gone.fullmatch(e["text"])), None):
                    whose = "its" if out["side"] == side else f"{names[out['side']]}'s"
                    say(d, "exiled, not taken", f"exiles {m[1]} from {whose} hand")
                    did.remove(out)
            elif m := re.match(r"uses (.+?)(?=, aimed|$)", text):
                if out := next((e for e in did if e["side"] == side and e["text"] == f"discards {m[1]}"), None):
                    say(
                        d,
                        "cycled or channelled",
                        ("channels" if m[1] in CHANNELS else "cycles") + text.removeprefix("uses"),
                    )
                    did.remove(out)
            elif (m := re.fullmatch(r"draws (.+)", text)) and m[1] in cards and "Dark Confidant" in abilities:
                say(d, "revealed, not drawn", f"reveals {m[1]} with Dark Confidant")
                did.remove(d)  # what it costs comes after it
                did.insert(
                    next((k for k, e in enumerate(did) if e["side"] == side and e["what"] == "life"), len(did)), d
                )
            elif m := re.fullmatch(r"casts Lose Focus with X = (\d+)(.*)", text):
                times = {0: "", 1: ", replicated once"}.get(int(m[1]), f", replicated {m[1]} times")
                say(d, "replicated", f"casts Lose Focus{times}{m[2]}")
            elif (m := re.fullmatch(r"(.+) goes from the library to the graveyard", text)) and m[1] in cards:
                if any(e["text"].startswith("casts Wheel of Fortune") for e in did):
                    say(d, "drawn, not milled", f"discards {m[1]} and draws another")
                elif busy & LOOTS and not busy & {"Icetill Explorer", "Icetill Explorer triggers"}:
                    say(d, "drawn, not milled", f"draws {m[1]} and discards it")
            elif m := re.fullmatch(r"(?:(\d+) × )?(.+) comes? into play", text):
                copy = m[2] in cards and m[2] != "Boo" and not m[2].endswith(" Token")
                if copy and any(q["name"] == m[2] and q.get("token") and q["id"] not in had for q in f["board"][side]):
                    say(
                        d,
                        "a copy",
                        f"{m[1]} copies of {m[2]} come into play" if m[1] else f"a copy of {m[2]} comes into play",
                    )
            elif m := re.fullmatch(r"untaps (.+)", text):
                mine, theirs = ({q["name"] for q in p["board"][k]} for k in (side, 1 - side))
                if m[1] in theirs - mine:
                    say(d, "the other's land", f"untaps {names[1 - side]}'s {m[1]}")
            elif m := re.fullmatch(r"casts Flashback, aimed at (.+)", text):
                say(
                    d,
                    "a card in the graveyard",
                    f"casts Flashback, aimed at {'the card ' if m[1] in names else ''}{m[1]} in its graveyard",
                )
            elif text == "casts Overlord of the Balemurk":
                first = next(
                    (
                        q
                        for x in frames[i : i + 12]
                        for q in x["board"][side]
                        if q["name"] == d["card"] and q["id"] not in had
                    ),
                    {},
                )
                if (first.get("counters") or {}).get("time") and not first.get("creature"):
                    say(d, "impending", f"{text} for its impending cost")
            elif text == "Quantum Riddler is exiled" and "Quantum Riddler" in abilities:
                say(d, "warp", f"{text} (warp)")
        # A spell resolves before what is found, taken or put away by it.
        for d in [d for d in did if d["what"] == "resolves"]:
            k = at = next(n for n, e in enumerate(did) if e is d)
            while k and CHOSEN.match(did[k - 1]["text"]) and did[k - 1]["turn"] == d["turn"]:
                k -= 1
            if k < at:
                did.insert(k, did.pop(at))
                fixes["resolves first"] += 1
        aimed = {k["id"] for k in f["stack"] if k["targets"] or k["id"] in aimed}
    last, won = frames[-1], game["won"]
    if last["did"][-1]["text"] == "wins the game" and not last.get("final"):  # else the last board says how it ended
        attackers = [q for q in last["board"][won] if q.get("attacking")]
        blocked = {q.get("blocking") for q in last["board"][1 - won]}
        free = sum(int(q["body"].split("/")[0]) for q in attackers if q["id"] not in blocked)
        declared = any(d["side"] == won and d["text"].startswith("attacks") for d in last["did"])
        if declared or attackers and free >= last["life"][1 - won]:
            say(last["did"][-1], "a lethal attack", "wins the game: the attack is lethal")


# ---- Art ------------------------------------------------------------------------------------------------------------
def ask(url, body=None):
    """One question to Scryfall, politely spaced."""
    time.sleep(0.12)
    headers = {
        "User-Agent": "mtgkubbur.is export/1.0",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    q = urllib.request.Request(url, data=body and json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(q, timeout=30) as r:
        return json.load(r)


def collection(ids):
    """The cards that Scryfall has under these names or numbers."""
    found = []
    for i in range(0, len(ids), 75):
        found += ask(f"{API}/collection", {"identifiers": ids[i : i + 75]})["data"]
    return found


def faces(card):
    """{name of a side: address of its picture}."""
    parts = [f for f in card.get("card_faces") or [] if f.get("image_uris")]
    return (
        {f["name"]: f["image_uris"]["normal"] for f in parts} if parts else {card["name"]: card["image_uris"]["normal"]}
    )


def art(matches):
    """What Scryfall can't show by a name alone. -> (own cards and backs: {name: address}, tokens: {name: {the card that makes it: address}})"""
    draft = json.loads(CARDS.read_text(encoding="utf8"))
    own = {n: c["img_normal"] for n, c in draft.items() if "mtg.design" in c.get("img_normal", "")}
    names = {n for m in matches for n in m["pictures"]}
    real = sorted(n for n in names if n not in own and not n.endswith(" Token") and n != "an emblem")
    known, makers = {}, collections.defaultdict(dict)
    for c in collection([{"name": n} for n in real]):
        known |= faces(c)
        for p in c.get("all_parts") or []:
            if p["component"] == "token" and not p["type_line"].startswith("Emblem"):
                for side in p["name"].split(" // "):
                    makers[side][p["id"]] = [*makers[side].get(p["id"], []), *c["name"].split(" // ")]
    ids = sorted({i for t in makers.values() for i in t})
    pictures = {c["id"]: faces(c) for c in collection([{"id": i} for i in ids])}
    tokens = {
        side: {
            m: pictures[i].get(side) or next(iter(pictures[i].values()))
            for i, who in t.items()
            if i in pictures
            for m in who
        }
        for side, t in makers.items()
    }
    return own | {n: u for n, u in known.items() if n in names}, tokens


def painted(m, known, tokens):
    """The match's own list of pictures: a token looks as the card of this match that makes it says."""
    here, out = set(m["pictures"]), {}
    for n, was in m["pictures"].items():
        t = tokens.get(n.removesuffix(" Token"), {}) if n not in known or n.endswith(" Token") else {}
        out[n] = known.get(n) or next((t[k] for k in sorted(t) if k in here), next(iter(t.values()), ""))
        out[n] = out[n] or (was if "cards.scryfall.io" in was else "")
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("folders", nargs="+", type=pathlib.Path)
    p.add_argument("--first", type=int, default=1, help="the number of the first of these nights")
    a = p.parse_args()
    nights = []
    for n, folder in enumerate(a.folders, a.first):
        night = json.loads((folder / "night.json").read_text(encoding="utf8"))
        shown = {
            f.name[:3]: json.loads(gzip.decompress(f.read_bytes())) for f in sorted(folder.glob("?-?.show.json.gz"))
        }
        nights.append((n, night, shown))
    known, tokens = art([m for _, _, shown in nights for m in shown.values()])
    index, bare, odd = {}, collections.Counter(), collections.Counter()
    for n, night, shown in nights:
        assert set(shown) == set(night["results"]) and len(shown) == 28, f"night {n}: a match is missing"
        (OUT / str(n)).mkdir(parents=True, exist_ok=True)
        for pair, m in shown.items():
            assert m["score"] == night["results"][pair] and "-".join(map(str, m["seats"])) == pair, (
                f"night {n}, {pair}: another result"
            )
            m["pictures"] = painted(m, known, tokens)
            bare.update(k for k, u in m["pictures"].items() if not u)
            for g in m["games"]:
                mended(g, [SHORT[s] for s in m["seats"]], m["pictures"])
                g["frames"] = [{k: v for k, v in f.items() if k != "at"} for f in g["frames"]]
                for d in [d for f in g["frames"] for d in f["did"]]:
                    was, d["text"] = d["text"], said(d["text"])
                    if ": " in was and was.split(": ")[0] != d["text"].split(": ")[0]:
                        d["card"] = ""  # the card that the engine named isn't the one that asked
                for k in [k for f in g["frames"] for k in f["stack"] if k["words"]] + g["swings"]:
                    k["words"] = said(k["words"])
                for x in [d["text"] for f in g["frames"] for d in f["did"]] + [
                    k["words"] or "" for f in g["frames"] for k in f["stack"]
                ]:
                    odd.update(WRONG.findall(x))
            told = json.dumps(m, ensure_ascii=False, separators=(",", ":")).encode()
            (OUT / str(n) / f"{pair}.json.gz").write_bytes(gzip.compress(told, 9, mtime=0))
        seat = lambda d: int(d.rsplit("_s", 1)[1])  # noqa: E731
        index[n] = {
            "night": n,
            "decks": {str(seat(d)): name for d, name in night["decks"].items()},
            "results": night["results"],
            "places": [
                {"deck": seat(x["id"]), **{k: x[k] for k in ("place", "won", "lost", "games")}} for x in night["places"]
            ],
        }
    file = OUT / "nights.json"  # nights that are online already stay in the index
    kept = {x["night"]: x for x in (json.loads(file.read_text(encoding="utf8")) if file.exists() else [])} | index
    file.write_text(json.dumps([kept[n] for n in sorted(kept)], ensure_ascii=False, indent=1) + "\n", encoding="utf8")
    print(f"{len(index)} nights, {28 * len(index)} matches; in the index: {sorted(kept)}")
    print("without art:", dict(bare) or "nothing", "| words that still sound wrong:", dict(odd) or "none")
    print("put right by the tables:", dict(fixes))


if __name__ == "__main__":
    main()
