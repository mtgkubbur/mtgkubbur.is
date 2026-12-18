#!/usr/bin/env python3
"""Gate job: publish only when a draft's state actually changed.

Runs on the Actions runner's bare python3 — no uv, no dependency install. Keep
this and scripts/rotisserie/{parse,drafts}.py free of third-party imports.

Checks the drafts with poll=True (every draft on a manual dispatch) and emits
`changed` (any draft changed), `drafts` (space-separated slugs to rebuild),
`failed` (slugs whose sheet could not be read or parsed) and `live` (a polled
draft still has picks to come, so the workflow should run itself again soon:
GitHub fires the half-hourly schedule only every few hours). One draft's
failure never stops the others: it is reported, and the workflow's report job
turns the run red after the healthy drafts have synced.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.rotisserie import drafts, parse  # noqa: E402

KUBBUR = ROOT / "data" / "kubbur"
STATE_PATH = KUBBUR / drafts.META.state_file


def committed_digest(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None
    digest = payload.get("source_digest") if isinstance(payload, dict) else None
    return digest if isinstance(digest, str) else None


def decide(current: str, previous: str | None) -> bool:
    """Publish on first run (no previous digest) or on any difference."""
    return previous is None or current != previous


def current_digest(draft: drafts.Draft) -> str:
    grid = parse.parse_grid(
        parse.fetch_csv(draft.grid_url), header_row=draft.header_row, double_after=draft.double_after
    )
    cube = parse.parse_cube_list(parse.fetch_csv(draft.list_url))
    return parse.state_digest(grid, cube)


def emit(
    changed: bool,
    out_path: str | None,
    slugs: list[str] | None = None,
    failed: list[str] | None = None,
    live: bool | None = None,
) -> None:
    lines = [f"changed={'true' if changed else 'false'}"]
    if slugs is not None:
        lines.append(f"drafts={' '.join(slugs)}")
    if failed is not None:
        lines.append(f"failed={' '.join(failed)}")
    if live is not None:
        lines.append(f"live={'true' if live else 'false'}")
    for line in lines:
        print(line)
    if out_path:
        with open(out_path, "a", encoding="utf-8") as fh:
            fh.writelines(f"{line}\n" for line in lines)


def drafts_to_check(event: str | None, chained: bool = False) -> list[drafts.Draft]:
    """Every draft on a manual dispatch; only polled ones on the schedule and
    on a run the workflow dispatched itself (`chained`), which is a poll too."""
    every = list(drafts.DRAFTS.values())
    return every if event == "workflow_dispatch" and not chained else [d for d in every if d.poll]


def finished(path: Path) -> bool:
    """The committed state says every pick is made. A missing or unreadable
    state is not finished: the draft has yet to be published."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    made, total = payload.get("picks_made"), payload.get("picks_total")
    return isinstance(made, int) and isinstance(total, int) and total > 0 and made >= total


def any_live(every: list[drafts.Draft], kubbur: Path = KUBBUR) -> bool:
    """A polled draft still has picks to come."""
    return any(d.poll and not finished(kubbur / d.state_file) for d in every)


def main(argv: list[str] | None = None) -> int:
    del argv
    changed_slugs: list[str] = []
    failed: list[str] = []
    chained = os.environ.get("ROTISSERIE_CHAIN") == "true"
    for draft in drafts_to_check(os.environ.get("GITHUB_EVENT_NAME"), chained):
        try:
            current = current_digest(draft)
        except Exception as exc:  # noqa: BLE001 - isolate drafts from each other
            print(f"::error::[{draft.slug}] could not read the sheet: {type(exc).__name__}: {exc}")
            failed.append(draft.slug)
            continue
        previous = committed_digest(KUBBUR / draft.state_file)
        print(f"[{draft.slug}] current={current}\n[{draft.slug}] previous={previous}")
        if decide(current, previous):
            changed_slugs.append(draft.slug)
    live = any_live(list(drafts.DRAFTS.values()))
    emit(bool(changed_slugs), os.environ.get("GITHUB_OUTPUT"), changed_slugs, failed, live)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
