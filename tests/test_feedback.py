"""The feedback loop: logged choices, guarded retraining, rollback, ratings and replay.
No network: Ollama is faked, data is made up."""
import json
import random

import yaml

from jobhunt import cli, db, feedback, learn, pipeline
from jobhunt.models import Job
from test_assistant import FakeOllama
from test_server import RESUME, client, home, make_config  # noqa: F401  (fixture)


def _board(tmp_path, n=80, learned=False, auto=False):
    """n made-up jobs: odd ones ask for the resume's skills, even ones don't."""
    conn = db.connect(tmp_path / "jobs.db")
    jobs = [Job("greenhouse", "co", str(i), "Data Analyst", "Chicago, IL", f"https://x/{i}", f"https://x/{i}",
                "Requirements:\n- SQL\n- Tableau" if i % 2 else "Requirements:\n- Kubernetes\n- Rust\n- Go")
            for i in range(n)]
    db.upsert_jobs(conn, jobs)
    cfg = {"profile": {"level": "entry", "years_experience": 1}, "scoring": {"embeddings": "tfidf", "learned": learned},
           "learning": {"auto": auto}, "database": str(tmp_path / "jobs.db")}
    pipeline.score(conn, cfg, RESUME)
    return conn, cfg, jobs


def test_status_changes_are_logged_with_what_you_saw(home):
    cfg = make_config(home)
    conn = db.connect(home / "jobs.db")
    acme, globex = [r[0] for r in conn.execute("SELECT id FROM jobs ORDER BY company")]
    c = client(cfg)
    assert c.post(f"/job/{globex}/status", data={"status": "hidden"}, follow_redirects=False).status_code == 303
    db.set_status(conn, acme, "applied", by="auto")
    rows = [dict(r) for r in conn.execute("SELECT * FROM events ORDER BY id")]
    assert [(r["job_id"], r["value"], r["actor"]) for r in rows] == [(globex, "hidden", "you"), (acme, "applied", "auto")]
    assert rows[0]["score"] == 64.0 and rows[0]["rank"] == 2      # Acme (82) was above it
    assert rows[1]["rank"] == 1 and len(json.loads(rows[1]["features"])) == len(learn.FEATURES)


def test_labels_skip_auto_mode_and_follow_your_latest_choice(tmp_path):
    conn, cfg, jobs = _board(tmp_path, n=6)
    db.set_status(conn, jobs[0].id, "saved")
    db.set_status(conn, jobs[1].id, "hidden")
    db.set_status(conn, jobs[2].id, "applied", by="auto")            # auto mode's pick: not a label
    db.set_application_state(conn, jobs[2].id, "submitted", "auto: sent by auto mode")
    db.set_status(conn, jobs[3].id, "hidden")
    db.set_status(conn, jobs[3].id, "new")                           # you changed your mind: un-labelled
    db.set_status(conn, jobs[4].id, "applied", by="claude")          # Claude for you: counts
    _, y, ids = learn.labels_from_board(conn)
    assert dict(zip(ids, y)) == {jobs[0].id: 1, jobs[1].id: 0, jobs[4].id: 1}


def test_formula_feature_ignores_the_learned_score():
    d = {"semantic": 0.5, "formula_score": 70.0}
    assert learn.features(d, learn.formula_of(d, 12.0))[-1] == 0.7
    assert learn.formula_of({}, 55.0) == 55.0


def _synthetic(n=240, flip=False, seed=5):
    """Feature 0 tells good from bad fits; the formula is noise (or, flipped, the formula is right)."""
    rnd = random.Random(seed)
    X, y, ids = [], [], []
    for i in range(n):
        t = int(rnd.random() < 0.5)
        x = [rnd.random() for _ in learn.FEATURES]
        x[0] = (1 - t if flip else t) * 0.6 + rnd.random() * 0.4
        x[-1] = (t * 0.5 + 0.25) if flip else rnd.random()
        X.append(x), y.append(t), ids.append(f"j{i}")
    return X, y, ids


