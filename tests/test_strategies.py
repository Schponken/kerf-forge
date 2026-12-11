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


def _use_picker_setting(path, **fields):
    observation = json.loads(path.read_text())
    observation["settings"]["pick_priority"] = observation["settings"].pop("review_order")
    observation.update(fields)
    path.write_text(json.dumps(observation))
    return path


@pytest.fixture
def picker_trial_env(tmp_path, trial):
    from kerf import practice

    def idea(identifier, mode, category, family):
        return {"id": identifier, "mode": mode, "category": category, "family": family,
                "prompt": f"Practice {category}", "source": "Synthetic fixture"}
    rare = idea("rare", "new", "rare", "recent-family")
    familiar = idea("familiar", "new", "common", "fresh-family")
    revisit = idea("revisit", "revisit", "revisit", "revisit")
    drill = idea("drill", "drill", "drill", "drill")
    path = tmp_path / "learning/ideas.json"
    path.parent.mkdir()
    path.write_text(json.dumps([rare, familiar, revisit, drill]))
    with practice.locked(tmp_path):
        practice.write_json(tmp_path / "practice/picks.json", [
            idea("old-new", "new", "old", "recent-family"), revisit,
            idea("old-drill", "drill", "common", "old"),
        ])

    def observation(name, *, tokens=100, rounds=1, late=0, value="avoid_similar", **fields):
        return _use_picker_setting(trial(name, tokens=tokens, rounds=rounds, late=late, value=value), **fields)

    return observation


def test_real_picker_uses_trial_then_restores_baseline_on_regression(picker_trial_env, tmp_path, monkeypatch, capsys):
    from kerf import pick_trials, practice

    previous = picker_trial_env("previous", tokens=85)
    baseline = picker_trial_env("baseline", tokens=100)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    assert cli.main(["learn", "picker-trial", "start", str(previous), str(baseline)]) == 0
    pending = json.loads(capsys.readouterr().out)
    assert pending["priority"] == "coverage"
    trial_id = pending["active_trial"]["id"]
    assert pick_trials.start(tmp_path, previous, baseline)["active_trial"]["id"] == trial_id
    with pytest.raises(ValueError, match="active picker trial"):
        pick_trials.start(tmp_path, previous, picker_trial_env("other-baseline"))
    pick = practice.pick(tmp_path)
    assert (pick["idea"]["id"], pick["trial_id"], pick["priority"]) == ("rare", trial_id, "coverage")
    assert not pick["wildcard"]
    assert pick["warning"] == "Too similar to a recent pick."

    # The trial lowered measured tokens but increased late findings.
    stale = picker_trial_env("stale", tokens=70, late=1, value="coverage",
                             trial_id="old-trial", pick_number=pick["pick_number"])
    with pytest.raises(ValueError, match="active trial"):
        pick_trials.finish(tmp_path, baseline, stale)
    wrong_pick = picker_trial_env("wrong-pick", tokens=70, late=1, value="coverage",
                                  trial_id=trial_id, pick_number=3)
    with pytest.raises(ValueError, match="numbered non-wildcard"):
        pick_trials.finish(tmp_path, baseline, wrong_pick)
    result_path = picker_trial_env("result", tokens=70, late=1, value="coverage",
                                    trial_id=trial_id, pick_number=pick["pick_number"])
    completed = pick_trials.finish(tmp_path, baseline, result_path)
    assert completed["priority"] == "avoid_similar"
    assert completed["active_trial"] is None
    assert completed["last_trial"]["decision"] == "keep_baseline_regression"
    assert pick_trials.finish(tmp_path, baseline, result_path) == completed
    with pytest.raises(ValueError, match="already used"):
        pick_trials.start(tmp_path, previous, baseline)
    assert practice.pick(tmp_path)["wildcard"]  # Pick five retains the fixed cadence.
    practice.pick(tmp_path)
    after = practice.pick(tmp_path)
    assert (after["idea"]["id"], after["trial_id"], after["priority"]) == ("familiar", None, "avoid_similar")
    assert after["mix"] == {"new": 3, "revisit": 2, "drill": 2}


def test_picker_trial_requires_stalled_baseline_and_missing_result_restores(picker_trial_env, tmp_path):
    from kerf import pick_trials, practice

    previous, baseline = map(picker_trial_env, ("previous", "baseline"))
    improved = picker_trial_env("improved", tokens=50)
    with pytest.raises(ValueError, match="no measured improvement"):
        pick_trials.start(tmp_path, previous, improved)
    mixed = picker_trial_env("mixed", tokens=50, late=1)
    with pytest.raises(ValueError, match="no measured improvement"):
        pick_trials.start(tmp_path, previous, mixed)
    assert practice.read_strategy(tmp_path)["priority"] == "avoid_similar"

    prior = pick_trials.start(tmp_path, previous, baseline)
    trial_id = prior["active_trial"]["id"]
    pick = practice.pick(tmp_path)
    result = picker_trial_env("result", tokens=50, value="coverage",
                              trial_id=trial_id, pick_number=pick["pick_number"])
    diary = tmp_path / "result-diary.json"
    data = json.loads(diary.read_text())
    data["sessions"] = []
    diary.write_text(json.dumps(data))
    completed = pick_trials.finish(tmp_path, baseline, result)
    assert completed["last_trial"]["decision"] == "insufficient_evidence"
    assert completed["priority"] == "avoid_similar"

    second, third = map(picker_trial_env, ("second-base", "third-base"))
    second_trial = pick_trials.start(tmp_path, second, third)["active_trial"]["id"]
    practice.pick(tmp_path)  # This fixture's next pick is the wildcard.
    ranked = practice.pick(tmp_path)
    assert ranked["trial_id"] == second_trial
    improved = picker_trial_env("clean-improvement", tokens=50, value="coverage",
                                 trial_id=second_trial, pick_number=ranked["pick_number"])
    proposal = pick_trials.finish(tmp_path, third, improved)
    assert proposal["last_trial"]["decision"] == "propose_alternative_for_review"
    assert proposal["priority"] == "avoid_similar"

    fourth, fifth = map(picker_trial_env, ("fourth-base", "fifth-base"))
    pick_trials.start(tmp_path, fourth, fifth)
    stopped = pick_trials.cancel(tmp_path)
    assert stopped["priority"] == "avoid_similar"
    assert stopped["active_trial"] is None
    assert stopped["last_trial"]["decision"] == "cancelled"
