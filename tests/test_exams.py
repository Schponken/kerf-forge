"""Synthetic private-set fixtures verify grading without a real exam repository."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

from kerf import cli, exams


NOW = datetime(2026, 12, 11, 20, tzinfo=timezone.utc)


@pytest.fixture
def fixture(tmp_path):
    public, private = tmp_path / "kerf", tmp_path / "private"
    public.mkdir()
    private.mkdir()
    manifest = {"revision": "fixture-1", "interval_days": 7,
                "expected": {"synthetic-expected-true": True, "synthetic-expected-false": False}}
    (private / "exam.json").write_text(json.dumps(manifest))
    return public, private


def _submit(private, *, file="results.json", **fields):
    entry = {"attempt_id": "attempt-1", "revision": "fixture-1", "completed_at": NOW.isoformat(),
             "results": {"synthetic-expected-true": True, "synthetic-expected-false": False}, **fields}
    (private / file).write_text(json.dumps(entry))
    return file


def test_cli_explains_owner_setup_and_read_only_due_status(fixture, monkeypatch, capsys):
    public, private = fixture
    monkeypatch.setattr(cli, "ROOT", public)
    assert cli.main(["learn", "exam"]) == 0
    message = json.loads(capsys.readouterr().out)
    assert message["status"] == "setup_required" and "private kerf-exam" in message["message"]
    assert cli.main(["learn", "exam", "--private-set", str(private)]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "ready", "due": True, "next_due_at": None, "scores": []}
    assert not (private / exams.HISTORY).exists()
    assert list(public.iterdir()) == []


def test_cli_grades_an_explicit_submission(fixture, monkeypatch, capsys):
    public, private = fixture
    monkeypatch.setattr(cli, "ROOT", public)
    filename = _submit(private, completed_at=datetime.now(timezone.utc).isoformat())
    assert cli.main(["learn", "exam", "--private-set", str(private), "--submission", filename]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "graded"
    assert output["score"] == {"matched": 2, "total": 2}
    assert list(public.iterdir()) == []


def test_reports_comparable_scores_due_date_and_no_private_cases(fixture):
    public, private = fixture
    wrong = _submit(private, results={"synthetic-expected-true": True, "synthetic-expected-false": True})
    first = exams.exam(public, str(private), wrong, now=NOW)
    assert first["score"] == {"matched": 1, "total": 2}
    second_time = NOW + timedelta(days=1)
    correct = _submit(private, attempt_id="attempt-2", completed_at=second_time.isoformat())
    second = exams.exam(public, str(private), correct, now=second_time)
    assert second["score"] == {"matched": 2, "total": 2}
    assert [row["matched"] for row in second["scores"]] == [1, 2]
    assert "synthetic-expected" not in json.dumps(second)
    assert "attempt-2" not in json.dumps(second)
    next_due = second_time + timedelta(days=7)
    assert exams.exam(public, str(private), now=next_due - timedelta(seconds=1))["due"] is False
    assert exams.exam(public, str(private), now=next_due)["due"] is True
    assert second["next_due_at"] == next_due.isoformat()
    assert list(public.iterdir()) == []
    assert (private / exams.HISTORY).stat().st_mode & 0o077 == 0

    with sqlite3.connect(private / exams.HISTORY) as conn:
        rows = list(conn.execute("SELECT * FROM attempts"))
    assert "synthetic-expected" not in str(rows)


@pytest.mark.parametrize("fields, message", [
    ({"results": {"synthetic-expected-true": True}}, "results for every case"),
    ({"results": {"synthetic-expected-true": 1, "synthetic-expected-false": False}}, "must be Boolean"),
    ({"revision": "past-revision"}, "different exam revision"),
    ({"completed_at": (NOW + timedelta(seconds=1)).isoformat()}, "in the future"),
    ({"completed_at": "2026-12-11T20:00:00"}, "with a time zone"),
])
def test_missing_stale_or_untyped_results_never_create_scores(fixture, fields, message):
    public, private = fixture
    submitted = _submit(private, **fields)
    with pytest.raises(ValueError, match=message):
        exams.exam(public, str(private), submitted, now=NOW)
    assert not (private / exams.HISTORY).exists()


def test_late_evidence_uses_completion_time_and_can_be_retried(fixture):
    public, private = fixture
    logged_time = NOW - timedelta(days=30)
    submission = _submit(private, completed_at=logged_time.isoformat())
    result = exams.exam(public, str(private), submission, now=NOW)
    assert result["due"]
    assert result["next_due_at"] == (logged_time + timedelta(days=7)).isoformat()
    retry = exams.exam(public, str(private), submission, now=NOW + timedelta(days=1))
    assert retry == result


def test_interval_must_fit_the_calendar(fixture):
    public, private = fixture
    path = private / "exam.json"
    manifest = json.loads(path.read_text())
    manifest["interval_days"] = 730
    path.write_text(json.dumps(manifest))
    result = exams.exam(public, str(private), _submit(private), now=NOW)
    assert result["next_due_at"] == (NOW + timedelta(days=730)).isoformat()
    manifest["interval_days"] = 100_000_000
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="outside the calendar"):
        exams.exam(public, str(private), now=NOW)


def test_parallel_duplicates_do_not_record_a_second_score(fixture):
    public, private = fixture
    submitted = _submit(private)

    def grade(_):
        return exams.exam(public, str(private), submitted, now=NOW)

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = list(pool.map(grade, [0, 1]))
    assert [report["score"]["matched"] for report in reports] == [2, 2]
    assert len(exams.exam(public, str(private), now=NOW)["scores"]) == 1
    changed = _submit(private, results={"synthetic-expected-true": False, "synthetic-expected-false": False})
    with pytest.raises(ValueError, match="already records different evidence"):
        exams.exam(public, str(private), changed, now=NOW)


def test_changed_rubric_requires_new_revision_and_starts_new_series(fixture):
    public, private = fixture
    exams.exam(public, str(private), _submit(private), now=NOW)
    path = private / "exam.json"
    manifest = json.loads(path.read_text())
    manifest["expected"]["synthetic-expected-false"] = True
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Assign a new exam revision"):
        exams.exam(public, str(private), now=NOW)
    manifest["revision"] = "fixture-2"
    path.write_text(json.dumps(manifest))
    result = exams.exam(public, str(private), now=NOW)
    assert result["due"] and result["scores"] == []


def test_requires_separate_private_directory_and_confined_inputs(fixture):
    public, private = fixture
    with pytest.raises(ValueError, match="separate"):
        exams.exam(public, str(public / "practice"), now=NOW)
    with pytest.raises(ValueError, match="stay inside"):
        exams.exam(public, str(private), "../elsewhere.json", now=NOW)
    submission = private / "linked.json"
    submission.symlink_to(public / "input.json")
    with pytest.raises(ValueError, match="symbolic links"):
        exams.exam(public, str(private), submission.name, now=NOW)
    assert not (private / exams.HISTORY).exists()
