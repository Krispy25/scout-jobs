"""What Scout lets Claude do, through the optional MCP server (mcp_server.py).

Claude is the brain: it reads jobs and the resume, writes careful reviews and
the tailored wording. Scout is the hands: it fetches and fast-scores jobs,
checks Claude's rewrites for anything invented, builds the PDF, keeps
everything in the local database, and fills applications in the dashboard.

Plain Python so it's easy to test without MCP installed.
"""

from __future__ import annotations

import copy
import functools
import json
import os
import threading
from urllib.parse import quote

from pathlib import Path

from . import auto, db, pipeline, resumes
from . import config as config_mod
from . import resume_struct as rs
from .llm import Ollama
from .resume import load_resume

STATUSES = ("new", "saved", "applied", "hidden")
MAX_DESCRIPTION = 15000


def _locked(fn):
    """One call at a time: the MCP server may run calls on different threads."""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


def _summary(row) -> dict:
    d = json.loads(row["score_details"] or "{}")
    keys = row.keys()
    return {
        "id": row["id"],
        "title": row["title"],
        "company": row["company"],
        "location": row["location"],
        "remote": bool(row["remote"]),
        "fast_score": row["score"],
        "review_score": row["deep_score"],
        "status": row["status"],
        "first_seen": row["first_seen"],
        "missing_required": d.get("missing_required", []),
        "tailored": bool(row["tailored_folder"]) if "tailored_folder" in keys else None,
        "url": row["url"],
    }


# settings Claude may change: dotted path -> expected type(s)
EDITABLE = {
    "brain": str,
    "profile.target_titles": list, "profile.exclude_titles": list, "profile.locations": list,
    "profile.remote_ok": bool, "profile.level": str, "profile.years_experience": (int, float),
    "sources.greenhouse": list, "sources.lever": list, "sources.ashby": list, "sources.careers": list,
    "sources.directory.enabled": bool, "sources.himalayas.enabled": bool, "sources.themuse.enabled": bool,
    "sources.jobicy.enabled": bool,
    "auto.enabled": bool, "auto.mode": str, "auto.min_score": (int, float), "auto.daily_cap": int,
    "auto.ask_hours": (int, float), "cover_letter.enabled": bool,
    "server.every_minutes": int,
    "contacts.enabled": bool, "contacts.per_lookup": int, "contacts.monid.enabled": bool,
    "learning.auto": bool, "scoring.learned": bool, "learning.log": bool,
}
APPLICANT_KEYS = ("first_name", "last_name", "email", "phone", "linkedin", "github", "website",
                  "location", "school", "degree", "major", "graduation", "work_authorized",
                  "needs_sponsorship", "salary_expectation")


def _blocking(fields: list[dict]) -> list[dict]:
    """Fields that stop a submit: required and empty, or holding a guess the user
    hasn't OK'd. Optional fields left empty don't block."""
    return [f for f in fields if f["status"] == "needs you"
            and (f["required"] or f["value"] not in (None, "", []))]


def _field_rows(answers) -> list[dict]:
    """The form, field by field, for Claude to read out and fill."""
    rows = []
    for n, a in enumerate(answers):
        f = a.field
        value = a.value
        if f.type == "file":
            value = Path(str(value)).name if value else None
        rows.append({
            "n": n, "label": f.label or f.name, "type": f.type, "required": f.required,
            "options": f.options[:40], "value": value,
            "status": "filled" if a.sure else "needs you",
            "filled_from": a.source, "sensitive": a.sensitive, "note": a.note,
        })
    return rows


