"""Exercise the off-by-default Studio gate pilot through actual entry points."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from kerf import project, stages, studio


@pytest.fixture
def studio_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(studio, "ROOT", tmp_path)
    monkeypatch.setattr(studio, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(studio, "JOBS", {})
    monkeypatch.setattr(studio, "QUOTES", tmp_path / ".cache/studio/quotes")
    monkeypatch.setattr(studio, "guard_claimed", lambda *_: None)
    monkeypatch.setattr(studio, "claude_ready", lambda: {"ok": True})
    monkeypatch.delenv("KERF_STUDIO_EARLY_GATES", raising=False)
    return tmp_path


def test_normal_new_design_delegates_without_creating_a_scaffold(studio_repo, monkeypatch):
    calls = []
    monkeypatch.setattr(studio, "agent_job", lambda *args, **kwargs: calls.append((args, kwargs)) or SimpleNamespace())
    assert not studio.early_stage_pilot()
    with pytest.raises(ValueError, match="pilot is disabled"):
        studio.new_design("A Bench Bracket", "A small holder", pilot=True)
    assert calls == []
    studio.new_design("A Bench Bracket", "A small holder")
    assert calls[0][0][:2] == ("design", "a_bench_bracket")
    assert "finished, built and reviewed project" in calls[0][0][2]
    assert not (studio_repo / "projects").exists()


@pytest.fixture
def api(studio_repo):
    with ThreadingHTTPServer(("127.0.0.1", 0), studio.Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        base = f"http://127.0.0.1:{server.server_port}"

        def request(path, body=None):
            req = Request(base + path, json.dumps(body).encode() if body is not None else None,
                          headers={"Content-Type": "application/json"})
            try:
                with urlopen(req, timeout=2) as response:
                    return response.status, json.load(response)
            except HTTPError as exc:
                return exc.code, json.load(exc)

        request.url = base
        try:
            yield request
        finally:
            server.shutdown()
            worker.join()


def test_studio_pilot_creates_raw_and_accepted_option_briefs(studio_repo, api, monkeypatch):
    monkeypatch.setenv("KERF_STUDIO_EARLY_GATES", "1")
    monkeypatch.setattr(studio, "agent_job", lambda *_args, **_kwargs: pytest.fail("A pilot scaffold launched an agent"))
    monkeypatch.setattr(studio, "claude_ready", lambda: pytest.fail("A scaffold required a provider"))
    monkeypatch.setattr(studio, "brief", lambda description, intake, option=None: json.dumps([description, intake, option]))
    raw = {"name": "bench_fixture", "description": "Hold a notebook", "intake": {"budget": "20"}, "early_stage_pilot": True}
    code, created = api("/api/new", raw)
    assert code == 200 and created == {"project": "bench_fixture", "stage": "rough"}
    home = studio_repo / "projects/bench_fixture"
    assert (home / stages.MARKER).is_file() and (home / "parts").is_dir()
    assert "Hold a notebook" in (home / "DESIGN.md").read_text()
    assert not studio.early_stage_status("bench_fixture")["detail_unlocked"]

    case = {"description": "Store a book in reach", "intake": {"request_kind": "scenario", "success": "Use one hand"}}
    option = {"title": "Open shelf", "summary": "A shallow open shelf", "route": "build"}
    monkeypatch.setattr(studio, "read_quote", lambda _name: {"context": case, "options": [option]})
    quoted = {"name": "quote_fixture", "description": "", "option_index": 0, "early_stage_pilot": True}
    assert api("/api/new", quoted) == (200, {"project": "quote_fixture", "stage": "rough"})
    saved = (studio_repo / "projects/quote_fixture/DESIGN.md").read_text()
    assert all(text in saved for text in ["Store a book in reach", "Use one hand", "A shallow open shelf"])


def _project(repo: Path, name: str, *, gated: bool = True) -> Path:
    d = repo / "projects" / name
    d.mkdir(parents=True)
    (d / "project.yaml").write_text(
        "name: Test bracket\nparts: {arm: {structural: true}}\nassembly: {root: arm}\n"
        "requirements: [{id: size, check: cantilever_stress, part: arm}]\n"
    )
    if gated:
        stages.initialize(d)
    return d


def _evidence(path: Path) -> None:
    fingerprint = stages.fingerprint(project.load(str(path)))
    report = {"stage_fingerprint": fingerprint, "requirements": [{"id": "size", "ok": True, "value": 1}]}
    (path / "out").mkdir()
    (path / "out/report.json").write_text(json.dumps(report))
    (path / "rough_review.json").write_text(json.dumps({
        "stage_fingerprint": fingerprint, "stage": "rough", "independent": True,
        "reviewer": "separate-reviewer", "findings": [], "summary": "Reviewed the rough load path."
    }))


def test_studio_rough_edits_can_prepare_evidence_detail_requires_fresh_proof(studio_repo, api, monkeypatch):
    folder = _project(studio_repo, "pilot_bracket")
    calls = []
    monkeypatch.setattr(studio, "agent_job",
                        lambda *args, **kwargs: calls.append((args, kwargs)) or SimpleNamespace(id="test-job"))
    request = {"project": "pilot_bracket", "request": "Prepare the bracket", "early_phase": "detail"}
    code, blocked = api("/api/edit", request)
    assert code == 400 and "strength-sizing" in blocked["error"]
    assert calls == []

    assert api("/api/edit", {**request, "early_phase": "rough"}) == (200, {"job": "test-job"})
    assert calls[-1][1]["env"]["KERF_STUDIO_EARLY_PHASE"] == "rough"
    assert "rough-stage work" in calls[-1][0][2]
    _evidence(folder)
    assert api("/api/edit", request) == (200, {"job": "test-job"})
    assert "kerf build" in calls[-1][0][2]
    assert calls[-1][1]["env"]["KERF_STUDIO_EARLY_PHASE"] == "detail"

    (folder / "layout.py").write_text("# changed geometry inputs")
    code, blocked = api("/api/edit", request)
    assert code == 400 and "current evidence" in blocked["error"]
    assert len(calls) == 2


def test_launch_guard_catches_detail_restarts_and_keeps_legacy_jobs(studio_repo, monkeypatch):
    draft = _project(studio_repo, "draft_bracket")
    _project(studio_repo, "legacy_bracket", gated=False)
    spawned = []
    monkeypatch.setattr(studio.agent, "who_runs", lambda _cmd: "codex")
    monkeypatch.setattr(studio, "Job", lambda *a, **kw: spawned.append((a, kw)) or SimpleNamespace(id="job"))

    with pytest.raises(ValueError, match="current evidence"):
        studio.start_job("edit", "draft_bracket", ["codex"], "Paused edit", env={"KERF_STUDIO_JOB": "draft_bracket"})
    assert spawned == []
    (draft / stages.MARKER).unlink()
    with pytest.raises(ValueError, match="enrollment is missing"):
        studio.start_job("edit", "draft_bracket", ["codex"], "Paused edit",
                         env={"KERF_STUDIO_JOB": "draft_bracket", "KERF_STUDIO_EARLY_PHASE": "detail"})
    assert spawned == []
    studio.start_job("edit", "legacy_bracket", ["codex"], "Resumed legacy edit")
    assert len(spawned) == 1


def test_duplicate_route_freshly_enrolls_copy_with_no_rough_approval(studio_repo, api, monkeypatch):
    folder = _project(studio_repo, "old_bracket")
    _evidence(folder)
    monkeypatch.setattr(studio, "agent_job", lambda *_args, **_kwargs: pytest.fail("Copied approval permitted detail work"))
    code, result = api("/api/duplicate", {"project": "old_bracket", "name": "new_bracket", "change": "Refine it"})
    assert code == 200 and "Prepare its early evidence" in result["notice"]
    copied = studio_repo / "projects/new_bracket"
    assert (folder / stages.MARKER).is_file() and (folder / "rough_review.json").is_file()
    assert (copied / stages.MARKER).is_file()
    assert not (copied / "rough_review.json").exists()
    assert not studio.early_stage_status("new_bracket")["detail_unlocked"]
    _project(studio_repo, "legacy_bracket", gated=False)
    assert api("/api/duplicate", {"project": "legacy_bracket", "name": "Legacy Copy"}) == (200, {"name": "legacy_copy"})
    assert not (studio_repo / "projects/legacy_copy" / stages.MARKER).exists()


@pytest.mark.browser
def test_browser_pilot_creates_project_then_offers_rough_work(studio_repo, api, tmp_path, monkeypatch):
    import subprocess

    monkeypatch.setenv("KERF_STUDIO_EARLY_GATES", "1")
    monkeypatch.setattr(studio, "claude_ready", lambda: {"ok": False, "code": "missing", "why": "Fixture has no agent"})
    monkeypatch.setattr(studio, "_live_thread", lambda: None)
    monkeypatch.setattr(studio, "_worked_on", lambda _name: False)
    monkeypatch.setattr(studio, "agent_job", lambda *_a, **_k: pytest.fail("Pilot scaffold launched an agent"))
    selector = Path(__file__).with_name("browser.mjs")
    script = tmp_path / "pilot.mjs"
    script.write_text('''
import {browser as openBrowser} from BROWSER;
import assert from "node:assert/strict";
const browser = await openBrowser();
try {
  for(const [width,colorScheme] of [[1440,"dark"],[390,"light"]]){
    const page=await browser.newPage({viewport:{width,height:900},colorScheme}), errors=[];
    page.on("pageerror",e=>errors.push(e.message));
    const loaded=page.waitForResponse(r=>new URL(r.url()).pathname==="/api/projects");
    await page.goto(BASE);
    await loaded;
    await page.getByRole("button",{name:"New design",exact:false}).first().click();
    await page.locator("#ndesc").fill("A tabletop notebook holder for practice");
    await page.getByText("Build preferences",{exact:false}).first().click();
    await page.locator("#nname").fill("pilot_holder_"+width);
    await page.getByRole("checkbox",{name:"Start with a rough project (pilot)"}).check();
    await page.getByRole("button",{name:"Create rough project from this brief"}).click();
    await page.getByRole("heading",{name:"Pilot Holder "+width}).waitFor();
    assert.equal(await page.getByRole("button",{name:"Build kit",exact:true}).count(),0);
    await page.getByRole("button",{name:"Prepare early evidence",exact:true}).click();
    const modal=page.locator("#modalbox");
    await modal.getByText("Choose a declared item as the rough assembly root before detail work.").waitFor();
    assert.equal(await modal.locator("#edstage").inputValue(),"rough");
    assert.equal(await modal.locator('option[value="detail"]').isDisabled(),true);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    assert.deepEqual(errors,[]);
    await page.evaluate(()=>document.getAnimations().forEach(animation=>animation.finish()));
    await page.screenshot({path:CAPTURE+"/early-gates-"+width+".png"});
    await page.close();
  }
} finally {await browser.close();}
'''.replace("BROWSER", json.dumps(str(selector))).replace("BASE", json.dumps(api.url))
        .replace("CAPTURE", json.dumps(str(tmp_path))))
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr


def test_resumed_detail_jobs_recheck_enrollment_after_a_pause(studio_repo, monkeypatch):
    folder = _project(studio_repo, "paused_pilot")
    _evidence(folder)
    (folder / stages.MARKER).unlink()
    old = SimpleNamespace(kind="edit", project="paused_pilot", label="Detail work", state="paused",
                          session="placeholder", resumed_by=None, agent="codex",
                          env={"KERF_STUDIO_EARLY_PHASE": "detail"})
    studio.JOBS["old"] = old
    monkeypatch.setattr(studio.agent, "command", lambda *_a, **_k: ["codex"])
    monkeypatch.setattr(studio, "Job", lambda *_a, **_k: pytest.fail("A stale detail job was resumed"))
    with pytest.raises(ValueError, match="enrollment is missing"):
        studio.resume_job("old")
    assert old.resumed_by is None


def test_failed_check_does_not_autofix_pending_early_evidence(studio_repo, monkeypatch):
    folder = _project(studio_repo, "locked_pilot")
    (folder / "out").mkdir()
    (folder / "out/report.json").write_text(json.dumps({
        "ok": False, "problems": ["Mismatched layout"], "fingerprint": "example"
    }))
    monkeypatch.setattr(studio, "budget_stop", lambda: "")
    monkeypatch.setattr(studio, "settings", lambda: {"autofix": True})
    monkeypatch.setattr(studio, "pick_agent", lambda: "codex")
    monkeypatch.setattr(studio, "fix_job", lambda *_a, **_k: pytest.fail("Auto-fix started while early evidence was missing"))
    assert studio.auto_fix(SimpleNamespace(project="locked_pilot", state="failed", kind="check")) is None
