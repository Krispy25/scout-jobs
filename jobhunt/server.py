"""Local dashboard: python -m jobhunt serve  ->  http://localhost:8765

Runs on your computer only (bound to 127.0.0.1). While it's running it
fetches and scores new jobs on a schedule, even with the browser tab closed.
"""

from __future__ import annotations

import json
import logging
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import FastAPI, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config as config_mod
from . import approvals, assistant, auto, contacts, db, feedback, monid, outreach, pipeline, render, telegram
from . import resume_struct as rs
from . import resumes
from .llm import Ollama
from .resume import load_resume

log = logging.getLogger(__name__)

WEB = Path(__file__).parent / "web"


class State:
    """What the background runner is doing, shown on every page."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.last_run: datetime | None = None
        self.last_message = "Not run yet."
        self.next_run: datetime | None = None


def create_app(config_path: str | Path = "config.yaml", schedule: bool = True) -> FastAPI:
    config_path = Path(config_path).resolve()
    app = FastAPI(title="jobhunt", docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=str(WEB))
    templates.env.filters.update(hue=_hue, ago=_ago, company=_company, tidy=_tidy)
    app.mount("/static", StaticFiles(directory=str(WEB / "static")), name="static")
    state = State()
    started_code = _code_stamp()  # if the code changes on disk, Scout needs a restart
    app.state.jobhunt = state
    sessions: dict = {}          # job id -> open ApplySession
    app.state.sessions = sessions
    browser_lock = threading.Lock()   # one hidden browser at a time (Apply for me, approvals)

    def cfg() -> dict:
        return config_mod.load(config_path)

    def configured() -> bool:
        if not config_path.exists():
            return False
        c = cfg()
        return bool(c.get("resume")) and Path(c["resume"]).exists()

    def conn():
        return db.connect(cfg()["database"])

    def page(request: Request, name: str, **ctx):
        side = {"scored": 0, "saved": 0, "applied": 0, "queue": 0}
        if configured():
            cn = conn()
            side = {**db.counts(cn), "queue": len(auto.queue(cn))}
        ctx.setdefault("message", request.query_params.get("msg", ""))
        now = datetime.now()
        ctx.setdefault("today", f"{now:%A}, {now:%B} {now.day}")
        return templates.TemplateResponse(request, name, {"state": state, "side": side, "nav": "", **ctx})

    # ---------- background runs ----------

    def run_cycle(fetch: bool = True, rescore: bool = False) -> None:
        if not state.lock.acquire(blocking=False):
            return  # already running
        state.running = True
        try:
            c = cfg()
            cn = db.connect(c["database"])
            ollama = Ollama(c["ollama_url"])
            parts = []
            if fetch:
                rep = pipeline.fetch(cn, c)
                if rep.fetched == 0 and not rep.skipped_boards and not any(
                        v for k, v in (c.get("sources") or {}).items() if isinstance(v, list)):
                    parts.append("No companies set up yet: add some in Settings")
                else:
                    parts.append(f"{rep.new} new of {rep.kept} matching jobs")
                if rep.skipped_boards:
                    parts.append(f"skipped {', '.join(rep.skipped_boards)}")
            resume = load_resume(c["resume"])
            if rescore:  # a different resume: every score is out of date
                db.clear_deep(cn)
            n, backend = pipeline.score(cn, c, resume, rescore_all=rescore, ollama=ollama)
            parts.append(f"scored {n} ({backend})")
            learned = pipeline.learn_step(cn, c, resume, ollama)
            if learned:
                parts.append(learned)
            if (c.get("deep") or {}).get("enabled", True):
                done, problem = pipeline.deep(cn, c, resume, ollama)
                parts.append(f"deep-scored {done}" if not problem else f"deep score skipped: {problem}")
            if approvals.mode(c) != "off":
                with browser_lock:
                    rep_auto = auto.run(cn, c, ollama=ollama, headless=True)
                if rep_auto.sent or rep_auto.asked or rep_auto.queued:
                    parts.append(f"Apply for me: sent {len(rep_auto.sent)}, asked you about "
                                 f"{len(rep_auto.asked)}, {len(rep_auto.queued)} to do")
            state.last_message = "; ".join(parts)
        except Exception as e:  # shown on the page; the next run tries again
            log.exception("run failed")
            state.last_message = f"Run failed: {e}"
        finally:
            state.last_run = datetime.now()
            state.running = False
            state.lock.release()

    def start_background(fetch: bool = True, rescore: bool = False) -> None:
        if not schedule:  # tests and one-off use: no background work
            return
        threading.Thread(target=run_cycle, kwargs={"fetch": fetch, "rescore": rescore}, daemon=True).start()

    def use_resume(raw: dict, new: Path) -> None:
        """Make `new` the resume in use: config, resume.json, and new scores."""
        base = config_path.parent
        old = cfg().get("resume") if config_path.exists() else None
        if old and Path(old).is_file() and Path(old).suffix.lower() in resumes.TYPES \
                and not Path(old).resolve().is_relative_to(resumes.folder(base).resolve()):
            # keep the one picked at setup in the list, so you can switch back to it
            old = resumes.add(base, Path(old).name, Path(old).read_bytes())
        json_path = pipeline.resume_json_path(cfg()) if config_path.exists() else base / "resume.json"
        resumes.switch(base, old, new, json_path)
        raw["resume"] = resumes._rel(base, new)
        config_mod.save(config_path, raw)

    scheduler = None
    if schedule:
        from apscheduler.schedulers.background import BackgroundScheduler

        scheduler = BackgroundScheduler()
        minutes = 60
        if config_path.exists():
            minutes = int((cfg().get("server") or {}).get("every_minutes", 60))

        def tick():
            state.next_run = datetime.now() + timedelta(minutes=minutes)
            if configured():
                run_cycle()

        scheduler.add_job(tick, "interval", minutes=minutes, next_run_time=datetime.now() + timedelta(seconds=5))
        state.next_run = datetime.now() + timedelta(seconds=5)

    def save_chat(chat_id: str) -> None:
        raw = config_mod.load_raw(config_path)
        raw.setdefault("telegram", {})["chat_id"] = str(chat_id)
        config_mod.save(config_path, raw)

    def load_cfg_safe() -> dict:
        return cfg() if config_path.exists() else {}

    poller = telegram.Poller(load_cfg_safe, save_chat, ollama_for=lambda c: Ollama(c["ollama_url"]),
                             browser_lock=browser_lock) if schedule else None
    app.state.telegram = poller

    @asynccontextmanager
    async def lifespan(_app):
        if scheduler:
            scheduler.start()
        if poller:
            poller.start()
        yield
        if poller:
            poller.stop.set()
        if scheduler:
            scheduler.shutdown(wait=False)

    app.router.lifespan_context = lifespan

    # ---------- pages ----------

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return FileResponse(WEB / "static" / "favicon.ico", media_type="image/x-icon")

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, min_score: float = 0, status: str = "", q: str = "",
             remote: bool = False, source: str = "", sort: str = "score", page_no: int = Query(1, alias="page")):
        if not configured():
            return RedirectResponse("/setup", status_code=303)
        cn = conn()
        filters = dict(min_score=min_score, status=status or None, text=q, remote_only=remote, source=source or None)
        total = db.search_count(cn, **filters)
        pages = max(1, -(-total // PER_PAGE))
        page_no = max(1, min(page_no, pages))
        if status:   # one list, a page of PER_PAGE at a time, so every job can be reached
            rows = db.search(cn, **filters, sort=sort, limit=PER_PAGE, offset=(page_no - 1) * PER_PAGE)
        else:        # the board: every job, split into columns
            rows = db.search(cn, **filters, sort=sort, limit=max(total, 1))
        jobs = [{**dict(r), "details": json.loads(r["score_details"] or "{}")} for r in rows]
        board = None if status else _board(jobs)
        pager = None
        if status:
            keep = {k: v for k, v in request.query_params.items() if k != "page"}
            link = lambda n: "/?" + urlencode({**keep, "page": n})  # noqa: E731
            first = (page_no - 1) * PER_PAGE + 1 if total else 0
            pager = {"page": page_no, "pages": pages, "total": total, "first": first,
                     "last": first + len(jobs) - 1 if jobs else 0,
                     "prev": link(page_no - 1) if page_no > 1 else None,
                     "next": link(page_no + 1) if page_no < pages else None}
        msg = {"running": "Started a run. The list updates when it finishes; reload in a minute.",
               "saved": "Saved. Finding and scoring jobs now; reload in a minute."}
        msg = msg.get(request.query_params.get("msg", ""), request.query_params.get("msg", ""))
        strong = cn.execute("SELECT COUNT(*) FROM jobs WHERE active=1 AND status != 'hidden' "
                            "AND COALESCE(deep_score, score) >= 80").fetchone()[0]
        heading = {"saved": "Saved", "applied": "Applied", "hidden": "Hidden", "new": "New matches"}.get(status, "Your matches")
        digest = auto.summary(cn) if not status else None
        titles = list((cfg().get("profile") or {}).get("target_titles") or [])
        wanted = q.strip().strip('"').strip()
        # offer to collect a new kind of job only when the search looks like a
        # job title you don't have yet (not "analyst sql" when you have "data analyst")
        title_words = {w for t in titles for w in t.lower().split()}
        offer = wanted if (titles and len(wanted) >= 3 and not status and len(wanted.split()) <= 4
                           and not set(wanted.lower().split()) & title_words) else ""
        return page(request, "jobs.html", titles=titles, offer_title=offer, jobs=jobs, board=board, counts=db.counts(cn), message=msg, strong=strong, digest=digest,
                    heading=heading, pager=pager, nav={"saved": "saved", "applied": "applied"}.get(status, "jobs"),
                    f={"min_score": min_score, "status": status, "q": q, "remote": remote,
                       "source": source, "sort": sort})

    @app.get("/job/{job_id}", response_class=HTMLResponse)
    def job_page(request: Request, job_id: str):
        cn = conn()
        row = db.get(cn, job_id)
        if row is None:
            raise HTTPException(404, "No such job")
        app_row = db.application(cn, row["id"])
        tailored = None
        if app_row and app_row["folder"] and Path(app_row["folder"]).exists():
            folder = Path(app_row["folder"])
            meta_path = folder / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
            try:
                original = rs.bullets(pipeline.load_structured_resume(cfg()))
            except Exception:
                original = {}
            tailored = {
                "folder": str(folder),
                "original": original,
                "gaps": meta.get("gaps", []),
                "changes": (folder / "changes.md").read_text(encoding="utf-8") if (folder / "changes.md").exists() else "",
                "resume": json.loads((folder / "resume.json").read_text(encoding="utf-8")),
                "has_pdf": (folder / "resume.pdf").exists(),
                "approved": bool(app_row["approved"]),
            }
        sess = sessions.get(row["id"])
        if sess is not None and sess.state in ("closed", "failed") and not getattr(sess, "shown", False):
            sess.shown = True
        applying = None
        if sess is not None:
            r = sess.report
            applying = {"state": sess.state, "filled": r.filled if r else 0, "ask": r.ask if r else [],
                        "captcha": r.captcha if r else False, "error": r.error if r else None,
                        "sensitive": r.sensitive if r else []}
        c = cfg()
        try:
            people = contacts.view(cn, c, dict(row))
        except Exception:   # never let the contacts panel break the job page
            log.exception("contacts view failed")
            people = None
        drafts = outreach.for_job(cn, row["id"])
        return page(request, "job.html", job=dict(row), extra=json.loads(row["extra"] or "{}"), applying=applying,
                    people=people, drafts=drafts, open_draft=request.query_params.get("draft", ""),
                    app_state=(app_row["state"] if app_row else None),
                    details=json.loads(row["score_details"] or "{}"),
                    deep=json.loads(row["deep_details"] or "{}"), tailored=tailored, nav="jobs")

    @app.post("/job/{job_id}/status")
    def job_status(job_id: str, status: str = Form(...), back: str = Form("/")):
        if status not in ("new", "saved", "applied", "hidden"):
            raise HTTPException(400, "Unknown status")
        db.set_status(conn(), job_id, status)
        return RedirectResponse(back if back.startswith("/") else "/", status_code=303)

    @app.post("/job/{job_id}/tailor")
    def job_tailor(job_id: str, reword: bool = Form(True)):
        c = cfg()
        c["tailor"] = {**(c.get("tailor") or {}), "reword": reword}
        made = pipeline.tailor_job(conn(), c, job_id, ollama=Ollama(c["ollama_url"]))
        cut = len(made.get("cut_to_fit") or [])
        msg = made["pdf_problem"] or ("Tailored. Check the changes, then approve." if not cut else
                                      f"Tailored and kept to one page: left out {cut} bullet{'s' if cut != 1 else ''} "
                                      "that matter least for this job (listed in the changes). Check them, then approve.")
        return RedirectResponse(f"/job/{job_id}?msg={quote(msg)}", status_code=303)

    @app.post("/job/{job_id}/edit")
    async def job_edit(job_id: str, request: Request):
        """Save your edits to the tailored bullets/summary, rebuild the PDF."""
        cn = conn()
        app_row = db.application(cn, job_id)
        if not app_row:
            raise HTTPException(404, "Tailor this job first")
        folder = Path(app_row["folder"])
        data = json.loads((folder / "resume.json").read_text(encoding="utf-8"))
        form = await request.form()
        if "summary" in form:
            data["summary"] = str(form["summary"]).strip()
        for s in data["sections"]:
            for e in s.get("entries", []):
                for b in e["bullets"]:
                    if f"bullet_{b['id']}" in form:
                        b["text"] = str(form[f"bullet_{b['id']}"]).strip()
        (folder / "resume.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        c = cfg()
        if not str(c.get("resume", "")).lower().endswith(".tex"):
            (folder / "resume.tex").write_text(render.to_tex(data), encoding="utf-8")
        msg = "Saved."
        try:
            built = render.compile_pdf(folder / "resume.tex")
            if built is None:
                msg = "Saved. Install Tectonic to get a PDF: brew install tectonic"
            else:
                from . import onepage
                limit, pages = onepage.settings(c), onepage.page_count(built)
                if limit and pages > limit:
                    msg = (f"Saved, but it's now {pages} pages. Shorten or clear a bullet or two to keep it "
                           f"to {limit} page{'s' if limit != 1 else ''}.")
        except Exception as e:
            msg = f"Saved, but the PDF failed: {e}"[:300]
        db.set_approved(cn, job_id, "approve" in form)
        return RedirectResponse(f"/job/{job_id}?msg={quote(msg)}", status_code=303)

    @app.post("/job/{job_id}/apply")
    def job_apply(job_id: str):
        old = sessions.get(job_id)
        if old is not None and old.state in ("opening", "waiting"):
            return RedirectResponse(f"/job/{job_id}", status_code=303)
        c = cfg()
        sess = pipeline.start_apply(conn(), c, job_id, ollama=Ollama(c["ollama_url"]),
                                    headless=bool((c.get("apply") or {}).get("headless", False)))
        sessions[job_id] = sess
        sess.ready.wait(90)   # page open and filled (or failed)
        rep = sess.report
        msg = (f"Couldn't fill it: {rep.error}" if rep and rep.error else
               "The application is open in a browser window. Fix the outlined fields and submit it yourself.")
        return RedirectResponse(f"/job/{job_id}?msg={quote(msg)}", status_code=303)

    @app.post("/job/{job_id}/apply/done")
    def job_apply_done(job_id: str, submitted: str = Form("no")):
        sess = sessions.pop(job_id, None)
        cn = conn()
        if sess is None:
            if submitted == "yes":
                db.set_status(cn, job_id, "applied")
                db.set_application_state(cn, job_id, "submitted")
            return RedirectResponse(f"/job/{job_id}", status_code=303)
        pipeline.finish_apply(cn, sess, submitted == "yes")
        learned = sess.report.learned if sess.report else 0
        msg = ("Marked as applied. " if submitted == "yes" else "Closed. ") + \
              (f"Remembered {learned} of your answers for next time." if learned else "")
        return RedirectResponse(f"/job/{job_id}?msg={quote(msg.strip())}", status_code=303)

    # ---------- hiring contacts (off by default; Settings step 9) ----------

    def _job_or_404(cn, job_id: str) -> dict:
        row = db.get(cn, job_id)
        if row is None:
            raise HTTPException(404, "No such job")
        return dict(row)

    def _to_job(job_id: str, msg: str, anchor: str = "people", extra: str = "") -> RedirectResponse:
        return RedirectResponse(f"/job/{quote(job_id, safe=':')}?msg={quote(msg)}{extra}#{anchor}", status_code=303)

    @app.post("/job/{job_id}/contacts/find")
    def contacts_find(job_id: str, who: str = Form("recruiters"), refresh: str = Form("")):
        cn = conn()
        job = _job_or_404(cn, job_id)
        try:
            out = contacts.find(cn, cfg(), job, who=who, refresh=bool(refresh))
            msg = out["message"]
        except contacts.ContactsError as e:
            msg = str(e)
        return _to_job(job_id, msg)

    @app.post("/job/{job_id}/monid/find")
    def monid_find(job_id: str, who: str = Form("recruiters"), refresh: str = Form("")):
        cn = conn()
        job = _job_or_404(cn, job_id)
        try:
            msg = monid.find(cn, cfg(), job, who=who, refresh=bool(refresh))["message"]
        except contacts.ContactsError as e:
            msg = str(e)
        return _to_job(job_id, msg)

    @app.post("/job/{job_id}/monid/email")
    def monid_email(job_id: str, person: int = Form(...)):
        cn = conn()
        job = _job_or_404(cn, job_id)
        try:
            msg = monid.get_email(cn, cfg(), job["company"], person)["message"]
        except contacts.ContactsError as e:
            msg = str(e)
        return _to_job(job_id, msg)

    @app.post("/job/{job_id}/monid/hide")
    def monid_hide(job_id: str, person: int = Form(...)):
        cn = conn()
        monid.hide(cn, _job_or_404(cn, job_id)["company"], person)
        return _to_job(job_id, "Hidden.")

    @app.post("/job/{job_id}/contacts/verify")
    def contacts_verify(job_id: str, email: str = Form(...)):
        cn = conn()
        job = _job_or_404(cn, job_id)
        try:
            msg = contacts.verify(cn, cfg(), job["company"], email)["message"]
        except contacts.ContactsError as e:
            msg = str(e)
        return _to_job(job_id, msg)

    @app.post("/job/{job_id}/contacts/hide")
    def contacts_hide(job_id: str, email: str = Form(...)):
        cn = conn()
        contacts.hide(cn, _job_or_404(cn, job_id)["company"], email)
        return _to_job(job_id, "Hidden.")

    @app.post("/job/{job_id}/contacts/dnc")
    def contacts_dnc(job_id: str, email: str = Form(...)):
        cn = conn()
        _job_or_404(cn, job_id)
        contacts.mark_do_not_contact(cn, email)
        return _to_job(job_id, "Got it. Scout won't draft emails to that address.")

    @app.post("/job/{job_id}/contacts/forget")
    def contacts_forget(job_id: str):
        cn = conn()
        n = contacts.forget(cn, _job_or_404(cn, job_id)["company"])
        return _to_job(job_id, f"Removed {n} saved contact{'s' if n != 1 else ''} for this company.")

    @app.post("/job/{job_id}/contacts/domain")
    def contacts_domain(job_id: str, domain: str = Form("")):
        cn = conn()
        job = _job_or_404(cn, job_id)
        d = contacts.clean_domain(domain)
        if not d:
            return _to_job(job_id, "That doesn't look like a web address. Try something like example.com.")
        contacts.set_domain(cn, job["company"], d, "you")
        return _to_job(job_id, f"Scout will look up people at {d} for {contacts.company_label(job['company'])}.")

    @app.post("/job/{job_id}/outreach")
    def outreach_new(job_id: str, email: str = Form(...)):
        cn = conn()
        _job_or_404(cn, job_id)
        c = cfg()
        try:
            d = outreach.draft(cn, c, job_id, email, ollama=Ollama(c["ollama_url"]))
        except ValueError as e:
            return _to_job(job_id, str(e))
        msg = "Draft ready. Read it, edit it, then send it yourself from your email."
        if d["dropped"]:
            msg += f" {len(d['dropped'])} sentence(s) were dropped for saying things your resume doesn't."
        return _to_job(job_id, msg, "outreach", f"&draft={d['id']}")

    @app.post("/outreach/{draft_id}/save")
    def outreach_save(draft_id: int, subject: str = Form(""), body: str = Form(""), action: str = Form("save")):
        cn = conn()
        d = outreach.get(cn, draft_id)
        if d is None:
            raise HTTPException(404)
        if action == "delete":
            outreach.delete(cn, draft_id)
            return _to_job(d["job_id"], "Draft deleted.", "outreach")
        outreach.save(cn, draft_id, subject, body)
        if action == "sent":
            outreach.mark_sent(cn, draft_id)
            return _to_job(d["job_id"], "Noted as sent. If there's no reply in a week, one short follow-up is fine.",
                           "outreach")
        return _to_job(d["job_id"], "Saved.", "outreach", f"&draft={draft_id}")

    @app.post("/contacts/test")
    async def contacts_test(request: Request):
        """Test key saves all of step 9 (switch, people per search, key), not just the key."""
        form = await request.form()
        key = str(form.get("hunter_key", "")).strip()
        raw = config_mod.load_raw(config_path)
        ct = raw.get("contacts") if isinstance(raw.get("contacts"), dict) else {}
        hk = ct.get("hunter") if isinstance(ct.get("hunter"), dict) else {}
        had_key = bool(contacts.settings(raw)["key"])
        if "contacts_shown" in form:
            ct["enabled"] = "contacts_enabled" in form
            ct["monid"] = {"enabled": "monid_enabled" in form}
            try:
                ct["per_lookup"] = max(1, min(10, int(form.get("contacts_per_lookup") or 5)))
            except ValueError:
                pass
        if key:   # pasted and pressed Test without saving first
            hk["api_key"] = key
        ct["hunter"] = hk
        raw["contacts"] = ct
        config_mod.save(config_path, raw)
        try:
            acct = contacts.client_for(cfg()).account()
            msg = ("Hunter key works." + (f" {acct['left']:g} of {acct['available']:g} credits left this month."
                                          if acct.get("left") is not None else ""))
            if key and not had_key and not ct.get("enabled"):   # first working key: turn People to reach on
                ct["enabled"] = True
                config_mod.save(config_path, raw)
                msg += " People to reach is now on for every job."
        except contacts.ContactsError as e:
            msg = f"Hunter: {e}"
        return RedirectResponse("/setup?msg=" + quote(msg) + "#contacts", status_code=303)

    @app.get("/job/{job_id}/file/{name}")
    def job_file(job_id: str, name: str):
        if name not in ("resume.pdf", "resume.tex", "changes.md", "resume.json"):
            raise HTTPException(404)
        app_row = db.application(conn(), job_id)
        if not app_row:
            raise HTTPException(404)
        path = Path(app_row["folder"]) / name
        if not path.exists():
            raise HTTPException(404)
        return FileResponse(path, filename=name)

    @app.get("/queue", response_class=HTMLResponse)
    def queue_page(request: Request):
        if not configured():
            return RedirectResponse("/setup", status_code=303)
        cn = conn()
        c = cfg()
        try:
            learning = feedback.progress(cn, c)
        except Exception:  # never let the numbers break the page
            log.exception("learning progress failed")
            learning = None
        approvals.expire(cn)
        asks = [{**dict(r), "lines": approvals.summary_lines(cn, r)} for r in approvals.pending(cn)]
        return page(request, "queue.html", nav="queue", queue=[dict(r) for r in auto.queue(cn)], learning=learning,
                    log=[dict(r) for r in auto.log_rows(cn)], summary=auto.summary(cn), asks=asks,
                    bands=approvals.rate_by_band(cn), mode=approvals.mode(c), linked=telegram.linked(c),
                    auto_cfg=c.get("auto") or {}, sent_today=auto.sent_today(cn))

    @app.post("/approvals/{approval_id}/apply")
    def approval_apply(approval_id: int, nonce: str = Form("")):
        cn = conn()
        row = approvals.get(cn, approval_id)
        if row is None or row["state"] != "pending" or row["nonce"] != nonce:
            return RedirectResponse("/queue?msg=" + quote("That request was already handled."), status_code=303)
        c = cfg()

        def work():
            with browser_lock:
                out = approvals.apply(db.connect(c["database"]), c, approval_id, nonce, via="dashboard",
                                      ollama=Ollama(c["ollama_url"]))
            log.info("approval %s from the dashboard: %s", approval_id, out["message"])

        if schedule:
            threading.Thread(target=work, daemon=True).start()
        return RedirectResponse("/queue?msg=" + quote("Sending. Reload in a minute to see the result."), status_code=303)

    @app.post("/approvals/{approval_id}/skip")
    def approval_skip(approval_id: int, nonce: str = Form("")):
        out = approvals.skip(conn(), approval_id, nonce, via="dashboard")
        return RedirectResponse("/queue?msg=" + quote(out["message"]), status_code=303)

    @app.post("/telegram/pair")
    async def telegram_pair(request: Request):
        token = str((await request.form()).get("telegram_token", "")).strip()
        if token:     # pasted and pressed Link without saving first
            raw = config_mod.load_raw(config_path)
            tg = raw.setdefault("telegram", {})
            if token != tg.get("bot_token"):
                tg["bot_token"], tg["chat_id"] = token, None
                config_mod.save(config_path, raw)
        try:
            out = telegram.start_pairing(conn(), cfg())
        except telegram.TelegramError as e:
            return RedirectResponse("/setup?msg=" + quote(f"Telegram: {e}") + "#telegram", status_code=303)
        return RedirectResponse(f"/setup?pair={quote(out['link'] or '')}#telegram", status_code=303)

    @app.post("/telegram/test")
    def telegram_test():
        ok = telegram.say(cfg(), "Scout is linked. Jobs to approve will show up here.")
        msg = "Sent a test message to your phone." if ok else "Couldn't send. Check the token and link your phone first."
        return RedirectResponse("/setup?msg=" + quote(msg) + "#telegram", status_code=303)

    @app.post("/telegram/unlink")
    def telegram_unlink():
        raw = config_mod.load_raw(config_path)
        raw.setdefault("telegram", {})["chat_id"] = None
        config_mod.save(config_path, raw)
        return RedirectResponse("/setup?msg=" + quote("Unlinked. Scout won't message your phone.") + "#telegram",
                                status_code=303)

    @app.post("/run")
    def run_now():
        start_background()
        return RedirectResponse("/?msg=" + quote("running"), status_code=303)

    @app.post("/titles/add")
    def titles_add(title: str = Form(...)):
        """Start collecting jobs with this title too (from the search bar)."""
        title = " ".join(title.split())[:60]
        if title:
            raw = config_mod.load_raw(config_path)
            prof = raw.setdefault("profile", {})
            titles = list(prof.get("target_titles") or [])
            if title.lower() not in {t.lower() for t in titles}:
                titles.append(title)
                prof["target_titles"] = titles
                config_mod.save(config_path, raw)
            start_background()
        msg = f"Now also looking for “{title}” jobs. Searching now; results show up in a minute. You can change your titles in Settings."
        return RedirectResponse("/?q=" + quote(title) + "&msg=" + quote(msg), status_code=303)

    @app.post("/titles/remove")
    def titles_remove(title: str = Form(...)):
        raw = config_mod.load_raw(config_path)
        prof = raw.setdefault("profile", {})
        titles = [t for t in (prof.get("target_titles") or []) if t.lower() != title.strip().lower()]
        if len(titles) != len(prof.get("target_titles") or []):
            prof["target_titles"] = titles
            config_mod.save(config_path, raw)
        return RedirectResponse("/?msg=" + quote(f"Stopped looking for “{title.strip()}” jobs. Jobs already found stay on the board."),
                                status_code=303)

    # ---------- Ask Scout ----------

    @app.get("/assistant/ready")
    def assistant_ready():
        """Checked when the chat opens, so a missing model shows up right away."""
        c = cfg()
        model = (c.get("assistant") or {}).get("model") or (c.get("deep") or {}).get("model", "qwen2.5:7b")
        return assistant.readiness(Ollama(c["ollama_url"]), model)

    @app.post("/assistant")
    async def assistant_turn(request: Request):
        body = await request.json()
        c = cfg()
        model = (c.get("assistant") or {}).get("model") or (c.get("deep") or {}).get("model", "qwen2.5:7b")
        try:
            resume_text = load_resume(c["resume"])
        except Exception:
            resume_text = ""
        job_id = str(body.get("job_id") or "") or None
        history = body.get("history") if isinstance(body.get("history"), list) else []
        return assistant.ask(Ollama(c["ollama_url"]), model, conn(), c, resume_text,
                             str(body.get("message") or ""), history, job_id)

    @app.post("/assistant/stream")
    async def assistant_stream(request: Request):
        """The same turn as /assistant, sent as lines of JSON while the model writes (newest Ask Scout)."""
        body = await request.json()
        c = cfg()
        model = (c.get("assistant") or {}).get("model") or (c.get("deep") or {}).get("model", "qwen2.5:7b")
        try:
            resume_text = load_resume(c["resume"])
        except Exception:
            resume_text = ""
        job_id = str(body.get("job_id") or "") or None
        history = body.get("history") if isinstance(body.get("history"), list) else []

        def lines():
            for ev in assistant.ask_stream(Ollama(c["ollama_url"]), model, conn(), c, resume_text,
                                           str(body.get("message") or ""), history, job_id):
                yield json.dumps(ev) + "\n"
        return StreamingResponse(lines(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/assistant/feedback")
    async def assistant_feedback(request: Request):
        """Good answer / Wrong (with an optional correction) under an Ask Scout answer."""
        body = await request.json()
        try:
            turn = int(body.get("turn_id"))
            ok = feedback.vote(conn(), turn, int(body.get("vote")), str(body.get("correction") or ""))
        except (TypeError, ValueError):
            raise HTTPException(400, "turn_id and vote (1 or -1) are needed")
        if not ok:
            raise HTTPException(404, "That answer isn't in Scout's log any more")
        return {"ok": True}

    @app.get("/learning")
    def learning():
        """How Scout is learning from you (the same numbers as python -m jobhunt progress)."""
        return feedback.progress(conn(), cfg())

    @app.get("/status")
    def status():
        return {
            "running": state.running,
            "last_run": state.last_run.isoformat(timespec="minutes") if state.last_run else None,
            "last_message": state.last_message,
            "next_run": state.next_run.isoformat(timespec="minutes") if state.next_run else None,
            "restart_needed": _code_stamp() > started_code,
        }

    # ---------- resume ----------

    @app.get("/resume", response_class=HTMLResponse)
    def resume_page(request: Request):
        if not configured():
            return RedirectResponse("/setup", status_code=303)
        data = pipeline.load_structured_resume(cfg())
        return page(request, "resume.html", resume_json=json.dumps(data, indent=2, ensure_ascii=False),
                    resume=data, path=str(pipeline.resume_json_path(cfg())), nav="resume",
                    versions=resumes.list_all(config_path.parent, cfg()["resume"]))

    @app.post("/resume/upload")
    async def resume_upload(resume_file: UploadFile, back: str = Form("/resume")):
        back = back if back.startswith("/") and not back.startswith("//") else "/resume"
        sep = "&" if "?" in back else "?"
        try:
            dest = resumes.add(config_path.parent, resume_file.filename or "", await resume_file.read())
            load_resume(dest)  # make sure it can be read before switching to it
        except Exception as e:
            return RedirectResponse(back + sep + "msg=" + quote(f"Couldn't add that resume: {e}"[:300]), status_code=303)
        use_resume(config_mod.load_raw(config_path), dest)
        start_background(fetch=False, rescore=True)
        return RedirectResponse("/resume?msg=" + quote(f"Added {dest.name} and switched to it. Re-scoring your jobs now."),
                                status_code=303)

    @app.post("/resume/use")
    def resume_use(path: str = Form(...)):
        try:
            new = resumes.resolve(config_path.parent, path)
        except ValueError as e:
            return RedirectResponse("/resume?msg=" + quote(str(e)), status_code=303)
        if Path(cfg()["resume"]).resolve() != new:
            use_resume(config_mod.load_raw(config_path), new)
            start_background(fetch=False, rescore=True)
        return RedirectResponse("/resume?msg=" + quote(f"Now using {new.name}. Re-scoring your jobs."), status_code=303)

    @app.post("/resume/remove")
    def resume_remove(path: str = Form(...)):
        try:
            p = resumes.resolve(config_path.parent, path)
        except ValueError as e:
            return RedirectResponse("/resume?msg=" + quote(str(e)), status_code=303)
        if p == Path(cfg()["resume"]).resolve():
            return RedirectResponse("/resume?msg=" + quote("That's the one in use. Switch to another first."), status_code=303)
        if not p.is_relative_to(resumes.folder(config_path.parent).resolve()):
            return RedirectResponse("/resume?msg=" + quote("Only uploaded versions can be removed here."), status_code=303)
        resumes.remove(config_path.parent, p)
        return RedirectResponse("/resume?msg=" + quote(f"Removed {p.name} from the list."), status_code=303)

    @app.post("/resume")
    def resume_save(resume_json: str = Form(...), action: str = Form("save")):
        path = pipeline.resume_json_path(cfg())
        if action == "reparse":
            path.unlink(missing_ok=True)
            pipeline.load_structured_resume(cfg())
            return RedirectResponse("/resume?msg=" + quote("Re-read your resume file."), status_code=303)
        try:
            data = json.loads(resume_json)
            assert isinstance(data.get("sections"), list)
        except Exception:
            return RedirectResponse("/resume?msg=" + quote("That isn't valid resume JSON; nothing was saved."), status_code=303)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return RedirectResponse("/resume?msg=" + quote("Saved."), status_code=303)

    # ---------- setup ----------

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page(request: Request):
        raw = config_mod.load_raw(config_path)
        try:
            suggested = pipeline.applicant_profile({**config_mod.load(config_path), "applicant": {}}) if configured() else {}
            if suggested.get("full_name"):
                parts = suggested["full_name"].split()
                suggested.setdefault("first_name", parts[0])
                suggested.setdefault("last_name", parts[-1] if len(parts) > 1 else "")
        except Exception:
            suggested = {}
        tg = telegram.settings(raw)
        cs = contacts.settings(raw)
        return page(request, "setup.html", ct={"enabled": cs["enabled"], "has_key": bool(cs["key"]),
                                               "per_lookup": cs["per_lookup"], "signup": contacts.SIGNUP,
                                               "monid_on": monid.enabled(raw), "monid_installed": bool(monid.command()),
                                               "monid_signup": monid.SIGNUP}, raw=raw, has_config=config_path.exists(),
                    applicant=raw.get("applicant") or {}, suggested=suggested,
                    resume_ok=configured(), nav="setup", mode=approvals.mode(raw),
                    tg={"has_token": bool(tg["token"]), "linked": bool(tg["token"] and tg["chat_id"]),
                        "pair": request.query_params.get("pair", "")})

    @app.post("/setup")
    async def setup_save(request: Request):
        form = await request.form()
        raw = config_mod.load_raw(config_path)
        lines = lambda k: [x.strip() for x in str(form.get(k, "")).replace(",", "\n").splitlines() if x.strip()]  # noqa: E731
        prof = raw.setdefault("profile", {})
        prof["target_titles"] = lines("target_titles")
        prof["exclude_titles"] = lines("exclude_titles")
        prof["locations"] = lines("locations")
        prof["remote_ok"] = "remote_ok" in form
        prof["level"] = str(form.get("level", "entry"))
        try:
            prof["years_experience"] = float(form.get("years_experience") or 0)
        except ValueError:
            prof["years_experience"] = 0
        if "max_posted_days" in form:
            try:
                prof["max_posted_days"] = max(0, int(float(form.get("max_posted_days") or 0)))
            except ValueError:
                prof["max_posted_days"] = 90
        src = raw.get("sources") or {}
        for s in ("greenhouse", "lever", "ashby"):
            src[s] = lines(f"src_{s}")
        if "src_careers" in form:  # keep any selectors set for a page in config.yaml
            old = {(e if isinstance(e, str) else (e or {}).get("url")): e for e in (src.get("careers") or []) if e}
            src["careers"] = [old.get(u, u) for u in lines("src_careers")]
        adz = src.get("adzuna") if isinstance(src.get("adzuna"), dict) else {}
        adz.update(app_id=str(form.get("adzuna_app_id", "")).strip() or None,
                   app_key=str(form.get("adzuna_app_key", "")).strip() or None)
        usa = src.get("usajobs") if isinstance(src.get("usajobs"), dict) else {}
        usa.update(api_key=str(form.get("usajobs_api_key", "")).strip() or None,
                   email=str(form.get("usajobs_email", "")).strip() or None)
        spy = src.get("jobspy") if isinstance(src.get("jobspy"), dict) else {}
        spy["enabled"] = "jobspy_enabled" in form
        if "keyless_shown" in form:   # free sites with no key: on unless unticked
            for name in ("himalayas", "themuse", "jobicy"):
                opts = src.get(name) if isinstance(src.get(name), dict) else {}
                opts["enabled"] = f"{name}_enabled" in form
                src[name] = opts
        if "directory_shown" in form:
            d = src.get("directory") if isinstance(src.get("directory"), dict) else {}
            d["enabled"] = "directory_enabled" in form
            src["directory"] = d
        src.update(adzuna=adz, usajobs=usa, jobspy=spy)
        raw["sources"] = src
        ap = raw.get("applicant") or {}
        for key in ("first_name", "last_name", "email", "phone", "linkedin", "github", "website", "location",
                    "school", "degree", "major", "graduation", "salary_expectation"):
            if f"ap_{key}" in form:
                ap[key] = str(form.get(f"ap_{key}", "")).strip() or None
        for key in ("work_authorized", "needs_sponsorship"):
            if f"ap_{key}" in form:
                v = str(form.get(f"ap_{key}"))
                ap[key] = True if v == "yes" else False if v == "no" else None
        if "ap_email" in form:  # the applicant section was on the page
            ap["eeo"] = {**(ap.get("eeo") or {}), "default": "decline" if "ap_eeo_decline" in form else "ask"}
        raw["applicant"] = ap
        if "learn_form" in form:  # one switch: retrain after each run and use the winner
            on = "learn_enabled" in form
            raw.setdefault("learning", {})["auto"] = on
            raw.setdefault("scoring", {})["learned"] = on
        auto = raw.setdefault("auto", {})
        if "auto_mode" in form:
            m = str(form.get("auto_mode"))
            auto["mode"] = m if m in approvals.MODES else "off"
            auto["enabled"] = auto["mode"] == "auto"     # older versions read this
            auto["min_score"] = int(form.get("auto_min_score") or 85)
            auto["daily_cap"] = int(form.get("auto_daily_cap") or 10)
            auto["ask_hours"] = int(form.get("auto_ask_hours") or 48)
        if "cover_shown" in form:
            raw.setdefault("cover_letter", {})["enabled"] = "cover_enabled" in form
        if "contacts_shown" in form:
            ct = raw.get("contacts") if isinstance(raw.get("contacts"), dict) else {}
            ct["enabled"] = "contacts_enabled" in form
            ct["monid"] = {"enabled": "monid_enabled" in form}
            try:
                ct["per_lookup"] = max(1, min(10, int(form.get("contacts_per_lookup") or 5)))
            except ValueError:
                ct["per_lookup"] = 5
            hk = ct.get("hunter") if isinstance(ct.get("hunter"), dict) else {}
            key = str(form.get("hunter_key", "")).strip()
            if key:                          # empty keeps the saved key (the field never shows it)
                hk["api_key"] = key
            if "hunter_forget" in form:
                hk["api_key"] = None
            ct["hunter"] = hk
            raw["contacts"] = ct
        if "telegram_shown" in form:
            tg = raw.setdefault("telegram", {})
            token = str(form.get("telegram_token", "")).strip()
            if token:                        # empty keeps the saved token (the field never shows it)
                if token != tg.get("bot_token"):
                    tg["chat_id"] = None     # a new bot: link your phone again
                tg["bot_token"] = token
            if "telegram_forget" in form:
                tg["bot_token"], tg["chat_id"] = None, None

        rescore = False
        upload = form.get("resume_file")
        if isinstance(upload, UploadFile) or hasattr(upload, "filename"):
            if upload.filename:
                try:
                    dest = resumes.add(config_path.parent, upload.filename, await upload.read())
                except ValueError as e:
                    return RedirectResponse("/setup?msg=" + quote(str(e)), status_code=303)
                config_mod.save(config_path, raw)
                use_resume(raw, dest)  # each version keeps its own resume.json
                rescore = True
        config_mod.save(config_path, raw)
        try:
            load_resume(config_mod.load(config_path)["resume"])
        except Exception as e:
            return RedirectResponse("/setup?msg=" + quote(f"Saved, but your resume couldn't be read: {e}"[:300]), status_code=303)
        start_background(rescore=rescore)
        return RedirectResponse("/?msg=" + quote("saved"), status_code=303)

    return app


BOARD_CARDS = 24  # cards shown per column; the column header links to the rest


PER_PAGE = 100   # jobs per page on a list like All new


def _board(jobs: list[dict]) -> list[dict]:
    """Split jobs into the board's columns: New, Saved, Tailored, Applied."""
    cols = {k: [] for k in ("new", "saved", "tailored", "applied")}
    for j in jobs:
        if j["status"] == "applied":
            cols["applied"].append(j)
        elif j.get("tailored_folder"):
            cols["tailored"].append(j)
        elif j["status"] == "saved":
            cols["saved"].append(j)
        else:
            cols["new"].append(j)
    meta = {"new": ("New", "/?status=new"), "saved": ("Saved", "/?status=saved"),
            "tailored": ("Tailored", "/queue"), "applied": ("Applied", "/?status=applied")}
    return [{"key": k, "name": meta[k][0], "more": meta[k][1], "total": len(v), "jobs": v[:BOARD_CARDS]}
            for k, v in cols.items()]


