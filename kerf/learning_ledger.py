"""Local Learning reservations and measured run facts. This module never starts a worker."""
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re

from . import practice, sources


FILE = "learning-runs.json"
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
MAX_SAFE_INTEGER = 2**53 - 1
TERMINAL = ("completed", "failed", "interrupted")


def _count(value: object) -> bool:
    return type(value) is int and 0 <= value <= MAX_SAFE_INTEGER


def valid_week(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        day = date.fromisoformat(value)
        return day.weekday() == 0 and day.isoformat() == value
    except ValueError:
        return False


def _run_id(value: object) -> bool:
    return isinstance(value, str) and RUN_ID.fullmatch(value) is not None


def _valid_row(row: object) -> bool:
    if (not isinstance(row, dict) or not _run_id(row.get("id")) or not valid_week(row.get("week_start"))
            or not _count(row.get("max_tokens")) or row["max_tokens"] == 0
            or not isinstance(row.get("reserved_at"), str) or "tokens" not in row):
        return False
    if row.get("state") == "reserved":
        return row["tokens"] is None and row.get("finished_at") is None
    return (row.get("state") in TERMINAL and isinstance(row.get("finished_at"), str)
            and (row["tokens"] is None or _count(row["tokens"])))


def _path(repo: Path) -> Path:
    return sources.inside(repo, f"practice/{FILE}")


def read(repo: Path) -> dict | None:
    try:
        data = json.loads(_path(repo).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise ValueError("Learning run accounting is invalid; restore a valid ledger before proceeding") from exc
    opening = data.get("opening") if isinstance(data, dict) else None
    runs = data.get("runs") if isinstance(data, dict) else None
    if (not isinstance(opening, dict) or not valid_week(opening.get("week_start"))
            or not isinstance(opening.get("initialized_at"), str)
            or not isinstance(opening.get("basis"), dict)
            or any(key not in opening or (opening[key] is not None and not _count(opening[key]))
                   for key in ("runs_started", "tokens"))
            or not isinstance(runs, list) or not all(_valid_row(row) for row in runs)
            or len({row["id"] for row in runs}) != len(runs)
            or sum(row["state"] == "reserved" for row in runs) > 1):
        raise ValueError("Learning run accounting is invalid; restore a valid ledger before proceeding")
    return data


def summary(data: dict | None, week: str, legacy: dict) -> dict:
    if data is None or week < data["opening"]["week_start"]:
        return {"source": "legacy_receipt", "usage": legacy, "active": None, "outcomes": None,
                "opening_usage": None, "opening_basis": None, "tracking_started_at": None,
                "partial_week": None, "overrun_count": None}
    opening = data["opening"]
    full_opening = week != opening["week_start"]
    if full_opening:
        opening = {"runs_started": 0, "tokens": 0, "basis": {}}
    starts = [row for row in data["runs"] if row["week_start"] == week]
    finished = [row for row in starts if row["state"] in TERMINAL]
    active = next((row for row in data["runs"] if row["state"] == "reserved"), None)
    tokens = opening["tokens"]
    if tokens is None or any(row["tokens"] is None for row in finished):
        tokens = None
    else:
        tokens += sum(row["tokens"] for row in finished)
    return {
        "source": "ledger",
        "usage": {"runs_started": (opening["runs_started"] + len(starts)
                                   if opening["runs_started"] is not None else None), "tokens": tokens},
        "active": active,
        "outcomes": {state: sum(row["state"] == state for row in starts) for state in ("reserved", *TERMINAL)},
        "opening_usage": {key: opening[key] for key in ("runs_started", "tokens")},
        "opening_basis": opening["basis"],
        "tracking_started_at": data["opening"]["initialized_at"],
        "partial_week": opening["runs_started"] is None or opening["tokens"] is None,
        "overrun_count": sum(row["tokens"] is not None and row["tokens"] > row["max_tokens"] for row in finished),
    }


def _instant(now: datetime | None) -> datetime:
    moment = now if now is not None else datetime.now(timezone.utc)
    if moment.utcoffset() is None:
        raise ValueError("Learning run timestamps must include a time zone")
    return moment.astimezone(timezone.utc)


def _new_ledger(week: str, legacy: dict, reported: dict, moment: datetime) -> dict:
    counts, basis = {}, {}
    for key, existing in legacy.items():
        offered = reported.get(key)
        if existing is not None and offered is not None and existing != offered:
            raise ValueError("Opening counts conflict with the existing measured usage receipt")
        counts[key] = existing if existing is not None else offered
        basis[key] = "legacy_receipt" if existing is not None else "reported_measurement" if offered is not None else None
    return {"opening": {"week_start": week, "initialized_at": moment.isoformat(),
                        "basis": basis, **counts}, "runs": []}


def initialize(repo: Path, reported: dict | None = None, *, now: datetime | None = None) -> None:
    from . import learning_runtime

    supplied = {} if reported is None else reported
    if (not isinstance(supplied, dict) or supplied.keys() - {"runs_started", "tokens"}
            or any(value is not None and not _count(value) for value in supplied.values())):
        raise ValueError("Opening usage must be measured, nonnegative whole numbers or blank")
    moment = _instant(now)
    week = learning_runtime.accounting_week(moment)
    with practice.locked(repo):
        if read(repo) is not None:
            if any(value is not None for value in supplied.values()):
                raise ValueError("The local meter already has an opening record")
            return
        legacy = learning_runtime.legacy_usage(repo, week, strict=True)
        practice.write_json(_path(repo), _new_ledger(week, legacy, supplied, moment))


def reserve(repo: Path, run_id: str, max_tokens: int, *, user_job_active: bool | None,
            now: datetime | None = None) -> dict:
    from . import learning_runtime

    if not _run_id(run_id) or not _count(max_tokens) or max_tokens == 0:
        raise ValueError("A Learning reservation needs a unique run ID and a positive token ceiling")
    moment = _instant(now)
    with practice.locked(repo):
        data = read(repo)
        if data:
            existing = next((row for row in data["runs"] if row["id"] == run_id), None)
            if existing:
                if existing["state"] == "reserved" and existing["max_tokens"] == max_tokens:
                    return {"created": False, "run": existing}
                raise ValueError("This Learning run ID already has different or finalized facts")
        receipt = learning_runtime.status(repo, user_job_active=user_job_active, now=moment)
        if not receipt["eligible"]:
            raise ValueError(" ".join(receipt["reasons"]))
        if data and receipt["week_start"] < data["opening"]["week_start"]:
            raise ValueError("The accounting clock predates the opening ledger")
        if max_tokens > receipt["settings"]["weekly_token_limit"] - receipt["usage"]["tokens"]:
            raise ValueError("The worst-case token reservation exceeds the remaining weekly budget")
        if data is None:
            legacy = learning_runtime.legacy_usage(repo, receipt["week_start"], strict=True)
            if legacy != receipt["usage"]:
                raise ValueError("The opening measured usage changed before reservation. Retry using the current figures.")
            data = _new_ledger(receipt["week_start"], legacy, {}, moment)
        run = {"id": run_id, "week_start": receipt["week_start"], "reserved_at": moment.isoformat(),
               "max_tokens": max_tokens, "state": "reserved", "tokens": None, "finished_at": None}
        data["runs"].append(run)
        practice.write_json(_path(repo), data)
    return {"created": True, "run": run}


def reconcile(repo: Path, run_id: str, state: str, actual_tokens: int | None,
              *, now: datetime | None = None) -> dict:
    if not _run_id(run_id) or state not in TERMINAL or (actual_tokens is not None and not _count(actual_tokens)):
        raise ValueError("Record a completed, failed or interrupted outcome and measured tokens when available")
    moment = _instant(now)
    with practice.locked(repo):
        data = read(repo)
        row = next((row for row in data["runs"] if row["id"] == run_id), None) if data else None
        if row is None:
            raise ValueError("The Learning reservation was not found")
        reserved_at = datetime.fromisoformat(row["reserved_at"])
        if moment < reserved_at:
            raise ValueError("A Learning run cannot finish before its reservation")
        if row["state"] == "reserved":
            row.update(state=state, tokens=actual_tokens, finished_at=moment.isoformat())
        elif row["state"] != state or (row["tokens"] is not None and row["tokens"] != actual_tokens):
            raise ValueError("This Learning run already has different finalized facts")
        elif row["tokens"] is None:
            row["tokens"] = actual_tokens
        practice.write_json(_path(repo), data)
        return row
