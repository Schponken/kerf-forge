"""A controlled comparison uses observed evidence and never applies its proposal."""
import json

import pytest

from kerf import cli, strategies


@pytest.fixture
def trial(tmp_path):
    def create(side, *, tokens, rounds, late, value):
        filename = f"{side}-diary.json"
        snapshot = {
            "project": "fixture",
            "commits": [{"hash": f"{side}-{index}"} for index in range(rounds)],
            "sessions": [{"session_id": side, "messages": 1, "models": ["fixture-model"],
                          "input_tokens": tokens, "output_tokens": 10, "cache_creation_tokens": 5,
                          "cache_read_tokens": 3}],
            "reviews": [{"commit": f"{side}-{index}", "verdict": "PASS"} for index in range(rounds)],
            "problems": [{"id": f"{side}-{index}", "stage": "final review"} for index in range(late)],
        }
        (tmp_path / filename).write_text(json.dumps(snapshot))
        record = {
            "context": {"project": "fixture", "category": "fixtures", "scenario": "align bracket",
                        "engine": "fixture-revision", "model": "fixture-model", "checks": "fixed-checks"},
            "settings": {"review_order": value, "intake": "guided"},
            "diary": filename,
        }
        path = tmp_path / f"{side}.json"
        path.write_text(json.dumps(record))
        return path

    return create


def test_cli_retains_baseline_for_a_bad_alternative(trial, tmp_path, monkeypatch, capsys):
    baseline = trial("base", tokens=100, rounds=1, late=0, value="early")
    alternative = trial("alternative", tokens=140, rounds=2, late=3, value="later")
    project = tmp_path / "projects"
    project.mkdir()
    sentinel = project / "project.yaml"
    sentinel.write_text("unchanged")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    assert cli.main(["learn", "compare", str(baseline), str(alternative)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["decision"] == "keep_baseline_regression"
    assert result["retained_value"] == "early"
    assert result["deltas"] == {"measured_tokens": 40, "review_rounds": 1, "late_recorded_issues": 3}
    assert result["context"]["checks"] == "fixed-checks"
    receipt = tmp_path / result.pop("receipt")
    assert json.loads(receipt.read_text()) == result
    assert sentinel.read_text() == "unchanged"


def test_missing_usage_is_unknown_and_shared_evidence_is_incomparable(trial, tmp_path):
    baseline = trial("base", tokens=100, rounds=1, late=1, value="early")
    alternative = trial("alternative", tokens=80, rounds=1, late=0, value="later")
    path = tmp_path / "alternative-diary.json"
    data = json.loads(path.read_text())
    data["sessions"] = []
    data["reviews"][0]["commit"] = "base-0"
    data["commits"].append({"hash": "base-0"})
    path.write_text(json.dumps(data))
    result = strategies.compare(tmp_path, baseline, alternative)
    assert result["alternative"]["measured_tokens"] is None
    assert result["alternative"]["late_recorded_issues"] == 0
    assert result["missing_or_incomparable"] == [
        "alternative.measured_tokens", "shared_project_commits", "shared_review_records"
    ]
    assert result["decision"] == "insufficient_evidence"
    assert result["retained_value"] == "early"


@pytest.mark.parametrize("change", ["setting", "context"])
def test_rejects_uncontrolled_changes(trial, tmp_path, change):
    baseline = trial("base", tokens=100, rounds=1, late=1, value="early")
    alternative = trial("alternative", tokens=80, rounds=1, late=0, value="later")
    data = json.loads(alternative.read_text())
    if change == "setting":
        data["settings"]["intake"] = "freeform"
    else:
        data["context"]["checks"] = "different-checks"
    alternative.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="exactly one|identical declared context"):
        strategies.compare(tmp_path, baseline, alternative)
    assert not (tmp_path / ".cache").exists()


def test_improvement_is_only_a_proposal_and_lower_exam_score_keeps_baseline(trial, tmp_path):
    baseline = trial("base", tokens=100, rounds=2, late=2, value="early")
    alternative = trial("alternative", tokens=80, rounds=1, late=1, value="later")
    result = strategies.compare(tmp_path, baseline, alternative)
    assert result["decision"] == "propose_alternative_for_review"
    assert result["retained_value"] == "early"
    assert strategies.compare(tmp_path, baseline, alternative)["receipt"] == result["receipt"]
    for path, matched in ((baseline, 4), (alternative, 3)):
        data = json.loads(path.read_text())
        data["exam_score"] = {"series": "fixture-rubric", "matched": matched, "total": 4}
        path.write_text(json.dumps(data))
    result = strategies.compare(tmp_path, baseline, alternative)
    assert result["deltas"]["exam_matches_lost"] == 1
    assert result["decision"] == "keep_baseline_regression"
    assert result["retained_value"] == "early"
