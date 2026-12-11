"""A single, explicitly started practice-picker trial with baseline restoration."""
from pathlib import Path
from uuid import uuid4

from . import practice, strategies


SETTING = "pick_priority"


def _save(repo: Path, state: dict) -> dict:
    practice.write_json(repo / "practice" / practice.STRATEGY_FILE, state)
    return state


def start(repo: Path, previous: Path, baseline: Path) -> dict:
    result = strategies.evaluate(previous, baseline, stable_setting=SETTING)
    if (result["missing_or_incomparable"] or result["alternative"]["final_verdict"] != "PASS"
            or result["trial_id"] is not None or any(delta < 0 for delta in result["deltas"].values())):
        raise ValueError("A picker trial needs two independent, passing baseline runs with no measured improvement")
    with practice.locked(repo):
        state = practice.read_strategy(repo)
        pair = sorted((result["baseline"]["diary_sha256"], result["alternative"]["diary_sha256"]))
        if active := state["active_trial"]:
            if active["baseline_pair"] == pair:
                return state
            raise ValueError("Finish or cancel the active picker trial first")
        if pair in state["used_baseline_pairs"]:
            raise ValueError("A picker trial already used those baseline observations")
        current = state["priority"]
        if result["baseline"]["value"] != current:
            raise ValueError("The baseline evidence must describe the current picker priority")
        alternate = next(value for value in practice.PICK_PRIORITIES if value != current)
        receipt = strategies.write_receipt(repo, result)
        trial = {"id": uuid4().hex, "baseline": current, "alternative": alternate, "stall_receipt": receipt,
                 "baseline_pair": pair,
                 "context": result["context"], "unchanged_settings": result["unchanged_settings"],
                 "baseline_diary": result["alternative"]["diary_sha256"]}
        return _save(repo, {**state, "priority": alternate, "active_trial": trial,
                            "used_baseline_pairs": [*state["used_baseline_pairs"], pair]})


def finish(repo: Path, baseline: Path, alternative: Path) -> dict:
    result = strategies.evaluate(baseline, alternative)
    with practice.locked(repo):
        state = practice.read_strategy(repo)
        trial = state["active_trial"]
        if trial is None:
            last = state["last_trial"]
            if last and last.get("result") == result:
                return state
            raise ValueError("No picker trial matches this submission")
        if (result["trial_id"] != trial["id"] or result["setting"] != SETTING
                or result["context"] != trial["context"] or result["unchanged_settings"] != trial["unchanged_settings"]
                or result["baseline"]["value"] != trial["baseline"]
                or result["baseline"]["diary_sha256"] != trial["baseline_diary"]
                or result["alternative"]["value"] != trial["alternative"]):
            raise ValueError("The submission must match the active trial, frozen baseline and picker priorities")
        history = practice.read_history(repo)
        number = result["pick_number"]
        if number > len(history) or history[number - 1].get("trial_id") != trial["id"]:
            raise ValueError("Choose a numbered non-wildcard pick recorded during this trial")
        receipt = strategies.write_receipt(repo, result)
        finished = {**trial, "decision": result["decision"], "comparison_receipt": receipt, "result": result}
        return _save(repo, {**state, "priority": trial["baseline"], "active_trial": None, "last_trial": finished})


def cancel(repo: Path) -> dict:
    with practice.locked(repo):
        state = practice.read_strategy(repo)
        if trial := state["active_trial"]:
            return _save(repo, {**state, "priority": trial["baseline"], "active_trial": None,
                                "last_trial": {**trial, "decision": "cancelled"}})
        return state
