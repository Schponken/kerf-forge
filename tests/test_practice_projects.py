"""Practice copies are isolated, and acceptance publishes only the chosen revision."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
import yaml

from kerf import cli, practice, practice_projects, project, studio


@pytest.fixture
def repo(tmp_path, monkeypatch):
    ideas = tmp_path / "learning/ideas.json"
    ideas.parent.mkdir()
    ideas.write_bytes((Path(practice.__file__).resolve().parents[1] / "learning/ideas.json").read_bytes())
    source = tmp_path / "projects/check_shelf_bracket"
    (source / "parts").mkdir(parents=True)
    (source / "parts/widget.py").write_text("# original part\n")
    (source / "project.yaml").write_text(
        "name: Bench bracket  # Keep the note\nparts: {widget: {}}\nassembly: {root: widget}\n"
    )
    (source / "out").mkdir()
    (source / "out/report.json").write_text('{"ok": true}')
    (source / "review.json").write_text('{"verdict": "PASS"}')
    (source / "rough_review.json").write_text('{"independent": true}')
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(studio, "ROOT", tmp_path)
    monkeypatch.setattr(studio, "PROJECTS", tmp_path / "projects")
    practice.pick(tmp_path)
    assert practice.pick(tmp_path)["idea"]["project"] == source.name
    return tmp_path


def test_cli_starts_new_and_revisit_versions_in_isolation(repo, capsys):
    assert cli.main(["learn", "start", "1"]) == 0
    row = json.loads(capsys.readouterr().out)
    assert (repo / row["path"] / "project.yaml").is_file()
    assert cli.main(["learn", "start", "2"]) == 0
    candidate = repo / json.loads(capsys.readouterr().out)["path"]
    assert (candidate / "PRACTICE.md").is_file()
    assert (candidate / "parts/widget.py").read_text() == "# original part\n"
    assert not any((candidate / path).exists() for path in ["out", "review.json", "rough_review.json"])
    (candidate / "parts/widget.py").write_text("# practice change\n")
    assert practice_projects.start(repo, 2)["path"] == str(candidate.relative_to(repo))
    assert (candidate / "parts/widget.py").read_text() == "# practice change\n"
    assert (repo / "projects/check_shelf_bracket/parts/widget.py").read_text() == "# original part\n"
    assert cli.projects() == studio.project_names() == ["check_shelf_bracket"]


def test_studio_accepts_only_the_previewed_version(repo, monkeypatch):
    practice_projects.start(repo, 1)
    candidate = repo / practice_projects.start(repo, 2)["path"]
    contract = candidate / "project.yaml"
    # Acceptance and discovery must not execute derived expressions.
    monkeypatch.setattr(project, "load", lambda *_: pytest.fail("Executed project.load"))
    with ThreadingHTTPServer(("127.0.0.1", 0), studio.Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        base = f"http://127.0.0.1:{server.server_port}"

        def versions():
            with urlopen(base + "/api/practice", timeout=2) as response:
                return json.load(response)["workspaces"]

        def accept(row, name, content_type="application/json"):
            payload = {"pick_number": row["pick_number"], "name": name, "digest": row["digest"]}
            req = Request(base + "/api/practice/accept", json.dumps(payload).encode(),
                          headers={"Content-Type": content_type})
            try:
                with urlopen(req, timeout=2) as response:
                    return response.status, json.load(response)
            except HTTPError as exc:
                return exc.code, json.load(exc)

        try:
            old = versions()[1]
            edited = contract.read_text() + "derived: {sample: 'pi + 1'}\n"
            contract.write_text(edited)
            assert accept(old, "bracket_trial")[0] == 400
            assert studio.project_names() == ["check_shelf_bracket"]
            row = versions()[1]
            assert row["digest"] != old["digest"]
            assert accept(row, "check_shelf_bracket")[0] == 400
            assert accept(row, "bracket_trial", "text/plain")[0] == 400
            assert accept(row, "bracket_trial")[0] == 200
            assert accept(row, "bracket_trial")[0] == 200
            assert accept(row, "other_trial")[0] == 400
            assert [r["accepted"] for r in versions()] == [None, "bracket_trial"]
        finally:
            server.shutdown()
            worker.join()

    new = repo / "projects/bracket_trial"
    text = (new / "project.yaml").read_text()
    assert yaml.safe_load(text)["name"] == "Bracket Trial"
    assert "# Keep the note" in text
    assert "pi + 1" in text
    assert (new / "stage_gates.json").is_file()
    assert not any((new / file).exists() for file in ["out", "rough_review.json", "review.json"])
    assert contract.read_text() == edited
    assert (repo / "projects/check_shelf_bracket/review.json").is_file()


def test_workspace_rejects_symbolic_links_and_keeps_pending_copy(repo, tmp_path):
    candidate = repo / practice_projects.start(repo, 2)["path"]
    row = practice_projects.workspaces(repo)[0]
    outside = tmp_path / "outside.py"
    outside.write_text("private source\n")
    (candidate / "parts/widget.py").unlink()
    (candidate / "parts/widget.py").symlink_to(outside)
    with pytest.raises(ValueError, match="symbolic"):
        practice_projects.accept(repo, 2, "bracket_trial", row["digest"])
    assert not (repo / "projects/bracket_trial").exists()
    assert (candidate / "parts/widget.py").is_symlink()
    assert outside.read_text() == "private source\n"


def test_declared_evidence_cannot_be_copied(repo):
    source = repo / "projects/check_shelf_bracket"
    contract = source / "project.yaml"
    contract.write_text(contract.read_text() + "source_files: [rough_review.json]\n")
    with pytest.raises(ValueError, match="Evidence files"):
        practice_projects.start(repo, 2)
    assert not (repo / "practice/workspaces/pick-2").exists()