def _hue(name: str) -> str:
    """A steady two-tone gradient per company, for its avatar."""
    h = sum(ord(c) * (i + 1) for i, c in enumerate((name or "?").lower())) % 360
    return f"linear-gradient(135deg, hsl({h} 70% 55%), hsl({(h + 40) % 360} 70% 45%))"


def _ago(iso: str | None) -> str:
    if not iso:
        return "recently"
    try:
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return str(iso)[:10]
    now = datetime.now(t.tzinfo) if t.tzinfo else datetime.now()
    secs = max(0, (now - t).total_seconds())
    for unit, n in (("y", 31536000), ("mo", 2592000), ("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= n:
            return f"{int(secs // n)}{unit} ago"
    return "just now"


def _tidy(text: str) -> str:
    """Postings often put a blank line between every bullet; drop those."""
    import re
    return re.sub(r"\n\s*\n(?=\s*- )", "\n", (text or "").strip())


def _code_stamp() -> float:
    """Newest change time of Scout's own code files."""
    here = Path(__file__).parent
    return max((p.stat().st_mtime for p in here.rglob("*.py")), default=0.0)


def _company(board: str) -> str:
    return assistant.company_name(board)


def serve(config_path: str = "config.yaml", host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    import uvicorn

    url = f"http://localhost:{port}"
    print(f"\n  Scout is running at {url}\n"
          "  Keep this window open while you use it. Press Ctrl+C to stop.\n"
          "  Next time, just run ./start.sh (or start.bat) again.\n", flush=True)
    if open_browser:
        import webbrowser

        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    uvicorn.run(create_app(config_path), host=host, port=port, log_level="warning")