class ScoutTools:
    def __init__(self, cfg: dict, conn=None, ollama: Ollama | None = None, client=None,
                 config_path: str | Path | None = None):
        self.cfg = cfg
        self.config_path = Path(config_path) if config_path else None
        self.sessions: dict = {}   # job id -> open ApplySession
        self.conn = conn or db.connect(cfg["database"])
        self.ollama = ollama
        self.client = client  # httpx client for fetching; None = the real network
        self._lock = threading.RLock()

    def _row(self, job_id: str):
        row = db.get(self.conn, job_id)
        if row is None:
            raise ValueError(f"No job with id {job_id!r}. Use search_jobs to see job ids.")
        return row

    def dashboard_url(self, path: str = "") -> str:
        port = os.environ.get("SCOUT_PORT") or (self.cfg.get("server") or {}).get("port") or 8765
        return f"http://localhost:{port}{path}"

    @_locked
    def refresh_jobs(self) -> dict:
        rep = pipeline.fetch(self.conn, self.cfg, client=self.client)
        resume = load_resume(self.cfg["resume"])
        scored, backend = pipeline.score(self.conn, self.cfg, resume, ollama=self.ollama)
        return {
            "fetched": rep.fetched,
            "matching_titles_and_locations": rep.kept,
            "new": rep.new,
            "closed": rep.closed,
            "scored": scored,
            "scoring_backend": backend,
            "skipped_boards": rep.skipped_boards,
        }

    @_locked
    def search_jobs(self, text: str = "", min_score: float = 0, status: str = "",
                    remote_only: bool = False, sort: str = "score", limit: int = 20,
                    offset: int = 0) -> list[dict]:
        if status and status not in STATUSES:
            raise ValueError(f"status must be empty or one of {', '.join(STATUSES)}")
        if sort not in ("score", "new", "posted"):
            raise ValueError("sort must be score, new or posted")
        rows = db.search(self.conn, min_score=float(min_score), status=status or None, text=text,
                         remote_only=remote_only, sort=sort, limit=max(1, min(int(limit), 100)),
                         offset=max(0, int(offset)))
        return [_summary(r) for r in rows]

    @_locked
    def get_job(self, job_id: str) -> dict:
        row = self._row(job_id)
        out = _summary(row)
        desc = row["description"] or ""
        out["description"] = desc if len(desc) <= MAX_DESCRIPTION else desc[:MAX_DESCRIPTION] + "\n[...trimmed]"
        out["apply_url"] = row["apply_url"]
        out["posted_at"] = row["posted_at"]
        out["fast_score_breakdown"] = json.loads(row["score_details"] or "{}")
        out["review"] = json.loads(row["deep_details"] or "null")
        app = db.application(self.conn, row["id"])
        out["application"] = dict(app) if app else None
        out["open_in_scout"] = self.dashboard_url(f"/job/{quote(row['id'], safe=':')}")
        return out

    @_locked
    def get_profile(self) -> dict:
        p = self.cfg.get("profile") or {}
        resume = pipeline.load_structured_resume(self.cfg)
        return {
            "resume_text": rs.to_text(resume) or load_resume(self.cfg["resume"]),
            "bullets_by_id": rs.bullets(resume),
            "summary": resume.get("summary") or "",
            "target_titles": p.get("target_titles", []),
            "locations": p.get("locations", []),
            "remote_ok": p.get("remote_ok", True),
            "level": p.get("level"),
            "years_experience": p.get("years_experience"),
        }

    @_locked
    def save_review(self, job_id: str, score: float, verdict: str, strengths: list[str] | None = None,
                    gaps: list[str] | None = None, highlight: list[str] | None = None) -> dict:
        row = self._row(job_id)
        score = float(score)
        if not 0 <= score <= 100:
            raise ValueError("score must be between 0 and 100")
        details = {
            "model": "claude",
            "verdict": str(verdict)[:400],
            "strengths": [str(x) for x in (strengths or [])][:4],
            "gaps": [str(x) for x in (gaps or [])][:4],
            "highlight": [str(x) for x in (highlight or [])][:3],
        }
        db.save_deep(self.conn, row["id"], score, details)
        return {"saved": True, "id": row["id"], "review_score": score}

    @_locked
    def set_job_status(self, job_id: str, status: str) -> dict:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        row = self._row(job_id)
        db.set_status(self.conn, row["id"], status, by="claude")
        return {"id": row["id"], "status": status}

    @_locked
    def tailor_resume(self, job_id: str, bullet_rewrites: dict[str, str] | None = None,
                      summary: str | None = None, pdf: bool = True) -> dict:
        row = self._row(job_id)
        rewrites = {"summary": summary, "bullets": bullet_rewrites or {}}
        made = pipeline.tailor_job(self.conn, self.cfg, row["id"], pdf=pdf, rewrites=rewrites)
        res = made["result"]
        return {
            "folder": made["folder"],
            "pdf": made["pdf"],
            "tex": made["tex"],
            "pdf_problem": made["pdf_problem"],
            "pages": made.get("pages"),
            "left_out_to_fit_one_page": [c["text"] for c in made.get("cut_to_fit") or []],
            "changes_applied": len(res.changes),
            "blocked_rewrites": [{"where": c.where, "tried": c.after, "why": c.why} for c in res.rejected],
            "gaps_not_added": res.gaps,
            "review_in_scout": self.dashboard_url(f"/job/{quote(row['id'], safe=':')}"),
        }

    # ---------- applying ----------

    def _open(self, job_id: str):
        row = self._row(job_id)
        s = self.sessions.get(row["id"])
        if s is None or s.state != "waiting":
            raise ValueError("That application isn't open. Call start_application first.")
        return row, s

    def _application_view(self, row, s) -> dict:
        rep = s.report
        fields = _field_rows(s.answers)
        return {
            "id": row["id"], "title": row["title"], "company": row["company"],
            "filled": rep.filled, "needs_you": [f for f in fields if f["status"] == "needs you"],
            "blocking_submit": [f["n"] for f in _blocking(fields)],
            "captcha": rep.captcha, "sensitive_kinds": rep.sensitive, "fields": fields,
        }

    @_locked
    def start_application(self, job_id: str, show_browser: bool = True) -> dict:
        row = self._row(job_id)
        old = self.sessions.get(row["id"])
        if old is not None and old.state == "waiting":
            return self._application_view(row, old)
        local = self.ollama if str(self.cfg.get("brain") or "ollama").lower() != "claude" else None
        s = pipeline.start_apply(self.conn, self.cfg, row["id"], ollama=local, headless=not show_browser)
        s.ready.wait(120)
        if s.report is None or s.report.error or s.state != "waiting":
            err = (s.report.error if s.report else None) or "the form didn't open in time"
            s.finish(submit=False, timeout=10)
            raise ValueError(f"Couldn't open the application: {err}")
        self.sessions[row["id"]] = s
        return self._application_view(row, s)

    @_locked
    def answer_fields(self, job_id: str, answers: dict[str, object]) -> dict:
        row, s = self._open(job_id)
        values = {}
        for k, v in (answers or {}).items():
            n = int(k)
            if not 0 <= n < len(s.answers):
                raise ValueError(f"No field number {n}; field numbers are 0-{len(s.answers) - 1}")
            values[n] = v
        s.set_answers(values)
        return self._application_view(row, s)

    @_locked
    def submit_application(self, job_id: str, user_confirmed: bool = False) -> dict:
        row, s = self._open(job_id)
        if not user_confirmed:
            raise ValueError("Show the user the filled form and get a clear yes for this job, "
                             "then call again with user_confirmed=true.")
        rep = s.report
        if rep.captcha:
            raise ValueError("The form has a CAPTCHA. The user has to solve it and press Submit in the "
                             "browser window, then call close_application with submitted_myself=true.")
        fields = _field_rows(s.answers)
        open_fields = _blocking(fields)
        if open_fields:
            names = "; ".join(f"{f['n']}: {f['label'][:60]}" for f in open_fields[:8])
            raise ValueError("These fields still need the user's answer (or their OK on the guess, sent back "
                             f"with answer_fields): {names}")
        left_empty = [f["label"] for f in fields if f["status"] == "needs you" and f not in open_fields]
        s.finish(submit=True)
        self.sessions.pop(row["id"], None)
        if s.submit_clicked:
            db.set_status(self.conn, row["id"], "applied", by="claude")
            db.set_application_state(self.conn, row["id"], "submitted", "sent from Claude", how="claude",
                                     confirmation=s.confirmation)
            return {"submitted": True, "id": row["id"], "optional_left_empty": left_empty,
                    "learned_answers": s.report.learned if s.report else 0}
        db.set_application_state(self.conn, row["id"], "filled",
                                 "Submit was clicked from Claude but no confirmation showed")
        return {"submitted": False, "id": row["id"],
                "why": "Submit was clicked but the page didn't confirm it. Check your email for a "
                       "confirmation, or open the job and apply again."}

    @_locked
    def close_application(self, job_id: str, submitted_myself: bool = False) -> dict:
        row = self._row(job_id)
        s = self.sessions.pop(row["id"], None)
        if s is None:
            if submitted_myself:
                db.set_status(self.conn, row["id"], "applied")
                db.set_application_state(self.conn, row["id"], "submitted", "sent by you")
            return {"closed": False, "marked_applied": bool(submitted_myself)}
        pipeline.finish_apply(self.conn, s, submitted_myself)
        return {"closed": True, "marked_applied": bool(submitted_myself),
                "learned_answers": s.report.learned if s.report else 0}

    @_locked
    def list_applications(self) -> dict:
        waiting = auto.queue(self.conn)
        sent = auto.log_rows(self.conn, limit=50)
        return {
            "open_now": [{"id": k, "state": v.state} for k, v in self.sessions.items()],
            "waiting_on_you": [{"id": r["id"], "title": r["title"], "company": r["company"],
                                "state": r["app_state"], "note": r["app_note"]} for r in waiting],
            "sent": [{"id": r["id"], "title": r["title"], "company": r["company"],
                      "applied_at": r["applied_at"], "note": r["app_note"]} for r in sent],
        }

    @_locked
    def list_approvals(self) -> dict:
        """Filled forms waiting for the user's Apply or Skip ("Ask me first")."""
        from . import approvals
        approvals.expire(self.conn)
        out = []
        for r in approvals.pending(self.conn):
            s = approvals.summary_lines(self.conn, r)
            out.append({"approval_id": r["id"], "job_id": r["job_id"], "state": r["state"],
                        "expires_at": r["expires_at"], **s})
        return {"mode": approvals.mode(self.cfg), "waiting": out}

    @_locked
    def answer_approval(self, approval_id: int, action: str, user_confirmed: bool = False) -> dict:
        from . import approvals
        if action == "skip":
            return dict(approvals.skip(self.conn, approval_id, via="claude"))
        if action != "apply":
            raise ValueError('action is "apply" or "skip"')
        if not user_confirmed:
            raise ValueError("Show the user this request (list_approvals) and get a clear yes for this job, "
                             "then call again with user_confirmed=true.")
        return dict(approvals.apply(self.conn, self.cfg, approval_id, via="claude", by="claude",
                                    ollama=self.ollama))

    @_locked
    def application_log(self, limit: int = 50) -> dict:
        rows = auto.log_rows(self.conn, limit=int(limit))
        return {"sent": [{"id": r["id"], "title": r["title"], "company": r["company"],
                          "applied_at": r["applied_at"], "how": r["how"] or "you",
                          "confirmation": r["confirmation"]} for r in rows]}

    @_locked
    def find_contacts(self, job_id: str, who: str = "recruiters", refresh: bool = False) -> dict:
        from . import contacts
        row = self._row(job_id)
        try:
            out = contacts.find(self.conn, self.cfg, dict(row), who=who, refresh=bool(refresh))
        except contacts.ContactsError as e:
            return {"error": str(e)}
        keep = ("name", "position", "email", "badge_text", "badge_help", "confidence", "where", "first_source")
        return {"company": contacts.company_label(row["company"]), "message": out["message"],
                "credits_used": out["credits_used"], "from_cache": out["from_cache"],
                "people": [{k: p.get(k) for k in keep} for p in out["people"] if p["email"]
                           not in contacts.do_not_contact(self.conn)],
                "in_the_posting": contacts.posting_emails(row["description"] or ""),
                "note": "Scout never emails these people. Offer the user a draft (draft_outreach) that "
                        "they read and send themselves, one person at a time."}

    @_locked
    def find_people_free(self, job_id: str, who: str = "recruiters", refresh: bool = False) -> dict:
        from . import contacts, monid
        row = self._row(job_id)
        try:
            out = monid.find(self.conn, self.cfg, dict(row), who=who, refresh=bool(refresh))
        except contacts.ContactsError as e:
            return {"error": str(e)}
        return {"company": contacts.company_label(row["company"]), "message": out["message"],
                "people": [{"person_id": p["id"], "name": p["name"], "title": p["title"],
                            "works_at": p["at_company"], "same_company": bool(p["same"]), "location": p["location"],
                            "linkedin": p["linkedin"]} for p in out["people"]],
                "emails_left_today": monid.left_today(self.conn, "email")}

    @_locked
    def get_person_email(self, job_id: str, person_id: int) -> dict:
        from . import contacts, monid
        row = self._row(job_id)
        try:
            out = monid.get_email(self.conn, self.cfg, row["company"], person_id)
        except contacts.ContactsError as e:
            return {"error": str(e)}
        c = next((c for c in contacts.stored(self.conn, row["company"]) if c["email"] == out["email"]), None)
        return {**out, "how_sure": c["badge_help"] if c else None,
                "note": "Scout never emails these people. Offer the user a draft (draft_outreach)."}

    @_locked
    def draft_outreach(self, job_id: str, email: str) -> dict:
        from . import outreach
        self._row(job_id)
        d = outreach.draft(self.conn, self.cfg, job_id, email, ollama=self.ollama)
        return {"draft_id": d["id"], "to": d["email"], "subject": d["subject"], "body": d["body"],
                "written_by": d["by"], "dropped_by_checks": d["dropped"],
                "open_on_job_page": self.dashboard_url(f"/job/{quote(job_id, safe=':')}?draft={d['id']}#outreach"),
                "note": "This is a draft only. Show it to the user; they edit and send it from their own "
                        "email. There is no tool to send it."}

    @_locked
    def daily_summary(self, hours: int = 24) -> dict:
        s = auto.summary(self.conn, since_hours=int(hours))
        s["text"] = auto.summary_text(s)
        return s

    @_locked
    def learning_progress(self) -> dict:
        from . import feedback
        p = feedback.progress(self.conn, self.cfg)
        p["text"] = feedback.progress_text(p)
        return p

    # ---------- settings and resumes ----------

    def _need_config_path(self) -> Path:
        if self.config_path is None:
            raise ValueError("Scout was started without a config file path")
        return self.config_path

    def _reload(self) -> None:
        self.cfg = config_mod.load(self._need_config_path())

    @_locked
    def get_settings(self) -> dict:
        raw = config_mod.load_raw(self._need_config_path())
        out = {k: copy.deepcopy(raw.get(k)) for k in ("brain", "profile", "sources", "auto", "server")}
        out["applicant"] = {k: (raw.get("applicant") or {}).get(k) for k in APPLICANT_KEYS}
        from . import contacts, monid
        cs = contacts.settings(raw)   # never the Hunter key itself
        out["contacts"] = {"enabled": cs["enabled"], "per_lookup": cs["per_lookup"],
                           "monthly_budget": cs["monthly_budget"], "has_hunter_key": bool(cs["key"]),
                           "monid": monid.enabled(raw)}
        out["editable"] = sorted(EDITABLE) + [f"applicant.{k}" for k in APPLICANT_KEYS]
        return out

    @_locked
    def update_settings(self, changes: dict[str, object]) -> dict:
        path = self._need_config_path()
        raw = config_mod.load_raw(path)
        done = {}
        for key, value in (changes or {}).items():
            want = EDITABLE.get(key)
            if want is None and key.startswith("applicant.") and key.split(".", 1)[1] in APPLICANT_KEYS:
                want = (str, bool, int, float, type(None))
            if want is None:
                raise ValueError(f"{key!r} can't be changed from here. Changeable: "
                                 + ", ".join(sorted(EDITABLE)) + ", applicant.<field>")
            if isinstance(value, bool) and want in (int, (int, float)):
                raise ValueError(f"{key} needs a number")
            if not isinstance(value, want):
                raise ValueError(f"{key} needs a {getattr(want, '__name__', 'value of the right kind')}")
            if key == "brain" and value not in ("ollama", "claude"):
                raise ValueError("brain must be ollama or claude")
            if key == "profile.level" and value not in ("intern", "entry", "mid", "senior"):
                raise ValueError("level must be intern, entry, mid or senior")
            node = raw
            parts = key.split(".")
            for part in parts[:-1]:
                if not isinstance(node.get(part), dict):
                    node[part] = {}
                node = node[part]
            node[parts[-1]] = value
            done[key] = value
        config_mod.save(path, raw)
        self._reload()
        return {"saved": done, "note": "Scout's dashboard picks these up on its next run; "
                                       "new titles or companies are fetched on the next refresh."}

    @_locked
    def list_resumes(self) -> list[dict]:
        base = self._need_config_path().parent
        return [{**r, "added": r["added"].isoformat(timespec="minutes")}
                for r in resumes.list_all(base, self.cfg.get("resume"))]

    @_locked
    def use_resume(self, path: str) -> dict:
        cfg_path = self._need_config_path()
        base = cfg_path.parent
        new = resumes.resolve(base, path)
        old = self.cfg.get("resume")
        if old and Path(old).resolve() == new:
            return {"using": new.name, "changed": False}
        if old and Path(old).is_file() and Path(old).suffix.lower() in resumes.TYPES \
                and not Path(old).resolve().is_relative_to(resumes.folder(base).resolve()):
            old = resumes.add(base, Path(old).name, Path(old).read_bytes())  # keep it switchable
        resumes.switch(base, old, new, pipeline.resume_json_path(self.cfg))
        raw = config_mod.load_raw(cfg_path)
        raw["resume"] = resumes._rel(base, new)
        config_mod.save(cfg_path, raw)
        self._reload()
        db.clear_deep(self.conn)   # reviews were made against the old resume
        n, backend = pipeline.score(self.conn, self.cfg, load_resume(self.cfg["resume"]),
                                    rescore_all=True, ollama=self.ollama)
        return {"using": new.name, "changed": True, "rescored": n, "scoring_backend": backend}
