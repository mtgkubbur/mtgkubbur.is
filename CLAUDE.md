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
- `/rotisserie` (unlisted, noindex) — live status page for the Meta Memories rotisserie draft. `scripts/rotisserie/` (`parse.py`, `scryfall.py`) builds `data/kubbur/rotisserie.json` + `rotisserie_cards.json` from the draft-grid Google Sheet and the Scryfall card cache (which always includes the five basic lands for the deckbuilder); `.github/workflows/rotisserie.yml` rebuilds/republishes from the sheet, but is **dispatch-only since 2026-08-10** — the draft is over, so the half-hourly poll was retired (every run since 2026-08-05 skipped the sync). Run it manually if a sheet cell is corrected; the gate still no-ops when nothing changed. The `rotisserie*` excludes in the cube_rankings mirror sync remain **required** — with the poll off, deleted files would not be regenerated automatically. `app/static/js/rotisserie.js` renders player pools, the remaining-pool browser, and the pick log from one fetch of `/data/rotisserie`.
- `/rotisserie/deck` (unlisted, noindex) — deckbuilder on the same `/data/rotisserie` payload: mana-value columns with creature/non-creature piles (manual MV filing via drag or popover picker — `cmc_overrides`), sideboard, basic-land steppers + typed counts, speculative picks from the remaining pool, hover card preview, undo (Ctrl/Cmd+Z), sample-hand dealer, 40-card/land-count target hints, and read-only share links (`#share=` URL fragment, zero backend). All user state in localStorage (`rot-deck:<player>`); the deck is derived (live pool + speculative − sideboard), so new picks appear on reload. `app/static/js/rotisserie-deck.js` (versioned `?v=N` in `rotisserie_deck.html`, same bump convention as above); unlisted policy: public pages link to neither rotisserie page, the pair may interlink. Specs: `docs/superpowers/specs/2026-08-04-rotisserie-deckbuilder-design.md`, `2026-08-05-mana-odds-karsten-redesign.md` (Karsten-2022 conditional castability, cache v4 `fetch_basics_only`), `2026-08-05-deckbuilder-qol-batch.md` (QoL batch + joint multicolour castability via Hall's-condition hypergeometric, oracle-verified).

## Conventions

- Two-tier serving: server shell + dropdowns, client fetches `/data/*` per entity.
- Dark mode = `[data-theme]` + CSS variables (NOT Tailwind `dark:`). Charts re-read tokens via `theme.js` on a MutationObserver.
- Icelandic-only v1; all copy in `app/strings.py` keyed by lang for a later `/en`.
- Privacy: render-only — the JSON is already opt-in filtered upstream. `calendar.host` is public.
- Vendored Plot 0.6.17 + Alpine 3.14.8 + Inter + mana-font; no npm runtime deps.
- Visual design (warm-parchment palette, Spectral display serif, rank medallions, legible win-rate bars, cleaner charts that keep their credible-interval bands): see `docs/superpowers/plans/2026-06-02-visual-refresh.md`.
