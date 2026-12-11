"""Local eligibility controls for a future, separately authorized Learning runner."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from . import learning_ledger, practice, sources


CONFIG = "learning-runtime.json"
METERING = "learning-usage.json"
EASTERN = ZoneInfo("America/New_York")
DEFAULT = {"enabled": False, "weekly_run_limit": None, "weekly_token_limit": None}
MAX_SAFE_INTEGER = learning_ledger.MAX_SAFE_INTEGER  # Settings round-trip through Studio's JavaScript numbers.


def _path(repo: Path, name: str) -> Path:
    return sources.inside(repo, f"practice/{name}")


def _load(repo: Path, name: str) -> dict | None:
    try:
        data = json.loads(_path(repo, name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise ValueError(f"{name} must contain a JSON object")
    return data


def _settings(data: dict) -> dict:
    if not isinstance(data, dict) or data.keys() != DEFAULT.keys() or type(data["enabled"]) is not bool:
        raise ValueError("Provide the Learning switch and both weekly limit fields")
    for key in ("weekly_run_limit", "weekly_token_limit"):
        value = data[key]
        if value is not None and (type(value) is not int or not 1 <= value <= MAX_SAFE_INTEGER):
            raise ValueError("Weekly run and token limits must be positive whole numbers or blank")
    return data


def save(repo: Path, data: dict) -> None:
    clean = _settings(data)
    with practice.locked(repo):
        practice.write_json(_path(repo, CONFIG), clean)


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= MAX_SAFE_INTEGER else None


def legacy_usage(repo: Path, week_start: str, *, strict: bool = False) -> dict:
    fields = ("runs_started", "tokens")
    try:
        receipt = _load(repo, METERING)
        if strict and receipt is not None and (
            not learning_ledger.valid_week(receipt.get("week_start"))
            or any(receipt.get(key) is not None and _count(receipt[key]) is None for key in fields)
        ):
            raise ValueError("Existing measured usage is invalid and must be recovered before starting the meter")
    except (OSError, ValueError):
        if strict:
            raise
        receipt = None
    if receipt is None or receipt.get("week_start") != week_start:
        return dict.fromkeys(fields)
    return {key: _count(receipt.get(key)) for key in fields}


def accounting_week(now: datetime) -> str:
    local_day = now.astimezone(EASTERN).date()
    return (local_day - timedelta(days=local_day.weekday())).isoformat()


def status(repo: Path, *, user_job_active: bool | None = None, now: datetime | None = None) -> dict:
    saved = _load(repo, CONFIG)
    settings = _settings(saved) if saved is not None else DEFAULT.copy()
    local = (now if now is not None else datetime.now(timezone.utc)).astimezone(EASTERN)
    week_start = accounting_week(local)
    overnight = 1 <= local.hour < 7
    metering = learning_ledger.summary(learning_ledger.read(repo), week_start, legacy_usage(repo, week_start))
    usage = metering["usage"]
    reasons = []

    if not settings["enabled"]:
        reasons.append("Overnight practice is off.")
    else:
        if user_job_active is True:
            reasons.append("A Studio job has priority.")
        elif user_job_active is None:
            reasons.append("Studio job activity is unknown here.")
        if metering["active"] is not None:
            reasons.append("A Learning attempt already holds the local reservation.")
        if metering["overrun_count"]:
            reasons.append("A Learning attempt exceeded its reserved token ceiling this week.")
        if not overnight:
            reasons.append("The window opens at 1:00 a.m. Eastern time and closes at 7:00 a.m.")
        if settings["weekly_run_limit"] is None or settings["weekly_token_limit"] is None:
            reasons.append("Set both weekly limits.")
        if usage["runs_started"] is None or usage["tokens"] is None:
            reasons.append("Current-week measured usage is incomplete.")
        for key, limit, label in (("runs_started", "weekly_run_limit", "run"),
                                  ("tokens", "weekly_token_limit", "token")):
            if usage[key] is not None and settings[limit] is not None and usage[key] >= settings[limit]:
                reasons.append(f"The weekly {label} limit has been reached.")

    return {"settings": settings, "usage": usage, "week_start": week_start, "inside_window": overnight,
            "user_job_active": user_job_active, "eligible": not reasons, "reasons": reasons,
            "runner_ready": False, "metering": metering}
