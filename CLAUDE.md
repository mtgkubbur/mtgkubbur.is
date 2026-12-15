# CLAUDE.md — mtgkubbur.is

FastAPI frontend for MtG Kubbur, replacing the Quarto site. Reads JSON published by
`cube_rankings` (committed under `data/kubbur/`).

**Data-directory ownership:** `cube_rankings` mirror-syncs `data/kubbur/` and
`data/kubbur-schemas/` with `rsync --delete` (its `fit.yml` and `republish.yml`).
Any file this repo commits into those directories (currently `rotisserie*`) must be
in the exclude list of both cube_rankings workflows, or the next nightly sync
deletes it (happened 2026-08-02; fixed in cube_rankings `b1f4293`).

## Commands

```bash
uv sync --extra dev
uv run uvicorn app.main:app --reload          # dev server :8000 (by hand)
# Via the browser pane: preview_start {name: "mtgkubbur-is"} → :8011. The name is
# hyphenated and lives in ../.claude/launch.json; "mtgkubbur.is" is NOT a server name,
# and plain "mtgkubbur" is the retired Quarto site.
uv run --extra dev --extra data pytest tests/ # tests
uv run --extra dev ruff check .               # lint
./scripts/build-css.sh                        # rebuild tailwind.css
uv run --extra data python scripts/validate_publish.py
```

## Architecture

