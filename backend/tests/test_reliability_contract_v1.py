"""Static contracts for Issue #7 (execution mode) and Issue #17 (startup)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_startup_script_bootstraps_and_fails_loudly() -> None:
    script = (ROOT / "start.ps1").read_text(encoding="utf-8")

    assert "$ErrorActionPreference = 'Stop'" in script
    assert "$uvCmd.Source sync --extra dev" in script
    assert "$npmCmd.Source --prefix $FRONTEND_DIR ci" in script
    assert "$npmCmd.Source --prefix $FRONTEND_DIR install" in script
    assert "$Process.HasExited" in script
    assert "http://127.0.0.1:8000/health" in script
    assert "exit 1" in script


def test_docs_match_the_real_job_contract() -> None:
    api_spec = (ROOT / "docs" / "03_API_ADT_SPEC.md").read_text(encoding="utf-8")
    sad = (ROOT / "docs" / "02_SAD.md").read_text(encoding="utf-8")

    assert "enqueue an ARQ job" in api_spec
    assert "No ARQ worker is deployed in this build" in api_spec
    assert "There is no ARQ worker in this build" in sad
