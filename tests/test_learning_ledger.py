"""Exercise local run accounting with synthetic facts and no provider execution."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json

import pytest

from kerf import cli, learning_ledger as ledger, learning_runtime as runtime


NOW = datetime(2026, 12, 11, 7, tzinfo=timezone.utc)
WEEK = "2026-12-07"
NEXT_WEEK = datetime(2026, 12, 14, 7, tzinfo=timezone.utc)
SETTINGS = {"enabled": True, "weekly_run_limit": 4, "weekly_token_limit": 200}


def _legacy(repo, runs, tokens):
    path = repo / "practice" / runtime.METERING
    path.write_text(json.dumps({"week_start": WEEK, "runs_started": runs, "tokens": tokens}))
    return path


def _reserve(repo, identifier, max_tokens, now=NOW):
    return ledger.reserve(repo, identifier, max_tokens, user_job_active=False, now=now)


def _status(repo, now=NOW):
    return runtime.status(repo, now=now, user_job_active=False)


def test_opening_meter_without_usage_is_partial_until_the_next_week(tmp_path):
    runtime.save(tmp_path, SETTINGS)
    ledger.initialize(tmp_path, now=NOW)
    status = _status(tmp_path)
    assert not status["eligible"] and status["metering"]["partial_week"]
    assert status["metering"]["tracking_started_at"] == NOW.isoformat()
    assert status["usage"] == {"runs_started": None, "tokens": None}
    with pytest.raises(ValueError, match="usage is incomplete"):
        _reserve(tmp_path, "current-week", 20)
    ledger.initialize(tmp_path, now=NOW + timedelta(days=1))
    assert _status(tmp_path)["metering"]["tracking_started_at"] == NOW.isoformat()
    assert _status(tmp_path, NEXT_WEEK)["usage"] == {"runs_started": 0, "tokens": 0}
    assert _reserve(tmp_path, "full-week", 20, now=NEXT_WEEK)["created"]


def test_reported_opening_measurement_establishes_current_week_without_reset(tmp_path):
    runtime.save(tmp_path, SETTINGS)
    ledger.initialize(tmp_path, {"runs_started": 0, "tokens": 0}, now=NOW)
    report = _status(tmp_path)
    assert report["eligible"]
    assert report["metering"]["opening_basis"] == {
        "runs_started": "reported_measurement", "tokens": "reported_measurement"
    }
    assert _reserve(tmp_path, "first", 5)["created"]
    with pytest.raises(ValueError, match="already has an opening"):
        ledger.initialize(tmp_path, {"runs_started": 0, "tokens": 0}, now=NOW)
    assert _status(tmp_path)["metering"]["active"]["id"] == "first"


def test_legacy_opening_counts_are_preserved_and_reserved_atomically(tmp_path):
    runtime.save(tmp_path, SETTINGS)
    previous = _legacy(tmp_path, 1, 100)
    assert _status(tmp_path)["metering"]["outcomes"] is None
    with pytest.raises(ValueError, match="worst-case"):
        _reserve(tmp_path, "too-big", 101)
    assert not (tmp_path / "practice" / ledger.FILE).exists()

    def reservation(number):
        try:
            return _reserve(tmp_path, f"run-{number}", 100)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [item for item in pool.map(reservation, [1, 2]) if item]
    assert len(attempts) == 1
    scheduled = attempts[0]["run"]
    assert _reserve(tmp_path, scheduled["id"], 100)["created"] is False
    status = _status(tmp_path)
    assert status["usage"] == {"runs_started": 2, "tokens": 100}
    assert status["metering"]["active"]["max_tokens"] == 100
    assert status["metering"]["opening_basis"]["tokens"] == "legacy_receipt"
    assert json.loads(previous.read_text())["tokens"] == 100

    receipt = ledger.reconcile(tmp_path, scheduled["id"], "completed", 70, now=NOW)
    assert ledger.reconcile(tmp_path, scheduled["id"], "completed", 70, now=NOW) == receipt
    status = _status(tmp_path)
    assert status["usage"] == {"runs_started": 2, "tokens": 170}
    assert status["metering"]["outcomes"] == {"reserved": 0, "completed": 1, "failed": 0, "interrupted": 0}
    assert status["metering"]["active"] is None


def test_failure_and_interruption_hold_or_release_based_on_measured_tokens(tmp_path):
    runtime.save(tmp_path, SETTINGS)
    ledger.initialize(tmp_path, {"runs_started": 0, "tokens": 0}, now=NOW)
    _reserve(tmp_path, "interrupted", 100)
    ledger.reconcile(tmp_path, "interrupted", "interrupted", None, now=NOW)
    assert _status(tmp_path)["usage"] == {"runs_started": 1, "tokens": None}
    with pytest.raises(ValueError, match="usage is incomplete"):
        _reserve(tmp_path, "failed", 20)
    ledger.reconcile(tmp_path, "interrupted", "interrupted", 10, now=NOW)
    _reserve(tmp_path, "failed", 20)
    ledger.reconcile(tmp_path, "failed", "failed", 35, now=NOW)
    status = _status(tmp_path)
    assert status["usage"] == {"runs_started": 2, "tokens": 45}
    assert status["metering"]["outcomes"] == {"reserved": 0, "completed": 0, "failed": 1, "interrupted": 1}
    assert status["metering"]["overrun_count"] == 1
    assert not status["eligible"]
    with pytest.raises(ValueError, match="reserved token ceiling"):
        _reserve(tmp_path, "blocked", 20)
    with pytest.raises(ValueError, match="different finalized facts"):
        ledger.reconcile(tmp_path, "failed", "failed", 10, now=NOW)


def test_enrollment_preserves_and_rejects_invalid_legacy_accounting(tmp_path):
    runtime.save(tmp_path, SETTINGS)
    path = _legacy(tmp_path, 1, -10)
    with pytest.raises(ValueError, match="Existing measured usage is invalid"):
        ledger.initialize(tmp_path, {"runs_started": 0, "tokens": 0}, now=NOW)
    assert not (tmp_path / "practice" / ledger.FILE).exists()
    assert json.loads(path.read_text())["tokens"] == -10
    _legacy(tmp_path, 1, 10)
    with pytest.raises(ValueError, match="conflict"):
        ledger.initialize(tmp_path, {"runs_started": 0, "tokens": 0}, now=NOW)
    assert json.loads(path.read_text())["runs_started"] == 1


def test_foreground_job_and_run_limit_block_reserving_even_with_token_room(tmp_path):
    runtime.save(tmp_path, {**SETTINGS, "weekly_run_limit": 1})
    ledger.initialize(tmp_path, {"runs_started": 0, "tokens": 0}, now=NOW)
    with pytest.raises(ValueError, match="Studio job has priority"):
        ledger.reserve(tmp_path, "busy", 10, user_job_active=True, now=NOW)
    _reserve(tmp_path, "one", 10)
    ledger.reconcile(tmp_path, "one", "failed", 0, now=NOW)
    with pytest.raises(ValueError, match="weekly run limit"):
        _reserve(tmp_path, "two", 10)


def test_cli_can_enroll_meter_but_fenced_execution_remains_unavailable(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    assert cli.main(["learn", "run"]) == 1
    assert "provider adapter" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []
    assert cli.main(["learn", "runtime", "--initialize-meter", "--opening-runs", "0", "--opening-tokens", "0"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["metering"]["opening_usage"] == {"runs_started": 0, "tokens": 0}
    assert not result["runner_ready"] and not result["settings"]["enabled"]


def test_first_reservation_rechecks_the_opening_meter_snapshot(tmp_path, monkeypatch):
    runtime.save(tmp_path, SETTINGS)
    monkeypatch.setattr(runtime, "legacy_usage", lambda repo, week, *, strict=False: {
        "runs_started": 0, "tokens": 190 if strict else 0
    })
    with pytest.raises(ValueError, match="opening measured usage changed"):
        _reserve(tmp_path, "stale-meter", 100)
    assert not (tmp_path / "practice" / ledger.FILE).exists()


def test_meter_initialization_never_replaces_unreadable_ledger(tmp_path):
    runtime.save(tmp_path, SETTINGS)
    path = tmp_path / "practice" / ledger.FILE
    path.write_text("{broken")
    with pytest.raises(ValueError, match="accounting is invalid"):
        ledger.initialize(tmp_path, {"runs_started": 0, "tokens": 0}, now=NOW)
    assert path.read_text() == "{broken"
