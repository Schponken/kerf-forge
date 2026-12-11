"""Overnight Learning controls report eligibility without launching work."""
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
import json
import threading
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from kerf import cli, learning_runtime as runtime, studio


WEEK = "2026-12-07"
OVERNIGHT = datetime(2026, 12, 11, 7, tzinfo=timezone.utc)
SETTINGS = {"enabled": True, "weekly_run_limit": 4, "weekly_token_limit": 10000}


def _usage(repo, *, week=WEEK, runs=0, tokens=0):
    path = repo / "practice" / runtime.METERING
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"week_start": week, "runs_started": runs, "tokens": tokens}))


def test_runtime_is_off_by_default_and_status_does_not_create_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    assert cli.main(["learn", "runtime"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["settings"] == runtime.DEFAULT
    assert result["reasons"] == ["Overnight practice is off."]
    assert not result["eligible"] and not result["runner_ready"]
    assert result["usage"] == {"runs_started": None, "tokens": None}
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("date, inside", [
    ("2026-03-08T05:59:59Z", False),
    ("2026-03-08T06:00:00Z", True),
    ("2026-03-08T10:59:59Z", True),
    ("2026-03-08T11:00:00Z", False),
    ("2026-11-01T05:10:00Z", True),
    ("2026-11-01T06:10:00Z", True),
])
def test_window_respects_eastern_time_and_daylight_saving(tmp_path, date, inside):
    status = runtime.status(tmp_path, now=datetime.fromisoformat(date), user_job_active=False)
    assert status["inside_window"] is inside


def test_eligibility_requires_measured_usage_from_the_current_eastern_week(tmp_path):
    runtime.save(tmp_path, SETTINGS)
    _usage(tmp_path, week="2026-11-30")
    missing = runtime.status(tmp_path, now=OVERNIGHT, user_job_active=False)
    assert not missing["eligible"] and missing["week_start"] == WEEK
    assert missing["usage"] == {"runs_started": None, "tokens": None}
    _usage(tmp_path, runs=1, tokens=None)
    partial = runtime.status(tmp_path, now=OVERNIGHT, user_job_active=False)
    assert partial["usage"] == {"runs_started": 1, "tokens": None}
    assert not partial["eligible"]
    _usage(tmp_path)
    measured = runtime.status(tmp_path, now=OVERNIGHT, user_job_active=False)
    assert measured["eligible"] and not measured["runner_ready"]
    assert measured["usage"] == {"runs_started": 0, "tokens": 0}


def test_meter_rolls_over_at_eastern_monday_midnight(tmp_path):
    runtime.save(tmp_path, SETTINGS)
    _usage(tmp_path, week="2026-11-30", runs=2, tokens=150)
    sunday = runtime.status(tmp_path, now=datetime.fromisoformat("2026-12-07T04:59:59Z"), user_job_active=False)
    monday = runtime.status(tmp_path, now=datetime.fromisoformat("2026-12-07T05:00:00Z"), user_job_active=False)
    assert sunday["week_start"] == "2026-11-30"
    assert sunday["usage"] == {"runs_started": 2, "tokens": 150}
    assert monday["week_start"] == WEEK
    assert monday["usage"] == {"runs_started": None, "tokens": None}


def test_limits_and_user_jobs_block_an_otherwise_eligible_night(tmp_path):
    runtime.save(tmp_path, SETTINGS)
    _usage(tmp_path, runs=4, tokens=10000)
    exhausted = runtime.status(tmp_path, now=OVERNIGHT, user_job_active=False)
    assert exhausted["reasons"] == ["The weekly run limit has been reached.", "The weekly token limit has been reached."]
    _usage(tmp_path)
    busy = runtime.status(tmp_path, now=OVERNIGHT, user_job_active=True)
    assert busy["reasons"] == ["A Studio job has priority."]
    unknown = runtime.status(tmp_path, now=OVERNIGHT)
    assert unknown["reasons"] == ["Studio job activity is unknown here."]
    assert not exhausted["eligible"] and not busy["eligible"] and not unknown["eligible"]


@pytest.mark.parametrize("invalid", [0, True, 9007199254740992, 1.5])
def test_invalid_limit_does_not_replace_previous_opt_in_state(tmp_path, invalid):
    runtime.save(tmp_path, SETTINGS)
    with pytest.raises(ValueError, match="positive whole numbers"):
        runtime.save(tmp_path, {**SETTINGS, "weekly_run_limit": invalid})
    assert runtime.status(tmp_path, now=OVERNIGHT)["settings"] == SETTINGS


def test_studio_endpoint_persists_opt_in_as_controls_and_observes_jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(studio, "ROOT", tmp_path)
    monkeypatch.setattr(studio, "JOBS", {"user-test": SimpleNamespace(state="running")})
    with ThreadingHTTPServer(("127.0.0.1", 0), studio.Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        url = f"http://127.0.0.1:{server.server_port}/api/learning-runtime"

        def post(payload, content_type="application/json", suffix=""):
            return Request(url + suffix, json.dumps(payload).encode(), headers={"Content-Type": content_type})

        try:
            with urlopen(url, timeout=2) as response:
                assert json.load(response)["settings"]["enabled"] is False
            with pytest.raises(HTTPError) as rejected:
                urlopen(post(SETTINGS, "text/plain"), timeout=2)
            assert rejected.value.code == 400
            with urlopen(post(SETTINGS), timeout=2) as response:
                enabled = json.load(response)
            assert enabled["settings"] == SETTINGS
            assert enabled["reasons"][0] == "A Studio job has priority."
            assert not enabled["runner_ready"]
            with urlopen(post({"runs_started": 0, "tokens": 0}, suffix="/meter"), timeout=2) as response:
                metered = json.load(response)
            assert metered["metering"]["opening_usage"] == {"runs_started": 0, "tokens": 0}
            assert not metered["eligible"]
            with urlopen(post({**SETTINGS, "enabled": False}), timeout=2) as response:
                assert json.load(response)["settings"]["enabled"] is False
            assert list(studio.JOBS) == ["user-test"]
        finally:
            server.shutdown()
            worker.join()
