"""Command line:  python -m jobhunt <command>

  init               create config.yaml to edit
  fetch              pull new jobs from the boards in config
  score [--all]      fast score (pass 1) for new jobs, or re-score everything
  deep [-n 20]       careful score (pass 2) for the top jobs, using a local model
  top [-n 20] [--new]  list the best matches (or the newest)
  show <id>          everything about one job and why it scored that way
  run [--every 60]   fetch + score + deep now, then repeat every N minutes
  resume             turn your resume into resume.json (edit it if anything is off)
  tailor <id>        tailor your resume for one job: resume.tex/.pdf + changes.md
  apply <id>         open the application in a browser and fill it (you press Submit)
  auto               run "Apply for me" once (only if it's turned on: auto.mode ask or auto)
  approvals          jobs filled and waiting for your yes; --apply ID or --skip ID answers one
  log                every application sent, how (you, your yes, auto-apply) and the site's confirmation
  telegram pair|test|unlink   link your phone to approve from Telegram (see telegram.py)
  summary            what happened in the last 24 hours, and what's waiting on you
  serve              open the dashboard at http://localhost:8765 (keeps fetching hourly)
  eval [--model M]   measure Ask Scout on the test set in eval/ (retrieval, accuracy, made-up answers)
  eval --mine        check the Ask Scout answers you rated (good / wrong) against today's Scout
  learn [--save]     train the score on jobs you saved, applied to or hid (or --pairs file.csv);
                     --history lists every version, --rollback goes back one
  progress           how Scout is learning: marked jobs, learned score, week-by-week accuracy
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

from . import config, db, pipeline
from .llm import Ollama
from .resume import load_resume


def _short(s: str, n: int) -> str:
    s = (s or "").replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def _print_top(rows) -> None:
    if not rows:
        print("No scored jobs yet. Run: python -m jobhunt run")
        return
    print(f"{'score':>5} {'deep':>4}  {'title':<44} {'company':<12} {'location':<22} id")
    for r in rows:
        deep = f"{r['deep_score']:.0f}" if r["deep_score"] is not None else "-"
        print(
            f"{r['score']:>5.0f} {deep:>4}  {_short(r['title'], 44):<44} "
            f"{_short(r['company'], 12):<12} {_short(r['location'], 22):<22} {r['id']}"
        )


def _print_job(r) -> None:
    d = json.loads(r["score_details"] or "{}")
    print(f"{r['title']}  ·  {r['company']}  ·  {r['location']}")
    print(f"{r['url']}\n")
    if r["score"] is None:
        print("Not scored yet.")
        return
    print(f"Fast score {r['score']:.0f}/100")
    print(f"  meaning match  {d.get('semantic', 0) * 100:>5.0f}   ({d.get('semantic_backend')})")
    sk = d.get("skills")
    print(f"  skills match   {'  n/a' if sk is None else f'{sk * 100:>5.0f}'}")
    print(f"  fit checks     {d.get('fit', 0) * 100:>5.0f}   {d.get('fit_parts')}")
    print(f"  years asked: {d.get('years_required') or 'not stated'}   level: {d.get('job_level')}")
    print(f"  matched: {', '.join(d.get('matched_skills') or []) or '-'}")
    print(f"  missing (required): {', '.join(d.get('missing_required') or []) or '-'}")
    print(f"  missing (nice to have): {', '.join(d.get('missing_other') or []) or '-'}")
    if r["deep_score"] is not None:
        dd = json.loads(r["deep_details"] or "{}")
        print(f"\nDeep score {r['deep_score']:.0f}/100 ({dd.get('model')})")
        print(f"  {dd.get('verdict')}")
        for label in ("strengths", "gaps", "highlight"):
            for item in dd.get(label) or []:
                print(f"  {label[:-1] if label.endswith('s') else label}: {item}")


def _cycle(cfg, conn, ollama, do_deep: bool) -> None:
    stamp = datetime.now().strftime("%H:%M")
    rep = pipeline.fetch(conn, cfg)
    print(f"[{stamp}] fetched {rep.fetched} jobs, {rep.kept} match your titles/locations, "
          f"{rep.new} new, {rep.closed} closed")
    if rep.skipped_boards:
        print(f"         skipped boards: {', '.join(rep.skipped_boards)}")
    resume = load_resume(cfg["resume"])
    n, backend = pipeline.score(conn, cfg, resume, ollama=ollama)
    print(f"         scored {n} jobs ({backend})")
    learned = pipeline.learn_step(conn, cfg, resume, ollama)
    if learned:
        print(f"         {learned}")
    if do_deep:
        done, problem = pipeline.deep(
            conn, cfg, resume, ollama,
            on_job=lambda row, s: print(f"         deep {s:>3.0f}  {_short(row['title'], 50)}"),
        )
        print(f"         deep-scored {done} jobs" if not problem else f"         deep score skipped: {problem}")
    if (cfg.get("auto") or {}).get("enabled"):
        from . import auto
        rep = auto.run(conn, cfg, ollama=ollama)
        print(f"         auto mode: sent {len(rep.sent)}, queued {len(rep.queued)}"
              + (f" ({rep.skipped_reason})" if rep.skipped_reason else ""))


def _learn(args, cfg: dict | None, conn=None) -> int:
    from . import feedback, learn
    cfg = cfg or {"database": "jobs.db"}
    if args.rollback:
        print(feedback.rollback(conn, cfg)["message"])
        print("Re-score the board with: python -m jobhunt score --all")
        return 0
    if args.history:
        hist = feedback.history(cfg)
        cur = (learn.current(cfg) or {}).get("version")
        if not hist:
            print("No learned scores checked yet.")
        for h in hist:
            mark = "  <- in use" if h.get("version") == cur else ""
            print(f"v{h.get('version')}  {(h.get('at') or '')[:16]}  {h.get('verdict'):<8}  AUC {h.get('auc_learned')} "
                  f"vs formula {h.get('auc_formula')}  ({h.get('n_train')} trained, {h.get('n_test')} held out){mark}")
        return 0
    if args.pairs:
        print(f"Scoring the pairs in {args.pairs} ...")
        X, y, ids = learn.labels_from_pairs(args.pairs, potential=args.potential, limit=args.limit)
    else:
        X, y, ids = learn.labels_from_board(conn)
        short = learn.enough(y)
        if short:
            print(short)
            return 1
    res = learn.evaluate(X, y, ids)
    if not res["ok"]:
        print(res["why"])
        return 1
    print(f"{len(y)} labelled jobs ({sum(y)} good fits). Tested on {res['n_test']} held-out jobs:")
    print(f"  fixed formula:  AUC {res['auc_formula']}, good fits in the top 10: {res['top10_formula']:.0%}")
    print(f"  learned score:  AUC {res['auc_learned']}, good fits in the top 10: {res['top10_learned']:.0%}")
    print("  (AUC: chance a good fit outranks a bad one; 0.5 is a coin flip)")
    if not args.save:
        print("Run again with --save to keep it." if res["better"] else "The fixed formula is as good or better; keeping it.")
        return 0
    rep = feedback.retrain(conn, cfg, X, y, ids, force=True, source="pairs" if args.pairs else "board")
    print(rep["message"])
    if rep["action"] == "promoted":
        print(f"Saved {learn.model_path(cfg)} (version {rep['version']}). Turn it on with  scoring: learned: true  "
              "in config.yaml, then: python -m jobhunt score --all. Undo with: python -m jobhunt learn --rollback")
    return 0


def _progress(args, cfg: dict, conn) -> int:
    from . import feedback
    if args.forget:
        n = feedback.forget(conn)
        print(f"Deleted {n['events']} logged choices and {n['ask_turns']} Ask Scout questions. "
              "Your jobs, statuses and scores are untouched.")
        return 0
    p = feedback.progress(conn, cfg)
    print(json.dumps(p, indent=1) if args.json else feedback.progress_text(p))
    return 0


def _eval(args) -> int:
    from . import evals, feedback
    have_cfg = Path(args.config).exists()
    if args.mine:
        if not have_cfg:
            print("--mine checks the answers you rated in Ask Scout, so it needs your config.yaml.")
            return 1
        from .assistant import pick_embedder
        cfg = config.load(args.config)
        conn = db.connect(cfg["database"])
        ollama = Ollama(args.ollama_url or cfg["ollama_url"])
        embedder = pick_embedder(ollama, conn, cfg) if args.embeddings != "off" and ollama.available() else None
        rep = feedback.replay(conn, cfg, load_resume(cfg["resume"]), ollama, args.model, embedder)
        print(feedback.replay_text(rep, args.model))
        if rep["summary"]["cases"]:
            prev = feedback.last_metric(conn, "mine", args.model or "retrieval")
            feedback.record_metric(conn, "mine", rep["summary"], args.model or "retrieval")
            for w in feedback.compare(prev, rep["summary"]):
                print("WORSE THAN LAST TIME: " + w)
        return 0
    kw = {"golden": args.golden} if args.golden else {}
    r = evals.run(model=args.model, ollama_url=args.ollama_url or "http://localhost:11434", jobs_files=args.jobs,
                  embeddings=args.embeddings, out=args.out, **kw)
    print(r["markdown"])
    print(f"Saved {args.out} (and {Path(args.out).with_suffix('.json')})")
    if have_cfg and not args.golden and not args.jobs:  # keep a history to spot regressions
        cfg = config.load(args.config)
        conn = db.connect(cfg["database"])
        note = f"{args.model or 'retrieval'}|{r['summary'].get('search')}"
        prev = feedback.last_metric(conn, "golden", note)
        feedback.record_metric(conn, "golden", r["summary"], note)
        warnings = feedback.compare(prev, r["summary"])
        for w in warnings:
            print("WORSE THAN LAST TIME: " + w)
        if prev and not warnings:
            print(f"No measure got worse since the last run ({prev['at'][:10]}).")
    return 0


def _approvals(args, cfg, conn, ollama) -> int:
    from . import approvals
    approvals.expire(conn)
    if args.apply is not None:
        print("Sending (this opens a hidden browser)…")
        out = approvals.apply(conn, cfg, args.apply, via="cli", ollama=ollama)
        print(out["message"])
        return 0 if out["state"] == "sent" else 1
    if args.skip is not None:
        print(approvals.skip(conn, args.skip, via="cli")["message"])
        return 0
    rows = approvals.pending(conn)
    if not rows:
        print("Nothing waiting for your yes.")
    for r in rows:
        s = approvals.summary_lines(conn, r)
        score = f"{s['score']:.0f}" if s["score"] is not None else "-"
        print(f"[{r['id']}] {s['title']} at {s['company']}  score {score}  open until {r['expires_at'][:16]} UTC")
        for x in s["filled"]:
            print(f"    ok     {x}")
        for x in s["check"]:
            print(f"    check  {x}")
    if rows:
        print("\nAnswer with: python -m jobhunt approvals --apply ID   or   --skip ID")
    return 0


def _contacts(args, cfg, conn) -> int:
    from . import contacts
    row = db.get(conn, args.id)
    if row is None:
        print(f"No job with id {args.id}")
        return 1
    if args.monid or args.email is not None:
        from . import monid
        try:
            if args.email is not None:
                out = monid.get_email(conn, cfg, row["company"], args.email)
                print(out["message"] + (f" {out['email']}" if out["email"] else ""))
                return 0
            out = monid.find(conn, cfg, dict(row), who=args.who, refresh=args.refresh)
        except contacts.ContactsError as e:
            print(e)
            return 1
        print(out["message"])
        for p in out["people"]:
            print(f"  [{p['id']}] {p['name']}, {p['title'] or 'no title'} at {p['at_company'] or 'unknown'}"
                  f"{'' if p['same'] else '  (check the company)'}\n      {p['linkedin']}")
        print("Get one person's email with: python -m jobhunt contacts <job id> --email <number>")
        return 0
    try:
        out = contacts.find(conn, cfg, dict(row), who=args.who, refresh=args.refresh)
    except contacts.ContactsError as e:
        print(e)
        return 1
    print(out["message"])
    blocked = contacts.do_not_contact(conn)
    for c in out["people"]:
        if c["email"] in blocked:
            continue
        who = c["name"] or "Team inbox"
        role = f", {c['position']}" if c.get("position") else ""
        print(f"  {who}{role}\n    {c['email']}  [{c['badge_text']}]  {c['where']}")
    for e in contacts.posting_emails(row["description"] or ""):
        print(f"  {e}  [From the posting]")
    print("Draft a note with: python -m jobhunt outreach <job id> <email>  (you send it yourself)")
    return 0


def _telegram(args, cfg, conn) -> int:
    from . import telegram
    if args.action == "test":
        ok = telegram.say(cfg, "Scout is linked. Jobs to approve will show up here.")
        print("Sent a test message." if ok else "Couldn't send. Add telegram.bot_token and run: python -m jobhunt telegram pair")
        return 0 if ok else 1
    raw = config.load_raw(args.config)
    tg = raw.setdefault("telegram", {})
    if args.action == "unlink":
        tg["chat_id"] = None
        config.save(args.config, raw)
        print("Unlinked. Scout won't message your phone.")
        return 0
    try:
        out = telegram.start_pairing(conn, cfg)
    except telegram.TelegramError as e:
        print(f"Telegram: {e}. Put your BotFather token in config.yaml under telegram.bot_token.")
        return 1
    print(f"Open this on your phone and press Start (works for {out['minutes']} minutes):\n  {out['link']}")
    tg_client = telegram.client_for(cfg)

    def save_chat(chat_id):
        tg["chat_id"] = str(chat_id)
        config.save(args.config, raw)

    end = time.time() + out["minutes"] * 60
    offset = None
    while time.time() < end:
        try:
            ups = tg_client.updates(offset)
        except telegram.TelegramError as e:
            print(f"Telegram: {e}. If the dashboard is running, it finishes the link for you.")
            return 1
        for u in ups:
            offset = u["update_id"] + 1
            if telegram.handle(conn, cfg, u, tg_client, save_chat=save_chat,
                               run_apply=lambda *a: None) == "linked":
                print("Linked. Scout will send you jobs to approve on Telegram.")
                return 0
    print("The link expired. Run it again when you're ready.")
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="jobhunt", description="Free local job-hunt assistant")
    ap.add_argument("-c", "--config", default="config.yaml")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("fetch")
    p = sub.add_parser("score"); p.add_argument("--all", action="store_true")
    p = sub.add_parser("deep"); p.add_argument("-n", type=int)
    p = sub.add_parser("top"); p.add_argument("-n", type=int, default=20); p.add_argument("--new", action="store_true")
    p = sub.add_parser("show"); p.add_argument("id")
    p = sub.add_parser("run")
    p.add_argument("--every", type=int, default=0, help="minutes between runs (0 = once)")
    p.add_argument("--no-deep", action="store_true")
    p = sub.add_parser("resume"); p.add_argument("--redo", action="store_true",
                                                 help="re-parse even if resume.json exists")
    p = sub.add_parser("tailor"); p.add_argument("id")
    p.add_argument("--no-pdf", action="store_true"); p.add_argument("--no-reword", action="store_true")
    p = sub.add_parser("apply"); p.add_argument("id")
    sub.add_parser("auto"); sub.add_parser("summary")
    p = sub.add_parser("approvals", help="jobs filled and waiting for your yes")
    p.add_argument("--apply", type=int, metavar="ID", help="send this one (your yes)")
    p.add_argument("--skip", type=int, metavar="ID", help="don't apply, and hide the job")
    p = sub.add_parser("log", help="applications sent"); p.add_argument("-n", type=int, default=50)
    p = sub.add_parser("telegram", help="approve from your phone"); p.add_argument("action", choices=["pair", "test", "unlink"])
    p = sub.add_parser("contacts", help="recruiters and hiring managers at a job's company (your Hunter key)")
    p.add_argument("id"); p.add_argument("--who", choices=["recruiters", "team"], default="recruiters")
    p.add_argument("--refresh", action="store_true", help="look again (uses credits)")
    p.add_argument("--monid", action="store_true", help="use Monid's free search instead of Hunter")
    p.add_argument("--email", type=int, metavar="NUMBER", help="get the email of one person Monid listed")
    p = sub.add_parser("outreach", help="draft an email to one contact; you send it yourself")
    p.add_argument("id"); p.add_argument("email")
    sub.add_parser("claude-setup", help="print the settings that connect Scout to Claude Desktop / Claude Code")
    p = sub.add_parser("eval", help="measure Ask Scout's accuracy on the test set in eval/")
    p.add_argument("--model", help="also ask this local model every question, e.g. qwen2.5:7b")
    p.add_argument("--ollama-url", default=None, help="default http://localhost:11434")
    p.add_argument("--mine", action="store_true",
                   help="check the answers you rated in Ask Scout instead of the built-in test set")
    p.add_argument("--golden", default=None, help="test questions (default eval/golden.jsonl)")
    p.add_argument("--jobs", action="append", default=[], help="extra postings (JSON) mixed in as distractors")
    p.add_argument("--embeddings", choices=["auto", "off"], default="auto")
    p.add_argument("--out", default="eval/report.md")
    p = sub.add_parser("learn", help="train the score on jobs you marked")
    p.add_argument("--pairs", help="CSV of resume_text, job_description_text, label instead of your board")
    p.add_argument("--potential", choices=["drop", "good", "bad"], default="drop",
                   help="how to count 'Potential Fit' rows in --pairs")
    p.add_argument("--limit", type=int, default=0, help="use at most N pairs")
    p.add_argument("--save", action="store_true", help="keep the model if it beats the formula")
    p.add_argument("--rollback", action="store_true", help="go back to the learned score before this one")
    p.add_argument("--history", action="store_true", help="list every learned score Scout has checked")
    p = sub.add_parser("progress", help="how Scout is learning from your choices and ratings")
    p.add_argument("--json", action="store_true")
    p.add_argument("--forget", action="store_true", help="delete the logged choices and Ask Scout questions")
    p = sub.add_parser("serve"); p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(message)s",
    )

    if args.cmd == "init":
        made = config.init(args.config)
        print(f"Created {args.config}. Edit it, put your resume next to it, then run: python -m jobhunt run"
              if made else f"{args.config} already exists.")
        return 0

    if args.cmd == "claude-setup":
        cfg_path = str(Path(args.config).resolve())
        repo = str(Path(__file__).resolve().parent.parent)
        snippet = {"mcpServers": {"scout": {
            "command": sys.executable, "args": ["-m", "jobhunt.mcp_server", "--config", cfg_path],
            "env": {"PYTHONPATH": repo}}}}
        print("Optional: let Claude use Scout. Set  brain: claude  in config.yaml first.\n")
        print("Claude Desktop: Settings > Developer > Edit Config, then add this inside the file")
        print("(merge with any mcpServers already there) and restart Claude:\n")
        print(json.dumps(snippet, indent=2))
        print("\nClaude Code: run this once:\n")
        print(f'claude mcp add scout -e PYTHONPATH="{repo}" -- "{sys.executable}" -m jobhunt.mcp_server --config "{cfg_path}"')
        return 0

    if args.cmd == "eval":  # needs no config.yaml: it builds its own board from eval/fixtures
        return _eval(args)

    if args.cmd == "learn" and args.pairs and not Path(args.config).exists():
        return _learn(args, None)

    if args.cmd == "serve":  # works before config.yaml exists: the dashboard sets it up
        from .server import serve
        print(f"jobhunt dashboard: http://localhost:{args.port}  (Ctrl+C to stop)")
        serve(args.config, port=args.port, open_browser=not args.no_browser)
        return 0

    cfg = config.load(args.config)
    conn = db.connect(cfg["database"])
    ollama = Ollama(cfg["ollama_url"])

    if args.cmd == "learn":
        return _learn(args, cfg, conn)
    if args.cmd == "progress":
        return _progress(args, cfg, conn)

    if args.cmd == "fetch":
        rep = pipeline.fetch(conn, cfg)
        print(f"Fetched {rep.fetched}, kept {rep.kept}, new {rep.new}, closed {rep.closed}")
        if rep.skipped_boards:
            print("Skipped:", ", ".join(rep.skipped_boards))
    elif args.cmd == "score":
        n, backend = pipeline.score(conn, cfg, load_resume(cfg["resume"]), rescore_all=args.all, ollama=ollama)
        print(f"Scored {n} jobs ({backend})")
    elif args.cmd == "deep":
        done, problem = pipeline.deep(
            conn, cfg, load_resume(cfg["resume"]), ollama, top_n=args.n,
            on_job=lambda row, s: print(f"{s:>3.0f}  {row['title']} · {row['company']}"),
        )
        print(problem or f"Deep-scored {done} jobs")
    elif args.cmd == "top":
        _print_top(db.top(conn, args.n, newest=args.new))
    elif args.cmd == "show":
        row = db.get(conn, args.id)
        if row is None:
            print("No job with that id.")
            return 1
        _print_job(row)
    elif args.cmd == "resume":
        path = pipeline.resume_json_path(cfg)
        if args.redo and path.exists():
            path.unlink()
        data = pipeline.load_structured_resume(cfg)
        nb = sum(len(e["bullets"]) for s in data["sections"] if s["kind"] == "entries" for e in s["entries"])
        print(f"{path}: {data['name'] or '(no name found)'}, "
              f"{len(data['sections'])} sections ({', '.join(s['title'] for s in data['sections'])}), {nb} bullets")
        print("Open it and fix anything that looks wrong; tailoring starts from this file.")
    elif args.cmd == "tailor":
        if args.no_reword:
            cfg.setdefault("tailor", {})["reword"] = False
        made = pipeline.tailor_job(conn, cfg, args.id, ollama=ollama, pdf=not args.no_pdf)
        res = made["result"]
        print(f"Tailored resume in {made['folder']}")
        print(f"  {len(res.changes)} changes, {len(res.rejected)} rewrites blocked"
              + (f" (reworded by {res.reworded_by})" if res.reworded_by else " (reordered only)"))
        print(f"  gaps (not added): {', '.join(res.gaps) or '-'}")
        print(f"  review: {made['folder']}/changes.md")
        print(f"  pdf: {made['pdf']}" if made["pdf"] else f"  pdf: not made. {made['pdf_problem'] or ''}")
    elif args.cmd == "apply":
        s = pipeline.start_apply(conn, cfg, args.id, ollama=ollama)
        print("Opening the application in a browser...")
        s.ready.wait(120)
        rep = s.report
        if rep is None or rep.error:
            print(f"Couldn't fill it: {rep.error if rep else 'timed out'}")
            return 1
        print(f"Filled {rep.filled} fields. {len(rep.ask)} need you (outlined in the browser):")
        for a in rep.ask:
            print(f"  - {a['label'][:70]}{' (required)' if a['required'] else ''}: {a['reason']}")
        if rep.captcha:
            print("  - There's a CAPTCHA: solve it in the browser.")
        print("\nCheck the form, fix anything, and press Submit in the browser yourself.")
        try:
            input("Then press Enter here so jobhunt can remember your answers... ")
            submitted = input("Did you submit it? [y/N] ").strip().lower().startswith("y")
        except (EOFError, KeyboardInterrupt):
            submitted = False
        pipeline.finish_apply(conn, s, submitted)
        print(f"Remembered {s.report.learned} answers for next time."
              + (" Marked as applied." if submitted else ""))
    elif args.cmd == "auto":
        from . import auto
        rep = auto.run(conn, cfg, ollama=ollama)
        if rep.skipped_reason:
            print(f"Apply for me didn't run: {rep.skipped_reason}.")
        print(f"Sent {len(rep.sent)}, asked you about {len(rep.asked)} (see: approvals), "
              f"{len(rep.queued)} on To do.")
        for jid, why in rep.queued:
            print(f"  - {jid}: {why}")
    elif args.cmd == "summary":
        from . import auto
        print(auto.summary_text(auto.summary(conn)))
    elif args.cmd == "approvals":
        return _approvals(args, cfg, conn, ollama)
    elif args.cmd == "log":
        from . import auto
        rows = auto.log_rows(conn, args.n)
        if not rows:
            print("Nothing sent yet.")
        for r in rows:
            how = {"auto": "auto-apply", "phone": "your yes (phone)", "dashboard": "your yes",
                   "you": "you"}.get(r["how"] or "", r["how"] or "you")
            print(f"{(r['applied_at'] or '')[:16]}  {_short(r['title'], 40):<40} {_short(r['company'], 16):<16} {how}")
            if r["confirmation"]:
                print(f"    site said: {_short(r['confirmation'], 100)}")
    elif args.cmd == "telegram":
        return _telegram(args, cfg, conn)
    elif args.cmd == "contacts":
        return _contacts(args, cfg, conn)
    elif args.cmd == "outreach":
        from . import outreach
        d = outreach.draft(conn, cfg, args.id, args.email, ollama=ollama)
        print(f"To: {d['email']}\nSubject: {d['subject']}\n\n{d['body']}\n")
        for sentence, why in d["dropped"]:
            print(f"  (dropped: {_short(sentence, 70)} - {why})")
        print("A draft only: edit it and send it yourself from your email. It's also on the job's page.")
    elif args.cmd == "run":
        do_deep = not args.no_deep and (cfg.get("deep") or {}).get("enabled", True)
        while True:
            _cycle(cfg, conn, ollama, do_deep)
            if not args.every:
                break
            print(f"         next run in {args.every} min (Ctrl+C to stop)")
            try:
                time.sleep(args.every * 60)
            except KeyboardInterrupt:
                break
        print()
        _print_top(db.top(conn, 20))
    return 0


def run() -> int:
    try:
        return main()
    except (FileNotFoundError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(run())