- `app/main.py` — app, static mount, gzip, /healthz, 404, lifespan prewarm.
- `app/data.py` — per-request JSON loaders + indexes + tier maps (fail-soft).
- `app/strings.py` — single source of Icelandic UI copy (Jinja `S`, JS `window.STR`).
- `app/routes/*` — one module per page + `data_api.py` (shared `/data/*` endpoints).
- `app/templates/*` — `base.html` + one template per page; `{% block %}`s only in base.
- `app/static/js/` — `theme.js` (token palette reader + shared Plot options `basePlot`/`baseGridStyle`), per-page loaders, `charts/*` (Observable Plot ESM); `vendor/` is committed (no CDN).
- `app/static/css/` — `input.css` (tokens + @tailwind) → `tailwind.css`; `mtg.css` (components/chrome, not Tailwind-processed). Spectral display serif (page `<h1>` + subtitles, `--font-display`) is vendored at `app/static/fonts/spectral/`. Bump the `?v=N` query on any versioned asset tag (the CSS `<link>`s in `base.html`, and `rotisserie.js` in `rotisserie.html`) when shipping a change to that asset so returning browsers refetch — this is a hand-maintained convention, not automatic, and a missed bump on `rotisserie.js` was the one production regression on the rotisserie branch (stale JS served after a code deploy).
- `/rotisserie` and `/rotisserie/jol` (unlisted, noindex) — live status pages for rotisserie drafts: Meta Memories (summer 2026, finished; keeps the bare URLs, `/data/rotisserie` and the un-namespaced deckbuilder storage) and the Christmas 2026 draft on Nerva's Cube (`jol`). **Drafts are registered in `scripts/rotisserie/drafts.py`** (sheet id/gids, endpoint, header row, `double_after`, custom cards, Scryfall-id pins) and mirrored in `app/data.py` `ROTISSERIE_FILES` + `app/routes/rotisserie.py` `DRAFT_PAGES` (a test pins the three together); add a draft in all three. `scripts/fetch_rotisserie.py --draft <slug>` builds `data/kubbur/<state_file>` + `<cards_file>` (names must start with `rotisserie` — the cube_rankings mirror sync's `--exclude='rotisserie*'` is what keeps them alive). Sheet shapes: Meta Memories is the old template via gviz; the Lucky Paper 2025 template (jol) is read via `/export?format=csv` (gviz returns its merged header as formula soup), header on row 3, double picks after pick 25 (`parse.pick_slots` pairs rows 26–27, 28–29, …; end seats take four in a row), and numbered duplicates in the cube list (`Steam Vents 2`, folded by `parse.canonical_cube_names`). Custom cards (CubeCobra stores them as a real base card with an mtg.design image; only the sheet has the custom name) are hand-entered `CustomCard`s, written over the cache and never sent to Scryfall; Through the Omenpaths printings are pinned by Scryfall id. An unknown name still fails the build. `.github/workflows/rotisserie.yml` polls half-hourly again since 2026-12-15 (off 2026-08-10 → 12-15); the schedule checks only drafts with `poll=True` (Meta Memories is `poll=False`; a manual dispatch checks all), the sync rebuilds only changed ones, each draft in isolation (an unreadable sheet or failed build is reported by the `report` job as a red run *after* the healthy drafts publish), then `git pull --rebase` before pushing (the old non-fast-forward fragility). Set `poll=False` on the Christmas draft and retire the cron when it ends. `app/static/js/rotisserie.js` renders player pools, the remaining-pool browser, and the pick log from one fetch of the template's `data-rot-data` endpoint. **Pick help (2026-12-15):** the state file carries `slots` (every `[row, player index]` in draft order, from `parse.pick_slots`), and the page shows a remembered seat with "cards until my next turn", the upcoming-turn queue, and a "picks missing from the page" box whose entries live in localStorage (`rot-local:<ns>`) and are laid over the published state until the sheet sync catches up. `app/static/js/rotisserie-logic.js` (order + local picks) and `rotisserie-bots.js` (model) are DOM-free and tested through node in `tests/test_rotisserie_pick_help.py`; `rotisserie.js` imports them with their own `?v=N`, which needs bumping like the tag's. **Draft bots (opt-in, off by default):** Cube Cobra's draft-bot model cut to the cube's cards, `app/static/data/rotisserie_<slug>_bots.bin` (1.8 MB, half floats; built by `scripts/rotisserie/build_bot_model.py` from an `.npz` kept in `../rotisserie-tool`, and it must be rebuilt if the cube list changes: a test pins its card names to the state file). A draft without that file gets no bot panel. The same script writes `rotisserie_<slug>_elo.json` (Cube Cobra Elo per card), which adds an Elo sort to the remaining-card list; with the panel on, a "Bottar: <player>" sort orders the list by the bots' preference for that pool. The model is booster-trained, so the panel shows ranks and simulation counts with a caveat, never bare probabilities, and no per-player predicted picks. **Role tags and combos (2026-12-15):** two more optional per-draft files, curated by hand and committed as they are (no build script; the drafts came from `../rotisserie-tool/tools/build_role_dossier.py` and `build_public_combos.py`, then a rules-text check): `rotisserie_<slug>_roles.json` (`roles` = menu order and labels, `cards` = name → role keys) adds a role filter with a "N with you · N available" line to the remaining-card list, and `rotisserie_<slug>_combos.json` (each combo a list of pieces, one card needed from each piece's `any` list) adds a collapsed Combos section whose state per combo (`comboStatus` in `rotisserie-logic.js`: open / partial / complete / closed) comes from the picks. Both hold public card facts only: no ratings, no ordering within a role, and nothing about which player should take what. Tests pin both files' card names to the state file, so a cube change that removes a card fails the build until the files are edited.
- `/rotisserie/deck` (unlisted, noindex) — deckbuilder on the same `/data/rotisserie` payload: mana-value columns with creature/non-creature piles (manual MV filing via drag or popover picker — `cmc_overrides`), sideboard, basic-land steppers + typed counts, speculative picks from the remaining pool, hover card preview, undo (Ctrl/Cmd+Z), sample-hand dealer, 40-card/land-count target hints, and read-only share links (`#share=` URL fragment, zero backend). All user state in localStorage (`rot-deck:<ns><player>`; `ns` is `""` for Meta Memories, `jol:` for Christmas, from the template's `data-rot-ns`); the deck is derived (live pool + speculative − sideboard), so new picks appear on reload. `app/static/js/rotisserie-deck.js` (versioned `?v=N` in `rotisserie_deck.html`, same bump convention as above); unlisted policy: public pages link to neither rotisserie page, the pair may interlink. Specs: `docs/superpowers/specs/2026-08-04-rotisserie-deckbuilder-design.md`, `2026-08-05-mana-odds-karsten-redesign.md` (Karsten-2022 conditional castability, cache v4 `fetch_basics_only`), `2026-08-05-deckbuilder-qol-batch.md` (QoL batch + joint multicolour castability via Hall's-condition hypergeometric, oracle-verified).

## Conventions

- Two-tier serving: server shell + dropdowns, client fetches `/data/*` per entity.
- Dark mode = `[data-theme]` + CSS variables (NOT Tailwind `dark:`). Charts re-read tokens via `theme.js` on a MutationObserver.
- Icelandic-only v1; all copy in `app/strings.py` keyed by lang for a later `/en`.
- Privacy: render-only — the JSON is already opt-in filtered upstream. `calendar.host` is public.
- Vendored Plot 0.6.17 + Alpine 3.14.8 + Inter + mana-font; no npm runtime deps.
- Visual design (warm-parchment palette, Spectral display serif, rank medallions, legible win-rate bars, cleaner charts that keep their credible-interval bands): see `docs/superpowers/plans/2026-06-02-visual-refresh.md`.
