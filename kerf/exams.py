"""Grade supplied exam results entirely within an explicitly selected private directory."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from .sources import inside


HISTORY = ".kerf-exam-scores.sqlite3"
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
SCHEMA = """CREATE TABLE IF NOT EXISTS attempts (
    id TEXT PRIMARY KEY, revision TEXT NOT NULL, rubric TEXT NOT NULL,
    submission TEXT NOT NULL, completed_at TEXT NOT NULL, matched INTEGER NOT NULL,
    total INTEGER NOT NULL
)"""


def _private_directory(repo: Path, path: str) -> Path:
    directory = Path(path).expanduser().resolve()
    repo = repo.resolve()
    if directory.is_relative_to(repo) or repo.is_relative_to(directory):
        raise ValueError("Choose a private exam checkout separate from the Kerf repository")
    if not directory.is_dir():
        raise ValueError("The private exam directory was not found")
    return directory


def _unique_fields(pairs: list[tuple]) -> dict:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Exam JSON contains duplicate fields")
    return values


def _read_object(path: Path) -> dict:
    if not path.is_file():
        raise ValueError("The requested exam file is missing or not a regular file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    except ValueError as exc:
        raise ValueError("The requested exam file is not valid JSON with unique fields") from exc
    if not isinstance(value, dict):
        raise ValueError("Exam JSON must contain an object")
    return value


def _identifier(value: object) -> bool:
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def _fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _timestamp(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Completion time must be an ISO 8601 timestamp with a time zone")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise ValueError("Completion time must be an ISO 8601 timestamp with a time zone")


def _history(db) -> list[sqlite3.Row]:
    db.row_factory = sqlite3.Row
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attempts'").fetchone():
        return []
    return list(db.execute("SELECT * FROM attempts ORDER BY completed_at, id"))


def _report(history: list, revision: str, rubric: str, interval: timedelta, now: datetime) -> dict:
    if any(row["revision"] == revision and row["rubric"] != rubric for row in history):
        raise ValueError("The rubric changed. Assign a new exam revision before using it")
    comparable = [{"completed_at": row["completed_at"], "matched": row["matched"], "total": row["total"]}
                  for row in history if row["rubric"] == rubric]
    try:
        due_at = _timestamp(comparable[-1]["completed_at"]) + interval if comparable else None
    except OverflowError as exc:
        raise ValueError("The exam interval puts the next due date outside the calendar") from exc
    return {"status": "ready", "due": due_at is None or now >= due_at,
            "next_due_at": due_at.isoformat() if due_at else None, "scores": comparable}


def exam(repo: Path, private_set: str | None, submission: str | None = None,
         *, now: datetime | None = None) -> dict:
    if private_set is None:
        if submission is not None:
            raise ValueError("Choose the separate private exam directory with --private-set")
        return {"status": "setup_required",
                "message": "The owner needs to supply the private kerf-exam checkout with --private-set."}

    now = now if now is not None else datetime.now(timezone.utc)
    directory = _private_directory(repo, private_set)
    manifest = _read_object(inside(directory, "exam.json"))
    revision, expected, days = (manifest.get(key) for key in ("revision", "expected", "interval_days"))
    if (not _identifier(revision) or not isinstance(expected, dict) or not expected
            or not all(_identifier(key) and type(value) is bool for key, value in expected.items())
            or type(days) is not int or days <= 0):
        raise ValueError("exam.json needs a revision, a positive interval in days, and named Boolean expectations")

    rubric = _fingerprint({"revision": revision, "expected": expected})
    try:
        interval = timedelta(days=days)
        now + interval
    except OverflowError as exc:
        raise ValueError("The exam interval puts the next due date outside the calendar") from exc
    path = inside(directory, HISTORY)
    if path.exists() and not path.is_file():
        raise ValueError("The private exam score history must be a regular file")
    if submission is None:
        if not path.exists():
            return _report([], revision, rubric, interval, now)
        try:
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
                return _report(_history(db), revision, rubric, interval, now)
        except sqlite3.DatabaseError as exc:
            raise ValueError("Could not read the private exam score history") from exc

    entry = _read_object(inside(directory, submission))
    attempt, results = entry.get("attempt_id"), entry.get("results")
    if entry.get("revision") != revision:
        raise ValueError("Submission is for a different exam revision")
    if not _identifier(attempt) or not isinstance(results, dict) or set(results) != set(expected):
        raise ValueError("A scored submission needs an attempt ID and results for every case in the current exam")
    if any(type(value) is not bool for value in results.values()):
        raise ValueError("Every submitted case result must be Boolean")
    completed = _timestamp(entry.get("completed_at"))
    if completed > now:
        raise ValueError("Submission completion time is in the future")
    stamp = completed.isoformat(timespec="microseconds")
    evidence = _fingerprint({"completed_at": stamp, "results": results})
    matched = sum(results[key] == value for key, value in expected.items())

    # Only a complete submission for the current rubric can create the private aggregate history.
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)

    try:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(SCHEMA)
            history = _history(db)
            _report(history, revision, rubric, interval, now)
            existing = next((row for row in history if row["id"] == attempt), None)
            if existing and (existing["rubric"] != rubric or existing["submission"] != evidence):
                raise ValueError("This attempt ID already records different evidence")
            if not existing:
                db.execute("INSERT INTO attempts VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (attempt, revision, rubric, evidence, stamp, matched, len(expected)))
            result = _report(_history(db), revision, rubric, interval, now)
    except sqlite3.DatabaseError as exc:
        raise ValueError("Could not update the private exam score history") from exc
    return {**result, "status": "graded", "score": {"matched": matched, "total": len(expected)}}
