"""Compare paired, manually recorded strategy trials without applying settings."""
import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import diary, sources


CONTEXT = ("project", "category", "scenario", "engine", "model", "checks")
TOKENS = ("input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens")


def _nonempty(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def _setting(value: object) -> bool:
    return type(value) in (str, bool, int) or type(value) is float and math.isfinite(value)


def _load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Trial records and diary snapshots must be JSON objects")
    return data


def _read_observation(path: Path) -> tuple[dict, dict]:
    observation = _load(path)
    context = observation.get("context")
    if not isinstance(context, dict) or not all(_nonempty(context.get(key)) for key in CONTEXT):
        raise ValueError("Each trial needs project, category, scenario, engine, model and checks context")
    settings = observation.get("settings")
    if not isinstance(settings, dict) or not settings or not all(
        _nonempty(key) and _setting(value) for key, value in settings.items()
    ):
        raise ValueError("Each trial needs named, scalar strategy settings")
    snapshot = _load(sources.inside(path.parent, observation.get("diary")))
    if snapshot.get("project") != context["project"]:
        raise ValueError("Diary project must match the declared trial project")
    return observation, snapshot


def _exam(value: object) -> dict | None:
    if value is None:
        return None
    if (not isinstance(value, dict) or not _nonempty(value.get("series"))
            or not _count(value.get("matched")) or not _count(value.get("total"))
            or value["total"] == 0 or value["matched"] > value["total"]):
        raise ValueError("Optional exam evidence needs an aggregate series, matched count and nonzero total")
    return {key: value[key] for key in ("series", "matched", "total")}


def _metrics(snapshot: dict, model: str) -> tuple[dict, set[str], set[str]]:
    sessions = snapshot.get("sessions")
    session_ids = set()
    tokens = None
    if isinstance(sessions, list) and sessions and all(
        isinstance(row, dict) and _nonempty(row.get("session_id"))
        and _count(row.get("messages")) and row["messages"] > 0
        and row.get("models") == [model] and all(_count(row.get(key)) for key in TOKENS)
        for row in sessions
    ):
        session_ids = {row["session_id"] for row in sessions}
        if len(session_ids) == len(sessions):
            tokens = {key: sum(row[key] for row in sessions) for key in TOKENS}

    reviews = snapshot.get("reviews")
    review_ids = set()
    rounds = verdict = None
    if isinstance(reviews, list) and reviews and all(
        isinstance(row, dict) and _nonempty(row.get("commit")) and row.get("verdict") in ("PASS", "FAIL")
        for row in reviews
    ):
        review_ids = {row["commit"] for row in reviews}
        if len(review_ids) == len(reviews):
            rounds, verdict = len(reviews), reviews[-1]["verdict"]

    problems = snapshot.get("problems")
    late = None
    if isinstance(problems, list) and all(
        isinstance(row, dict) and _nonempty(row.get("id")) and row.get("stage") in diary.STAGES for row in problems
    ) and len({row["id"] for row in problems}) == len(problems):
        late = sum(row["stage"] in ("detail", "final review") for row in problems)
    return {"measured_tokens": tokens, "review_rounds": rounds, "late_recorded_issues": late,
            "final_verdict": verdict}, session_ids, review_ids


def _project_commits(snapshot: dict) -> set[str]:
    commits = snapshot.get("commits")
    if not isinstance(commits, list) or not all(
        isinstance(row, dict) and _nonempty(row.get("hash")) for row in commits
    ):
        return set()
    identifiers = {row["hash"] for row in commits}
    return identifiers if len(identifiers) == len(commits) else set()


def _digest(data: dict) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def write_receipt(repo: Path, result: dict) -> str:
    directory = sources.inside(repo, ".cache/learning-strategies")
    directory.mkdir(parents=True, exist_ok=True)
    content = json.dumps(result, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    identifier = _digest(result)
    target = directory / f"{identifier}.json"
    # Give simultaneous callers one complete receipt for identical evidence.
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            try:
                os.link(temporary, target)
            except FileExistsError:
                if target.is_symlink() or target.read_text(encoding="utf-8") != content:
                    raise ValueError("A different strategy comparison receipt already occupies this path") from None
        finally:
            temporary.unlink(missing_ok=True)
    return str(target.relative_to(repo))


def evaluate(baseline: Path, alternative: Path, *, stable_setting: str | None = None) -> dict:
    a, a_diary = _read_observation(baseline)
    b, b_diary = _read_observation(alternative)
    if a["context"] != b["context"]:
        raise ValueError("Compare trials with identical declared context")
    a_settings, b_settings = a["settings"], b["settings"]
    changed = [key for key in a_settings
               if key in b_settings and (type(a_settings[key]) is not type(b_settings[key])
                                          or a_settings[key] != b_settings[key])]
    if stable_setting is None:
        if a_settings.keys() != b_settings.keys() or len(changed) != 1:
            raise ValueError("Change exactly one strategy setting between trials")
        setting = changed[0]
    else:
        if a_settings.keys() != b_settings.keys() or changed or stable_setting not in a_settings:
            raise ValueError("The two baseline observations must use the same picker strategy settings")
        setting = stable_setting
    context = {key: a["context"][key] for key in CONTEXT}
    a_metrics, a_sessions, a_reviews = _metrics(a_diary, context["model"])
    b_metrics, b_sessions, b_reviews = _metrics(b_diary, context["model"])
    a_metrics["exam_score"], b_metrics["exam_score"] = _exam(a.get("exam_score")), _exam(b.get("exam_score"))

    core = ("measured_tokens", "review_rounds", "late_recorded_issues", "final_verdict")
    incomplete = [f"{side}.{metric}" for side, metrics in (("baseline", a_metrics), ("alternative", b_metrics))
                  for metric in core if metrics[metric] is None]
    a_commits, b_commits = _project_commits(a_diary), _project_commits(b_diary)
    if not a_commits or not b_commits:
        incomplete.append("independent_project_commit_history")
    if a_commits & b_commits:
        incomplete.append("shared_project_commits")
    if a_sessions & b_sessions:
        incomplete.append("shared_session_records")
    if a_reviews & b_reviews:
        incomplete.append("shared_review_records")
    scores = a_metrics["exam_score"], b_metrics["exam_score"]
    if any(scores) and (not all(scores) or any(scores[0][key] != scores[1][key] for key in ("series", "total"))):
        incomplete.append("comparable_exam_score")
    if a_metrics["final_verdict"] == "FAIL":
        incomplete.append("baseline_review_failed")

    deltas = {}
    if not incomplete:
        deltas = {key: b_metrics[key] - a_metrics[key] for key in ("review_rounds", "late_recorded_issues")}
        deltas["measured_tokens"] = sum(b_metrics["measured_tokens"].values()) - sum(a_metrics["measured_tokens"].values())
        if all(scores):
            deltas["exam_matches_lost"] = scores[0]["matched"] - scores[1]["matched"]

    if incomplete:
        decision = "insufficient_evidence"
    elif b_metrics["final_verdict"] == "FAIL" or any(value > 0 for value in deltas.values()):
        decision = "keep_baseline_regression"
    elif any(value < 0 for value in deltas.values()):
        decision = "propose_alternative_for_review"
    else:
        decision = "keep_baseline_no_improvement"

    trial_id, pick_number = b.get("trial_id"), b.get("pick_number")
    if trial_id is not None and (not _nonempty(trial_id) or not _count(pick_number) or pick_number == 0):
        raise ValueError("A picker trial result needs its trial ID and positive pick number")
    return {
        "trial_id": trial_id,
        "pick_number": pick_number,
        "context": context,
        "setting": setting,
        "unchanged_settings": {key: value for key, value in a_settings.items() if key != setting},
        "baseline": {"value": a_settings[setting], "diary_sha256": _digest(a_diary), **a_metrics},
        "alternative": {"value": b_settings[setting], "diary_sha256": _digest(b_diary), **b_metrics},
        "late_stage_basis": "diary classification from git history",
        "decision": decision,
        "retained_value": a_settings[setting],
        "deltas": deltas,
        "missing_or_incomparable": incomplete,
    }
def compare(repo: Path, baseline: Path, alternative: Path) -> dict:
    result = evaluate(baseline, alternative)
    return {**result, "receipt": write_receipt(repo, result)}
