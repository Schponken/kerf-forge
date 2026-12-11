"""Keep manual practice versions isolated until Studio publishes a selected copy."""
import hashlib
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

import yaml

from . import practice, sources, stages


WORKSPACE = ".workspace.json"
PROVENANCE = "practice_origin.json"
NAME = re.compile(r"[a-z][a-z0-9_]{1,40}")
EVIDENCE = {PROVENANCE, stages.MARKER, "rough_review.json", "report.json", "verify.json"}


def _idea(repo: Path, number: int) -> dict:
    history = practice.read_history(repo)
    if type(number) is not int or not 1 <= number <= len(history):
        raise ValueError("Choose a recorded practice pick number")
    return history[number - 1]


def _design_files(source: Path) -> dict[str, Path]:
    files = sources.design_files(source)
    if any(Path(name).name.lower() in EVIDENCE for name in files):
        raise ValueError("Evidence files cannot be declared as design sources")
    return files


def _copy_sources(source: Path, target: Path) -> dict[str, Path]:
    files = _design_files(source)
    copied = {}
    for name, path in files.items():
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
        copied[name] = dest
    return copied


def _digest(files: dict[str, Path]) -> str:
    hashes = {}
    for name, path in files.items():
        with path.open("rb") as handle:
            hashes[name] = hashlib.file_digest(handle, "sha256").hexdigest()
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def _describe(number: int, idea: dict, *, accepted: str | None = None) -> dict:
    return {"pick_number": number, "idea": idea, "path": f"practice/workspaces/pick-{number}",
            "accepted": accepted}


def _workspace_id(path: Path) -> str:
    data = json.loads(sources.inside(path, WORKSPACE).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"]:
        raise ValueError("Practice workspace metadata is invalid")
    return data["id"]


def _accepted_projects(projects: Path) -> dict[str, str]:
    accepted = {}
    for path in projects.glob(f"*/{PROVENANCE}"):
        if path.is_symlink() or path.parent.is_symlink() or not (path.parent / "project.yaml").is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("workspace"), str):
                accepted[data["workspace"]] = path.parent.name
        except (OSError, ValueError):
            continue
    return accepted


def workspaces(repo: Path) -> list[dict]:
    history = practice.read_history(repo)
    base = sources.inside(repo, "practice/workspaces")
    accepted = _accepted_projects(sources.inside(repo, "projects"))
    rows = []
    for number, idea in enumerate(history, start=1):
        path = sources.inside(base, f"pick-{number}")
        if not path.is_dir():
            continue
        row = _describe(number, idea)
        try:
            row["accepted"] = accepted.get(_workspace_id(path))
            if not row["accepted"]:
                row["digest"] = _digest(_design_files(path))
        except (OSError, ValueError) as exc:
            row["error"] = str(exc)
        rows.append(row)
    return rows


def start(repo: Path, number: int) -> dict:
    with practice.locked(repo):
        idea = _idea(repo, number)
        result = _describe(number, idea)
        target = sources.inside(repo, result["path"])
        if target.is_dir():
            return result
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".starting-", dir=target.parent) as temp:
            staged = Path(temp) / "design"
            if idea["mode"] == "revisit":
                name = idea.get("project")
                if not isinstance(name, str) or not NAME.fullmatch(name):
                    raise ValueError("A revisit needs a valid source project name")
                _copy_sources(sources.inside(repo, f"projects/{name}"), staged)
                stages.initialize(staged)
            else:
                sources.write_starter(staged, f"Practice idea {number} ({idea['id']})")
            (staged / "PRACTICE.md").write_text(
                f"# Practice idea {number}\n\n{idea['prompt']}\n\nSource: {idea['source']}\n", encoding="utf-8")
            (staged / WORKSPACE).write_text(json.dumps({"id": uuid4().hex}) + "\n", encoding="utf-8")
            staged.rename(target)
    return result


def accept(repo: Path, number: int, name: str, digest: str) -> dict:
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("Choose a new name with 2–41 lowercase letters, numbers or underscores, starting with a letter")
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Refresh the workspace before publishing it")
    with practice.locked(repo):
        idea = _idea(repo, number)
        source = sources.inside(repo, _describe(number, idea)["path"])
        if not source.is_dir():
            raise ValueError("Start this practice workspace before accepting it")
        projects = sources.inside(repo, "projects")
        target = sources.inside(projects, name)
        workspace = _workspace_id(source)
        existing = _accepted_projects(projects).get(workspace)
        if existing:
            if existing == name:
                return _describe(number, idea, accepted=name)
            raise ValueError(f"Practice workspace was already accepted as {existing}")
        if target.exists():
            raise ValueError(f"projects/{name} already exists")
        with TemporaryDirectory(prefix=".accepting-", dir=source.parent) as temp:
            staged = Path(temp) / "design"
            copied = _copy_sources(source, staged)
            if _digest(copied) != digest:
                raise ValueError("This workspace changed. Refresh Learning and review the new version.")
            contract = copied["project.yaml"]
            text = contract.read_text(encoding="utf-8")
            data = yaml.safe_load(text)
            if not isinstance(data.get("name"), str) or not isinstance(data.get("assembly"), dict):
                raise ValueError("The practice contract needs a name and an assembly")
            title = name.replace("_", " ").title()
            contract.write_text(sources.with_project_name(text, title), encoding="utf-8")
            stages.initialize(staged)
            (staged / PROVENANCE).write_text(
                json.dumps({"workspace": workspace, "pick_number": number, "idea_id": idea["id"],
                            "source_project": idea.get("project"), "accepted_digest": digest},
                           indent=2) + "\n", encoding="utf-8")
            projects.mkdir(exist_ok=True)
            target.mkdir()  # Atomically reserve a name without replacing any existing directory.
            try:
                staged.rename(target)
            except OSError:
                if target.is_dir() and not any(target.iterdir()):
                    target.rmdir()
                raise
        return _describe(number, idea, accepted=name)