def test_retrain_promotes_only_a_winner_and_can_roll_back(tmp_path):
    cfg = {"database": str(tmp_path / "jobs.db"), "scoring": {"learned": True}}
    conn = db.connect(tmp_path / "jobs.db")
    X, y, ids = _synthetic()
    rep = feedback.retrain(conn, cfg, X, y, ids)
    assert rep["action"] == "promoted" and rep["version"] == 1 and rep["auc_learned"] > rep["auc_formula"]
    cur = learn.load(cfg)
    assert cur["version"] == 1 and cur["holdout"] == "by-id" and "label_ids" not in cur
    # trained without the held-out jobs, so later checks on them are fair
    assert rep["n_train"] == sum(not learn.held_out(i) for i in ids)
    assert feedback.retrain(conn, cfg, X, y, ids)["action"] == "wait"          # nothing new marked
    rep2 = feedback.retrain(conn, cfg, X, y, ids, force=True)
    assert rep2["action"] == "promoted" and rep2["version"] == 2            # ties the one in use
    assert [h["version"] for h in feedback.history(cfg)] == [1, 2]
    assert feedback.rollback(conn, cfg)["version"] == 1 and learn.current(cfg)["version"] == 1
    assert feedback.rollback(conn, cfg)["version"] == 0 and learn.current(cfg) is None   # the fixed formula
    assert feedback.rollback(conn, cfg)["action"] == "none"
    kinds = [json.loads(r["data"])["verdict"] for r in conn.execute("SELECT data FROM metrics WHERE kind='scorer'")]
    assert kinds == ["promoted", "promoted", "rolled back", "rolled back"]


def test_a_score_that_stops_working_is_retired(tmp_path):
    cfg = {"database": str(tmp_path / "jobs.db"), "scoring": {"learned": True}}
    conn = db.connect(tmp_path / "jobs.db")
    assert feedback.retrain(conn, cfg, *_synthetic())["action"] == "promoted"
    # your taste changed: the old signal now points the wrong way and the formula is right
    X, y, ids = _synthetic(flip=True, seed=9)
    rep = feedback.retrain(conn, cfg, X, y, [f"k{i}" for i in ids])
    assert rep["action"] == "retired" and learn.current(cfg) is None
    assert feedback.history(cfg)[-1]["verdict"] == "retired"


def test_retrain_waits_for_enough_labels_and_held_out_jobs(tmp_path):
    conn, cfg, jobs = _board(tmp_path, n=12)
    for j in jobs[:4]:
        db.set_status(conn, j.id, "saved")
    assert "needs at least" in feedback.retrain(conn, cfg)["message"]
    X, y, ids = _synthetic(n=12)
    assert "held-out" in feedback.retrain(conn, cfg, X, y, ids)["message"]


def test_learn_step_only_runs_when_switched_on(tmp_path):
    conn, cfg, jobs = _board(tmp_path, learned=True)
    for i, j in enumerate(jobs):
        db.set_status(conn, j.id, "saved" if i % 2 else "hidden")
    assert pipeline.learn_step(conn, cfg, RESUME) is None                     # learning.auto off
    cfg["learning"]["auto"] = True
    msg = pipeline.learn_step(conn, cfg, RESUME)
    assert msg in ("learned score kept", "learned score promoted")
    if msg.endswith("promoted"):   # the board was re-scored with it; the formula score is kept beside it
        d = json.loads(conn.execute("SELECT score_details FROM jobs LIMIT 1").fetchone()[0])
        assert "formula_score" in d
    assert pipeline.learn_step(conn, cfg, RESUME) is None                     # no new labels: waits quietly


def test_ask_scout_ratings_become_test_questions(home):
    cfg_path = make_config(home)
    conn = db.connect(home / "jobs.db")
    c = yaml.safe_load(cfg_path.read_text())
    acme = conn.execute("SELECT id FROM jobs WHERE company='acme'").fetchone()[0]
    fake = FakeOllama({"reply": "It scores 82 [S1].", "sources": ["S1"]})
    from jobhunt import assistant
    out = assistant.ask(fake, "m", conn, c, RESUME, "what does this job score?", job_id=acme)
    assert out["answered"] and out["turn_id"]
    turn = conn.execute("SELECT * FROM ask_turns WHERE id=?", (out["turn_id"],)).fetchone()
    assert turn["cited"] == json.dumps([f"jobinfo:{acme}"]) and turn["model"] == "m"
    # rate it through the page
    web = client(cfg_path)
    assert web.post("/assistant/feedback", json={"turn_id": out["turn_id"], "vote": 1}).json() == {"ok": True}
    assert web.post("/assistant/feedback", json={"turn_id": 999, "vote": 1}).status_code == 404
    assert web.post("/assistant/feedback", json={"turn_id": out["turn_id"], "vote": 5}).status_code == 400
    # a wrong answer, with the right one
    bad = assistant.ask(FakeOllama({"reply": "It pays well [S2].", "sources": ["S2"]}), "m", conn, c, RESUME,
                        "what does the acme job require?", job_id=acme)
    feedback.vote(conn, bad["turn_id"], -1, "It requires Snowflake and Tableau")
    rep = feedback.replay(conn, c, RESUME)
    assert rep["summary"]["rated_good"] == 1 and rep["summary"]["kept_sources"] == 1.0
    assert rep["summary"]["rated_wrong"] == 1 and rep["summary"]["reachable"] == 1.0
    # with a model: the good answer still holds; the wrong one is fixed when the reply has the correction
    fixed = FakeOllama({"reply": "Requirements are SQL, Tableau, Python and Snowflake [S2]. It scores 82 [S1].", "sources": ["S2"]})
    rep = feedback.replay(conn, c, RESUME, ollama=fixed, model="m")
    assert rep["summary"]["still_good"] == 1.0 and rep["summary"]["fixed"] == 1.0
    assert conn.execute("SELECT COUNT(*) FROM ask_turns").fetchone()[0] == 2     # replays aren't logged
    assert "Rated wrong" in feedback.replay_text(rep, "m")
    # logging can be switched off
    c["learning"] = {"log": False}
    assert assistant.ask(fake, "m", conn, c, RESUME, "score?", job_id=acme)["turn_id"] is None


