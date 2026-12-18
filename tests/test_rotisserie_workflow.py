"""Structural guards on the rotisserie workflow.

These encode two silent failure modes: a gate that never gates, and a push that
never deploys because GITHUB_TOKEN cannot trigger deploy.yml.
"""

from pathlib import Path

WF = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "rotisserie.yml"


def test_workflow_exists():
    assert WF.exists()


def test_polls_while_a_draft_is_live():
    """Polling restored 2026-12-15 for the Christmas draft (off 2026-08-10 →
    2026-12-15). When the last draft ends, flip this back to asserting no
    active cron line, so retiring it again is a deliberate edit here."""
    text = WF.read_text(encoding="utf-8")
    assert "workflow_dispatch" in text
    active_lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    assert any("cron:" in ln for ln in active_lines)


def test_sync_rebuilds_only_the_drafts_the_gate_flagged():
    text = WF.read_text(encoding="utf-8")
    assert "drafts: ${{ steps.gate.outputs.drafts }}" in text
    assert "needs.check.outputs.drafts" in text
    assert '--draft "$d"' in text


def test_push_rebases_onto_concurrent_publishes():
    """The nightly cube_rankings publish pushes to the same branch."""
    text = WF.read_text(encoding="utf-8")
    assert text.index("git pull --rebase") < text.index("git push")


def test_push_puts_the_tree_back_before_rebasing():
    """A tracked file the run modified (uv.lock, rewritten by the job's uv) makes
    `git pull --rebase` refuse: the first picks of the Christmas draft failed on it."""
    text = WF.read_text(encoding="utf-8")
    commit = text.index('git commit -m "data: sync rotisserie draft state"')
    clean = text.index("git checkout -- .")
    assert commit < clean < text.index("git pull --rebase")


def test_sync_job_is_gated_on_the_check_output():
    text = WF.read_text(encoding="utf-8")
    assert "needs: check" in text
    assert "needs.check.outputs.changed == 'true'" in text


def test_gate_job_installs_no_dependencies():
    """The gate's whole point is being cheap; setup-uv would defeat it."""
    text = WF.read_text(encoding="utf-8")
    gate = text.split("check:", 1)[1].split("sync:", 1)[0]
    assert "setup-uv" not in gate
    assert "uv sync" not in gate
    assert "python3 scripts/rotisserie_changed.py" in gate


def test_sync_job_deploys_itself():
    """A GITHUB_TOKEN push cannot trigger deploy.yml, so this job must deploy."""
    text = WF.read_text(encoding="utf-8")
    assert "flyctl deploy" in text
    assert "FLY_API_TOKEN" in text


def test_validation_precedes_the_commit():
    text = WF.read_text(encoding="utf-8")
    assert text.index("validate_publish.py") < text.index("git commit")


def test_one_drafts_failure_does_not_block_the_others():
    """Each draft builds on its own; failures turn the run red afterwards."""
    text = WF.read_text(encoding="utf-8")
    rebuild = text.split("Rebuild the published JSON", 1)[1].split("validate_publish", 1)[0]
    assert "set -euo" not in rebuild  # -e would stop the loop at the first failure
    assert "build_failed=" in rebuild
    report = text.split("report:", 1)[1]
    assert "always()" in report
    assert "needs.check.outputs.failed" in report and "needs.sync.outputs.build_failed" in report
    assert "exit 1" in report


def test_the_workflow_runs_itself_again_while_a_draft_is_live():
    """GitHub fired the half-hourly schedule every four to seven hours in December
    2026, so the workflow chains itself. Parsed, not grepped: a comment must not pass."""
    import yaml

    wf = yaml.safe_load(WF.read_text(encoding="utf-8"))
    on = wf[True] if True in wf else wf["on"]  # YAML reads a bare `on` as true
    assert on["workflow_dispatch"]["inputs"]["chain"]["default"] is False
    jobs = wf["jobs"]
    assert jobs["check"]["outputs"]["live"] == "${{ steps.gate.outputs.live }}"
    gate_step = next(s for s in jobs["check"]["steps"] if s.get("id") == "gate")
    assert gate_step["env"]["ROTISSERIE_CHAIN"] == "${{ inputs.chain }}"
    again = jobs["again"]
    assert again["needs"] == ["check", "sync"]
    cond = again["if"]
    assert cond.startswith("always()") and "needs.check.outputs.live == 'true'" in cond
    assert again["permissions"] == {"actions": "write"}
    runs = [s["run"] for s in again["steps"]]
    assert runs[0] == "sleep 540" and again["timeout-minutes"] * 60 > 540
    assert runs[-1] == 'gh workflow run rotisserie.yml --ref "$GITHUB_REF_NAME" -f chain=true'
    assert again["steps"][-1]["env"]["GH_TOKEN"] == "${{ github.token }}"
    # one chain at a time
    assert wf["concurrency"] == {"group": "rotisserie-sync", "cancel-in-progress": False}
