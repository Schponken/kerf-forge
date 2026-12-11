"""Learning commands use the configured repository."""
import json
from pathlib import Path

from kerf import cli


def test_scorecards_command_reads_configured_repo(monkeypatch, tmp_path, capsys):
    from kerf import scorecards
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(scorecards, "read", lambda repo: calls.append(repo) or {"lessons": []})
    assert cli.main(["learn", "scorecards"]) == 0
    assert json.loads(capsys.readouterr().out) == {"lessons": []}
    assert calls == [tmp_path]


def test_new_project_receives_stage_marker(monkeypatch, tmp_path):
    from kerf import stages
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    assert cli.main(["new", "learning_clip", "A clip"]) == 0
    assert (tmp_path / "projects/learning_clip/stage_gates.json").is_file()


def test_unknown_stage_project_explains_recovery(capsys):
    assert cli.main(["learn", "stages", "missing_learning_project"]) == 1
    assert "kerf status" in capsys.readouterr().out


def test_pick_records_only_a_local_suggestion(monkeypatch, tmp_path, capsys):
    from kerf import practice, studio
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(studio, "PROJECTS", tmp_path / "projects")
    ideas = tmp_path / "learning/ideas.json"
    ideas.parent.mkdir()
    ideas.write_bytes((Path(practice.__file__).resolve().parents[1] / "learning/ideas.json").read_bytes())
    practice_project = tmp_path / "practice/specimen/project.yaml"
    practice_project.parent.mkdir(parents=True)
    practice_project.write_text("name: specimen\n")

    assert cli.main(["learn", "pick"]) == 0
    pick = json.loads(capsys.readouterr().out)
    assert pick["pick_number"] == 1
    assert pick["idea"]["mode"] == "new"
    assert json.loads((tmp_path / "practice/picks.json").read_text()) == [pick["idea"]]
    assert not (tmp_path / "projects").exists()
    assert cli.projects() == []
    assert studio.project_names() == []
    assert practice_project.read_text() == "name: specimen\n"