def test_progress_weeks_compare_and_forget(home):
    cfg_path = make_config(home)
    conn = db.connect(home / "jobs.db")
    acme, globex = [r[0] for r in conn.execute("SELECT id FROM jobs ORDER BY company")]
    db.set_status(conn, acme, "saved")
    db.set_status(conn, globex, "hidden")
    feedback.log_form(conn, acme, checked=8, corrected=2)
    cfg = {"database": str(home / "jobs.db")}
    p = feedback.progress(conn, cfg)
    assert p["labels"] == {"good": 1, "bad": 1, "total": 2} and p["scorer"] is None
    wk = p["weeks"][-1]
    assert wk["judged"] == 2 and wk["kept"] == 1 and wk["top10"] == 2 and wk["top10_kept"] == 1
    assert wk["fields_checked"] == 8 and wk["fields_fixed"] == 2
    text = feedback.progress_text(p)
    assert "1 kept" in text and "fixed formula" in text
    # regressions are spotted against the last run
    assert feedback.compare({"accuracy": 0.9, "hallucination_rate": 0.0, "at": "2026-12-01"},
                            {"accuracy": 0.8, "hallucination_rate": 0.02}) == [
        "accuracy got worse: 0.9 -> 0.8 (last run 2026-12-01)",
        "hallucination_rate got worse: 0.0 -> 0.02 (last run 2026-12-01)"]
    assert feedback.compare({"retrieval_hit": 1.0}, {"retrieval_hit": 0.99}) == []
    # the To do page and /learning show the same numbers
    web = client(cfg_path)
    assert web.get("/learning").json()["labels"]["total"] == 2
    page = web.get("/queue").text
    assert "Getting <em>better</em>" in page and "1 / 1" in page
    assert feedback.forget(conn) == {"events": 3, "ask_turns": 0}
    assert feedback.progress(conn, cfg)["weeks"] == []


def test_settings_switch_turns_learning_on(home):
    cfg_path = make_config(home)
    web = client(cfg_path)
    page = web.get("/setup").text
    assert "Learn from my choices" in page
    form = {"target_titles": "data analyst", "level": "entry", "learn_form": "1", "learn_enabled": "on"}
    web.post("/setup", data=form, follow_redirects=False)
    raw = yaml.safe_load(cfg_path.read_text())
    assert raw["learning"]["auto"] is True and raw["scoring"]["learned"] is True
    form.pop("learn_enabled")
    web.post("/setup", data=form, follow_redirects=False)
    raw = yaml.safe_load(cfg_path.read_text())
    assert raw["learning"]["auto"] is False and raw["scoring"]["learned"] is False


def test_cli_progress_history_rollback_and_eval_tracking(home, capsys, monkeypatch):
    cfg_path = make_config(home)
    conn = db.connect(home / "jobs.db")
    cfg = {"database": str(home / "jobs.db"), "scoring": {"learned": True}}
    feedback.retrain(conn, cfg, *_synthetic())
    assert cli.main(["-c", str(cfg_path), "progress"]) == 0
    assert "How Scout is learning" in capsys.readouterr().out
    assert cli.main(["-c", str(cfg_path), "learn", "--history"]) == 0
    assert "v1" in capsys.readouterr().out
    assert cli.main(["-c", str(cfg_path), "learn", "--rollback"]) == 0
    assert "fixed formula" in capsys.readouterr().out
    monkeypatch.chdir(home)
    for _ in range(2):   # the test set, twice: the second run is compared with the first
        assert cli.main(["-c", str(cfg_path), "eval", "--embeddings", "off", "--out", str(home / "report.md")]) == 0
    out = capsys.readouterr().out
    assert "No measure got worse" in out
    assert conn.execute("SELECT COUNT(*) FROM metrics WHERE kind='golden'").fetchone()[0] == 2
    assert cli.main(["-c", str(cfg_path), "eval", "--mine", "--embeddings", "off"]) == 0
    assert "No rated answers yet" in capsys.readouterr().out
