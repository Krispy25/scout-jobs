"""The optional Claude connection: mcp_tools.py and the real MCP server over stdio."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from jobhunt import pipeline, render
from jobhunt.mcp_tools import ScoutTools
from test_jobhunt import PROFILE, RESUME, mock_client

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def tools(tmp_path, monkeypatch):
    monkeypatch.setattr(render, "tectonic_path", lambda: None)  # no PDF build in tests
    (tmp_path / "resume.txt").write_text(RESUME)
    cfg = {"sources": {"greenhouse": ["acme"], "lever": ["globex"], "ashby": ["initech"]},
           "profile": PROFILE, "scoring": {"embeddings": "tfidf"}, "deep": {}, "tailor": {"reword": False},
           "resume": str(tmp_path / "resume.txt"), "database": str(tmp_path / "jobs.db"),
           "output": str(tmp_path / "applications")}
    t = ScoutTools(cfg, client=mock_client())
    t.refresh_jobs()
    return t


def test_refresh_search_and_get(tools):
    jobs = tools.search_jobs(limit=10)
    assert len(jobs) == 3 and jobs[0]["fast_score"] >= jobs[-1]["fast_score"]
    assert [j["title"] for j in tools.search_jobs(text="analyst")] == ["Data Analyst"]
    job = tools.get_job(jobs[0]["id"])
    assert job["description"] and job["review"] is None and job["application"] is None
    assert job["open_in_scout"].startswith("http://localhost:8765/job/")
    with pytest.raises(ValueError):
        tools.get_job("nope")
    with pytest.raises(ValueError):
        tools.search_jobs(status="maybe")


def test_profile_has_bullet_ids(tools):
    prof = tools.get_profile()
    assert prof["bullets_by_id"] and all(k.startswith("b") for k in prof["bullets_by_id"])
    assert "Python" in prof["resume_text"] and prof["level"] == "entry"


def test_claude_review_ranks_and_status_hides(tools):
    first = tools.search_jobs()[0]["id"]
    tools.save_review(first, 12, "Poor fit", [], ["dbt"], [])
    top = tools.search_jobs()
    assert top[-1]["id"] == first and top[-1]["review_score"] == 12  # the review sets its place
    last = tools.search_jobs()[-1]["id"]
    tools.save_review(last, 97, "Strong fit", ["SQL"], ["dbt"], ["Tableau work"])
    assert tools.get_job(last)["review"]["model"] == "claude"
    with pytest.raises(ValueError):
        tools.save_review(last, 140, "x")
    tools.set_job_status(last, "hidden")
    assert last not in [j["id"] for j in tools.search_jobs()]
    assert last in [j["id"] for j in tools.search_jobs(status="hidden")]


def test_tailor_with_claude_rewrites_blocks_invented(tools):
    job_id = tools.search_jobs(text="analyst")[0]["id"]
    bullets = tools.get_profile()["bullets_by_id"]
    bid, text = next(iter(bullets.items()))
    other = list(bullets)[1]
    out = tools.tailor_resume(job_id, {
        bid: text.rstrip(".") + ", for the analytics team",          # safe reword
        other: bullets[other] + " using Kubernetes across 40 teams",  # invents a skill and a number
    })
    assert out["changes_applied"] >= 1 and out["pdf"] is None
    blocked = {b["where"]: b["why"] for b in out["blocked_rewrites"]}
    assert f"bullet {other}" in blocked
    folder = Path(out["folder"])
    assert "Reworded by Claude" in (folder / "changes.md").read_text()
    assert ", for the analytics team" in (folder / "resume.tex").read_text()
    assert tools.get_job(job_id)["application"]["state"] == "tailored"


def test_brain_claude_skips_local_review(tools):
    done, problem = pipeline.deep(tools.conn, {**tools.cfg, "brain": "claude"}, RESUME, ollama=None)
    assert done == 0 and "Claude" in problem


def test_mcp_server_over_stdio(tools, tmp_path):
    """Start the real server the way Claude does and talk JSON-RPC to it."""
    pytest.importorskip("mcp")
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(tools.cfg))
    proc = subprocess.Popen(
        [sys.executable, "-m", "jobhunt.mcp_server", "--config", str(cfg_path)],
        cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )

    def send(msg):
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()

    def recv(want_id):
        while True:
            line = proc.stdout.readline()
            assert line, proc.stderr.read()
            msg = json.loads(line)
            if msg.get("id") == want_id:
                return msg

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"}}})
        init = recv(1)["result"]
        assert init["serverInfo"]["name"] == "scout" and "Scout" in init.get("instructions", "")
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in recv(2)["result"]["tools"]}
        assert names == {"refresh_jobs", "search_jobs", "get_job", "get_profile", "save_review",
                         "set_job_status", "tailor_resume", "start_application", "answer_fields",
                         "submit_application", "close_application", "list_applications",
                         "daily_summary", "learning_progress", "get_settings", "update_settings", "list_resumes", "use_resume",
                         "list_approvals", "answer_approval", "application_log",
                         "find_contacts", "find_people_free", "get_person_email", "draft_outreach"}
        send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
              "params": {"name": "search_jobs", "arguments": {"limit": 2}}})
        res = recv(3)["result"]
        assert not res.get("isError") and "Data Scientist I" in json.dumps(res)
        send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
              "params": {"name": "get_job", "arguments": {"job_id": "nope"}}})
        assert recv(4)["result"].get("isError") is True
    finally:
        proc.stdin.close()
        proc.terminate()
        proc.wait(timeout=5)


def test_claude_setup_prints_working_settings(capsys, tmp_path):
    from jobhunt import cli
    assert cli.main(["-c", str(tmp_path / "config.yaml"), "claude-setup"]) == 0
    out = capsys.readouterr().out
    snippet = json.loads(out[out.index("{"): out.index("\nClaude Code")])
    scout = snippet["mcpServers"]["scout"]
    assert scout["args"][:2] == ["-m", "jobhunt.mcp_server"] and scout["env"]["PYTHONPATH"] == str(ROOT)
    assert "claude mcp add scout" in out


# ---------- applying from Claude (real headless browser) ----------

FIX = Path(__file__).parent / "fixtures"


def _browser_or_skip():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            try:
                p.chromium.launch(args=["--no-sandbox"]).close()
            except Exception:
                p.chromium.launch(channel="chrome", args=["--no-sandbox"]).close()
    except Exception as e:
        pytest.skip(f"no browser available: {e}")


def _tools_for_form(tmp_path, form: str, applicant: dict):
    from jobhunt import db
    from jobhunt.models import Job
    (tmp_path / "resume.txt").write_text(RESUME)
    cfg = {"resume": str(tmp_path / "resume.txt"), "database": str(tmp_path / "jobs.db"), "profile": {},
           "applicant": applicant, "deep": {}, "tailor": {}, "brain": "claude",
           "apply": {"browser": "none", "profile_dir": str(tmp_path / "browser")}}
    url = (FIX / form).as_uri()
    t = ScoutTools(cfg)
    db.upsert_jobs(t.conn, [Job("greenhouse", "acme", "7", "Data Analyst", "Chicago", url, url, "SQL")])
    return t, "greenhouse:acme:7"


def test_apply_from_claude_needs_user_answers_and_a_yes(tmp_path):
    _browser_or_skip()
    t, jid = _tools_for_form(tmp_path, "greenhouse_form.html",
                             {"first_name": "Alex", "last_name": "Rivera", "email": "alex@example.com"})
    view = t.start_application(jid, show_browser=False)
    try:
        by = {f["label"]: f for f in view["fields"]}
        assert by["First Name"]["status"] == "filled" and by["First Name"]["value"] == "Alex"
        assert by["Gender"]["value"] == "I don't wish to answer"           # EEO: declined by default
        must = {view["fields"][n]["label"]: n for n in view["blocking_submit"]}
        assert set(must) == {"Are you legally authorized to work in the United States?",
                             "Will you now or in the future require sponsorship for employment visa status?",
                             "Why do you want to work at Acme?", "I certify that the information above is true"}
        assert "Phone" not in must                                        # optional: may stay empty
        with pytest.raises(ValueError, match="clear yes"):
            t.submit_application(jid)
        with pytest.raises(ValueError, match="still need"):
            t.submit_application(jid, user_confirmed=True)
        after = t.answer_fields(jid, {
            str(must["Are you legally authorized to work in the United States?"]): "Yes",
            str(must["Will you now or in the future require sponsorship for employment visa status?"]): "No",
            str(must["Why do you want to work at Acme?"]): "Your pricing team's work.",
            str(must["I certify that the information above is true"]): "yes",
        })
        assert after["blocking_submit"] == []
        by = {f["label"]: f for f in after["fields"]}
        assert by["Why do you want to work at Acme?"]["filled_from"] == "user"
        with pytest.raises(ValueError):
            t.answer_fields(jid, {"999": "x"})
    finally:
        out = t.close_application(jid)          # the user decides not to send it
    assert out["closed"] is True and out["learned_answers"] >= 1
    assert t.list_applications()["waiting_on_you"][0]["id"] == jid   # filled, not sent
    assert t.get_job(jid)["status"] != "applied"


def test_submit_from_claude_after_yes(tmp_path):
    _browser_or_skip()
    t, jid = _tools_for_form(tmp_path, "simple_form.html",
                             {"first_name": "Alex", "last_name": "Rivera", "email": "alex@example.com"})
    view = t.start_application(jid, show_browser=False)
    pdf = tmp_path / "resume.pdf"; pdf.write_bytes(b"%PDF-1.4 fake")
    if view["needs_you"]:
        t.answer_fields(jid, {str(f["n"]): str(pdf) for f in view["needs_you"]})
    out = t.submit_application(jid, user_confirmed=True)
    assert out["submitted"] is True
    assert t.get_job(jid)["status"] == "applied"
    assert t.list_applications()["sent"][0]["note"] == "sent from Claude"
    assert "Sent 1" in t.daily_summary()["text"]
    with pytest.raises(ValueError, match="isn't open"):
        t.answer_fields(jid, {"0": "x"})


# ---------- settings and resumes from Claude ----------

def test_settings_and_resumes_from_claude(tmp_path):
    from jobhunt import config as config_mod
    (tmp_path / "resume.txt").write_text(RESUME)
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump({
        "resume": "resume.txt", "database": "jobs.db", "brain": "ollama",
        "profile": {"target_titles": ["data analyst"], "level": "entry"},
        "sources": {"greenhouse": ["acme"]}, "scoring": {"embeddings": "tfidf"}, "deep": {}}))
    t = ScoutTools(config_mod.load(cfg_path), client=mock_client(), config_path=cfg_path)
    s = t.get_settings()
    assert s["profile"]["target_titles"] == ["data analyst"] and "auto.min_score" in s["editable"]
    t.update_settings({"profile.target_titles": ["data analyst", "data scientist"], "auto.min_score": 90,
                       "applicant.phone": "555-0100", "brain": "claude"})
    raw = config_mod.load_raw(cfg_path)
    assert raw["profile"]["target_titles"][1] == "data scientist" and raw["auto"]["min_score"] == 90
    assert raw["applicant"]["phone"] == "555-0100" and t.cfg["brain"] == "claude"
    for bad in ({"database": "x.db"}, {"auto.min_score": "high"}, {"brain": "gpt"}, {"profile.level": "boss"}):
        with pytest.raises(ValueError):
            t.update_settings(bad)
    t.refresh_jobs()
    (tmp_path / "resumes").mkdir()
    (tmp_path / "resumes" / "data.txt").write_text(RESUME.replace("Python", "Python, Tableau"))
    names = {r["name"]: r for r in t.list_resumes()}
    assert names["resume.txt"]["active"] and not names["data.txt"]["active"]
    out = t.use_resume("resumes/data.txt")
    assert out["changed"] and out["rescored"] >= 1
    assert {r["name"]: r["active"] for r in t.list_resumes()}["data.txt"] is True
    with pytest.raises(ValueError):
        t.use_resume("../outside.txt")
