"""Gate job: compares the live digest against the committed one."""

import json
from pathlib import Path

from scripts import rotisserie_changed as gate


def test_committed_digest_reads_source_digest(tmp_path: Path):
    p = tmp_path / "rotisserie.json"
    p.write_text(json.dumps({"source_digest": "sha256:abc"}), encoding="utf-8")
    assert gate.committed_digest(p) == "sha256:abc"


def test_committed_digest_missing_file_is_none(tmp_path: Path):
    assert gate.committed_digest(tmp_path / "nope.json") is None


def test_committed_digest_malformed_file_is_none(tmp_path: Path):
    p = tmp_path / "rotisserie.json"
    p.write_text("{not json", encoding="utf-8")
    assert gate.committed_digest(p) is None


def test_committed_digest_invalid_utf8_is_none(tmp_path: Path):
    p = tmp_path / "rotisserie.json"
    p.write_bytes(b"\xff\xfe{")
    assert gate.committed_digest(p) is None


def test_decide():
    assert gate.decide("sha256:a", "sha256:b") is True
    assert gate.decide("sha256:a", None) is True  # first ever run must publish
    assert gate.decide("sha256:a", "sha256:a") is False


def test_emit_appends_github_output(tmp_path: Path):
    out = tmp_path / "gh_output"
    gate.emit(True, str(out))
    gate.emit(False, str(out))
    assert out.read_text(encoding="utf-8").splitlines() == ["changed=true", "changed=false"]


def test_emit_lists_the_changed_drafts(tmp_path: Path):
    out = tmp_path / "gh_output"
    gate.emit(True, str(out), ["jol"])
    gate.emit(False, str(out), [])
    assert out.read_text(encoding="utf-8").splitlines() == ["changed=true", "drafts=jol", "changed=false", "drafts="]


def test_emit_without_github_output_does_not_raise():
    gate.emit(True, None)


def test_emit_says_whether_a_draft_is_live(tmp_path: Path):
    out = tmp_path / "out"
    gate.emit(False, str(out), [], [], live=True)
    assert "live=true" in out.read_text(encoding="utf-8").splitlines()
    gate.emit(False, str(out), [], [], live=False)
    assert out.read_text(encoding="utf-8").splitlines()[-1] == "live=false"


def test_a_chained_run_is_a_poll_not_a_request_for_every_draft():
    polled = [d.slug for d in gate.drafts.DRAFTS.values() if d.poll]
    every = [d.slug for d in gate.drafts.DRAFTS.values()]
    assert polled != every, "the test needs a draft that is not polled"
    assert [d.slug for d in gate.drafts_to_check("workflow_dispatch")] == every
    assert [d.slug for d in gate.drafts_to_check("workflow_dispatch", chained=True)] == polled
    assert [d.slug for d in gate.drafts_to_check("schedule")] == polled


def test_finished_only_when_every_pick_is_made(tmp_path: Path):
    p = tmp_path / "state.json"
    assert gate.finished(p) is False  # not published yet
    p.write_text('{"picks_made": 359, "picks_total": 360}', encoding="utf-8")
    assert gate.finished(p) is False
    p.write_text('{"picks_made": 360, "picks_total": 360}', encoding="utf-8")
    assert gate.finished(p) is True
    p.write_text('{"picks_made": 0, "picks_total": 0}', encoding="utf-8")
    assert gate.finished(p) is False
    p.write_text("not json", encoding="utf-8")
    assert gate.finished(p) is False


def test_live_follows_the_polled_drafts_and_their_state(tmp_path: Path):
    every = list(gate.drafts.DRAFTS.values())
    polled = [d for d in every if d.poll]
    assert polled, "no polled draft: retire the chain's tests with the schedule"
    assert gate.any_live(every, tmp_path) is True  # nothing published
    for d in every:
        (tmp_path / d.state_file).write_text('{"picks_made": 5, "picks_total": 5}', encoding="utf-8")
    assert gate.any_live(every, tmp_path) is False  # all finished
    (tmp_path / polled[0].state_file).write_text('{"picks_made": 4, "picks_total": 5}', encoding="utf-8")
    assert gate.any_live(every, tmp_path) is True
    # a finished draft that is not polled never keeps the chain going
    unpolled = [d for d in every if not d.poll]
    for d in polled:
        (tmp_path / d.state_file).write_text('{"picks_made": 5, "picks_total": 5}', encoding="utf-8")
    for d in unpolled:
        (tmp_path / d.state_file).write_text('{"picks_made": 1, "picks_total": 5}', encoding="utf-8")
    assert gate.any_live(every, tmp_path) is False
