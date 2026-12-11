"""Manual practice picks stay local, balanced, and safe to run concurrently."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

import pytest

from kerf import practice


@pytest.fixture
def practice_repo(tmp_path):
    ideas = tmp_path / "learning/ideas.json"
    ideas.parent.mkdir()
    ideas.write_bytes((Path(practice.__file__).resolve().parents[1] / "learning/ideas.json").read_bytes())
    return tmp_path


def test_picks_balance_modes_and_draw_every_fifth_with_wildcard(practice_repo, monkeypatch):
    wildcard_modes = []

    def choose(candidates):
        wildcard_modes.append({idea["mode"] for idea in candidates})
        return candidates[-1]

    monkeypatch.setattr(practice.random, "choice", choose)
    picks = [practice.pick(practice_repo) for _ in range(30)]
    assert [pick["pick_number"] for pick in picks if pick["wildcard"]] == [5, 10, 15, 20, 25, 30]
    assert wildcard_modes == [{pick["idea"]["mode"]} for pick in picks if pick["wildcard"]]
    mix = Counter()
    for count, pick in enumerate(picks, 1):
        mix[pick["idea"]["mode"]] += 1
        assert pick["mix"] == {mode: mix[mode] for mode in practice.MODES}
        if count >= 3:
            assert all(mix[mode] / count >= .15 for mode in practice.MODES)
    assert dict(mix) == {"new": 10, "revisit": 10, "drill": 10}


def test_picks_expand_coverage(practice_repo):
    path = practice_repo / "learning/ideas.json"
    ideas = json.loads(path.read_text())
    for _ in range(3):
        practice.pick(practice_repo)
    ideas.append({**ideas[0], "id": "bench-label-tray", "category": "labeling", "family": "labeling"})
    path.write_text(json.dumps(ideas))
    pick = practice.pick(practice_repo)
    assert pick["idea"]["id"] == "bench-label-tray"
    assert pick["coverage"]["labeling"] == 1
    assert sum(pick["coverage"].values()) == 4

def test_warns_when_a_wildcard_repeats_a_recent_family(practice_repo, monkeypatch):
    ideas = json.loads((practice_repo / "learning/ideas.json").read_text())
    by_id = {idea["id"]: idea for idea in ideas}
    history = [by_id[name] for name in ("cord-guide", "bracket-revisit", "fastener-fit-drill", "desk-tray",
                                      "pan-tilt-revisit", "fastener-fit-drill", "desk-tray", "pan-tilt-revisit",
                                      "cable-retention-drill")]
    path = practice_repo / "practice/picks.json"
    path.parent.mkdir()
    path.write_text(json.dumps(history))
    monkeypatch.setattr(practice.random, "choice", lambda choices: next(
        idea for idea in choices if idea["id"] == "cord-guide"
    ))

    pick = practice.pick(practice_repo)
    assert pick["wildcard"]
    assert pick["warning"] == "Too similar to a recent pick."
    assert pick["similar_to"] == ["cable-retention-drill"]


def test_concurrent_picks_keep_both_suggestions(practice_repo):
    with ThreadPoolExecutor(max_workers=2) as pool:
        picks = list(pool.map(practice.pick, [practice_repo, practice_repo]))
    assert sorted(pick["pick_number"] for pick in picks) == [1, 2]
    saved = json.loads((practice_repo / "practice/picks.json").read_text())
    assert [idea["mode"] for idea in saved] == ["new", "revisit"]


@pytest.mark.parametrize("bad_history", ["{", "{}", '[{"mode":"new"}]'])
def test_bad_history_is_never_replaced(practice_repo, bad_history):
    path = practice_repo / "practice/picks.json"
    path.parent.mkdir()
    path.write_text(bad_history)
    with pytest.raises(ValueError):
        practice.pick(practice_repo)
    assert path.read_text() == bad_history


def test_incomplete_idea_catalog_does_not_create_history(practice_repo):
    path = practice_repo / "learning/ideas.json"
    path.write_text("[]")
    with pytest.raises(ValueError, match="sourced ideas"):
        practice.pick(practice_repo)
    assert not (practice_repo / "practice").exists()
