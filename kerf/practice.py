"""Pick a manual Learning Mode exercise and remember previous suggestions."""
from collections import Counter
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import random
from tempfile import NamedTemporaryFile


MODES = ("new", "revisit", "drill")
DEFAULT_PRIORITY = "avoid_similar"
PICK_PRIORITIES = (DEFAULT_PRIORITY, "coverage")
STRATEGY_FILE = "pick-strategy.json"
IDEA_FIELDS = ("id", "mode", "category", "family", "prompt", "source")


def _valid_rows(rows: object, fields: tuple[str, ...]) -> bool:
    return isinstance(rows, list) and all(
        isinstance(row, dict) and row.get("mode") in MODES
        and all(isinstance(row.get(field), str) and row[field].strip() for field in fields)
        for row in rows
    )


def _choose(ideas: list[dict], history: list[dict], priority: str) -> tuple[dict, bool, list[str]]:
    mix = Counter(row["mode"] for row in history)
    mode = min(MODES, key=mix.__getitem__)
    candidates = [idea for idea in ideas if idea["mode"] == mode]
    recent = history[-5:]

    def similar_ids(idea: dict) -> list[str]:
        return sorted({row["id"] for row in recent
                       if row["id"] == idea["id"] or row["family"] == idea["family"]})

    wildcard = (len(history) + 1) % 5 == 0
    if wildcard:
        idea = random.choice(candidates)
    else:
        coverage = Counter(row["category"] for row in history)
        repeats = Counter(row["id"] for row in history)
        def rank(row):
            criteria = (bool(similar_ids(row)), coverage[row["category"]])
            if priority == "coverage":
                criteria = criteria[::-1]
            return (*criteria, repeats[row["id"]], row["id"])

        idea = min(candidates, key=rank)
    return idea, wildcard, similar_ids(idea)


def pick(repo: Path) -> dict:
    """Record a suggestion only. Coverage counts suggestions, never completed work."""
    ideas = json.loads((repo / "learning/ideas.json").read_text(encoding="utf-8"))
    if (not _valid_rows(ideas, IDEA_FIELDS)
            or {row["mode"] for row in ideas} != set(MODES)
            or len({row["id"] for row in ideas}) != len(ideas)):
        raise ValueError("learning/ideas.json needs unique, sourced ideas for new, revisit, and drill")

    directory = repo / "practice"
    path = directory / "picks.json"
    with locked(repo):
        history = read_history(repo)
        strategy = read_strategy(repo)
        idea, wildcard, similar = _choose(ideas, history, strategy["priority"])
        active = strategy["active_trial"]
        trial_id = active["id"] if active and not wildcard else None
        history.append({**idea, "trial_id": trial_id} if trial_id else idea)
        write_json(path, history)

    coverage = dict.fromkeys((row["category"] for row in ideas), 0)
    for row in history:
        category = row["category"]
        coverage[category] = coverage.get(category, 0) + 1
    mix = Counter(row["mode"] for row in history)
    return {"pick_number": len(history), "idea": idea, "wildcard": wildcard,
            "warning": "Too similar to a recent pick." if similar else None,
            "similar_to": similar, "coverage": coverage,
            "priority": strategy["priority"], "trial_id": trial_id,
            "mix": {mode: mix[mode] for mode in MODES}}

@contextmanager
def locked(repo: Path):
    directory = repo / "practice"
    if directory.is_symlink():
        raise ValueError("practice must be a directory in the Kerf checkout")
    directory.mkdir(exist_ok=True)
    lock_path = directory / ".picks.lock"
    if lock_path.is_symlink():
        raise ValueError("practice lock cannot be a symbolic link")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read_history(repo: Path) -> list[dict]:
    path = repo / "practice/picks.json"
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("practice history cannot use symbolic links")
    try:
        history = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if not _valid_rows(history, IDEA_FIELDS):
        raise ValueError("practice/picks.json is not a valid pick history")
    return history

def read_strategy(repo: Path) -> dict:
    path = repo / "practice" / STRATEGY_FILE
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Practice strategy paths cannot use symbolic links")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"priority": DEFAULT_PRIORITY, "active_trial": None, "last_trial": None, "used_baseline_pairs": []}
    if (not isinstance(data, dict) or data.get("priority") not in PICK_PRIORITIES
            or "active_trial" not in data or "last_trial" not in data
            or not isinstance(data.get("used_baseline_pairs"), list)):
        raise ValueError("The practice strategy state is invalid")
    for key in ("active_trial", "last_trial"):
        trial = data[key]
        if trial is not None and (not isinstance(trial, dict) or not isinstance(trial.get("id"), str)
                                  or trial.get("baseline") not in PICK_PRIORITIES):
            raise ValueError("The practice strategy trial is invalid")
    active = data["active_trial"]
    if active and active.get("alternative") != data["priority"]:
        raise ValueError("The active trial priority differs from the saved picker priority")
    return data


def write_json(path: Path, data: dict | list) -> None:
    """Publish a complete local JSON record. The caller holds the practice lock."""
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            prefix=f".{path.stem}-", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
