"""SQLite storage for jobs and their scores."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import Job

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            TEXT PRIMARY KEY,
    source        TEXT NOT NULL,
    company       TEXT NOT NULL,
    title         TEXT NOT NULL,
    location      TEXT,
    remote        INTEGER DEFAULT 0,
    url           TEXT,
    apply_url     TEXT,
    description   TEXT,
    posted_at     TEXT,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    active        INTEGER DEFAULT 1,
    score         REAL,
    score_details TEXT,
    deep_score    REAL,
    deep_details  TEXT,
    status        TEXT DEFAULT 'new'   -- new | saved | applied | hidden
);
CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(score DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_seen ON jobs(first_seen DESC);

-- one row per job you tailored a resume for or applied to
CREATE TABLE IF NOT EXISTS applications (
    job_id        TEXT PRIMARY KEY REFERENCES jobs(id),
    folder        TEXT,              -- where the tailored files are
    tailored_at   TEXT,
    approved      INTEGER DEFAULT 0, -- you reviewed the tailored resume
    state         TEXT DEFAULT 'tailored',  -- tailored | queued | asked | filled | submitted | skipped | failed
    note          TEXT,
    applied_at    TEXT
);

-- what you did and what Scout showed at that moment (feedback.py); stays on this computer
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            TEXT NOT NULL,
    kind          TEXT NOT NULL,     -- status | form
    job_id        TEXT,
    value         TEXT,              -- saved | applied | hidden | new, or JSON for forms
    actor         TEXT,              -- you | claude | auto
    score         REAL,              -- the score on screen when you acted
    rank          INTEGER,           -- its place on the board then (1 = top)
    features      TEXT               -- pass-1 numbers then (learn.FEATURES), JSON
);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind, at);

-- Ask Scout questions, the passages used, and your thumbs up / down
CREATE TABLE IF NOT EXISTS ask_turns (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            TEXT NOT NULL,
    question      TEXT NOT NULL,
    job_id        TEXT,
    reply         TEXT,
    answered      INTEGER,
    check_note    TEXT,
    sent          TEXT,              -- JSON list of passage ids sent to the model
    cited         TEXT,              -- JSON list of passage ids the answer cited
    model         TEXT,
    secs          REAL,
    vote          INTEGER,           -- 1 good answer, -1 wrong, NULL not rated
    correction    TEXT,              -- what you said the right answer is
    voted_at      TEXT
);

-- "ask me first": a filled form waiting for your Apply or Skip (approvals.py)
CREATE TABLE IF NOT EXISTS approvals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id        TEXT NOT NULL,
    nonce         TEXT NOT NULL,     -- goes in the phone buttons, so an old or made-up tap does nothing
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    state         TEXT NOT NULL,     -- pending | applying | sent | skipped | expired | changed | failed
    packet        TEXT NOT NULL,     -- JSON: every field as filled, where each value came from
    fingerprint   TEXT NOT NULL,     -- the form + answers you approved; checked again before Submit
    message_id    TEXT,              -- the phone message, so it can be updated
    reply         TEXT,              -- apply | skip
    replied_at    TEXT,
    via           TEXT,              -- telegram | dashboard | claude
    note          TEXT,
    done_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_approvals_state ON approvals(state, created_at);

-- small settings Scout keeps for itself (Telegram update offset, pairing code)
CREATE TABLE IF NOT EXISTS kv (
    key           TEXT PRIMARY KEY,
    value         TEXT
);

-- hiring contacts (contacts.py, off by default): people at a job's company, from
-- Hunter.io with your own key. Stays on this computer; old ones are deleted.
CREATE TABLE IF NOT EXISTS contacts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    company       TEXT NOT NULL,     -- the job's company, as a key (contacts.company_key)
    domain        TEXT,
    who           TEXT,              -- recruiters | team
    email         TEXT NOT NULL,
    type          TEXT,              -- personal | generic
    first_name    TEXT,
    last_name     TEXT,
    position      TEXT,
    department    TEXT,
    seniority     TEXT,
    confidence    INTEGER,           -- Hunter's 0-100 guess that the address is right
    verification  TEXT,              -- valid | accept_all | unknown | invalid ...
    verified_at   TEXT,
    provenance    TEXT,              -- found (on a web page) | inferred (from the email pattern)
    sources       TEXT,              -- JSON: pages it was seen on
    linkedin      TEXT,              -- a link Hunter or Monid gave; Scout never opens LinkedIn itself
    provider      TEXT,
    fetched_at    TEXT NOT NULL,
    hidden        INTEGER DEFAULT 0, -- you pressed "Not this person"
    UNIQUE(company, email)
);
CREATE TABLE IF NOT EXISTS company_domains (
    company       TEXT PRIMARY KEY,
    domain        TEXT NOT NULL,
    how           TEXT,              -- posting | hunter | you
    country       TEXT,
    at            TEXT NOT NULL
);
-- every lookup and how many credits it used, for the monthly budget
CREATE TABLE IF NOT EXISTS contact_lookups (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            TEXT NOT NULL,
    company       TEXT NOT NULL,
    domain        TEXT,
    who           TEXT,              -- recruiters | team | verify
    provider      TEXT,
    credits       REAL DEFAULT 0,
    found         INTEGER DEFAULT 0,
    ok            INTEGER DEFAULT 1, -- 1 = a finished search (kept as the cache)
    note          TEXT
);
-- people found with Monid's free search (monid.py), before you ask for their email
CREATE TABLE IF NOT EXISTS monid_people (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    company       TEXT NOT NULL,     -- contacts.company_key
    who           TEXT,              -- recruiters | team
    name          TEXT NOT NULL,
    title         TEXT,
    at_company    TEXT,              -- the employer their profile shows
    location      TEXT,
    linkedin      TEXT NOT NULL,
    same          INTEGER DEFAULT 1, -- 0 = the employer's name only looks similar
    email         TEXT,              -- set once found; the person is then in contacts
    tried_at      TEXT,
    hidden        INTEGER DEFAULT 0,
    fetched_at    TEXT NOT NULL,
    UNIQUE(company, linkedin)
);
CREATE TABLE IF NOT EXISTS monid_searches (
    company       TEXT NOT NULL,
    who           TEXT NOT NULL,
    at            TEXT NOT NULL,
    PRIMARY KEY(company, who)
);
-- every Monid call, to stay inside its free daily limits
CREATE TABLE IF NOT EXISTS monid_calls (
    at            TEXT NOT NULL,
    tool          TEXT NOT NULL      -- search | email
);
-- drafts of emails you might send yourself (outreach.py); Scout never sends them
CREATE TABLE IF NOT EXISTS outreach (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id        TEXT NOT NULL,
    email         TEXT NOT NULL,
    subject       TEXT,
    body          TEXT,
    by            TEXT,              -- model name or "template"
    dropped       TEXT,              -- JSON: sentences removed by the checks, and why
    state         TEXT DEFAULT 'draft',  -- draft | sent (you said you sent it)
    created_at    TEXT NOT NULL,
    sent_at       TEXT
);
CREATE TABLE IF NOT EXISTS do_not_contact (
    email         TEXT PRIMARY KEY,
    at            TEXT NOT NULL,
    note          TEXT
);

-- eval results and scorer checks over time
CREATE TABLE IF NOT EXISTS metrics (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            TEXT NOT NULL,
    kind          TEXT NOT NULL,     -- golden | mine | scorer
    note          TEXT,              -- model name, or what happened
    data          TEXT NOT NULL      -- JSON
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# columns added after the first release; older jobs.db files get them on connect
MIGRATIONS = {"jobs": {"extra": "TEXT"},
              "applications": {"how": "TEXT",            # auto | phone | dashboard | you | claude
                               "confirmation": "TEXT",   # the site's thank-you line after Submit
                               "screenshot": "TEXT"}}    # picture of the page after Submit


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for table, cols in MIGRATIONS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col, kind in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
    conn.commit()
    return conn


def upsert_jobs(conn: sqlite3.Connection, jobs: list[Job]) -> int:
    """Insert new jobs, refresh existing ones. Returns how many were new.

    A job whose description changed gets its scores cleared so it is re-scored.
    """
    now = _now()
    new = 0
    for j in jobs:
        row = conn.execute("SELECT description FROM jobs WHERE id = ?", (j.id,)).fetchone()
        if row is None:
            conn.execute(
                """INSERT INTO jobs (id, source, company, title, location, remote, url, apply_url,
                   description, posted_at, first_seen, last_seen, extra)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (j.id, j.source, j.company, j.title, j.location, int(j.remote), j.url,
                 j.apply_url, j.description, j.posted_at, now, now, json.dumps(j.extra or {})),
            )
            new += 1
        else:
            changed = row["description"] != j.description
            conn.execute(
                """UPDATE jobs SET title=?, location=?, remote=?, url=?, apply_url=?, description=?,
                   posted_at=?, last_seen=?, active=1, extra=?
                   {reset} WHERE id=?""".format(
                    reset=", score=NULL, score_details=NULL, deep_score=NULL, deep_details=NULL"
                    if changed else ""
                ),
                (j.title, j.location, int(j.remote), j.url, j.apply_url, j.description,
                 j.posted_at, now, json.dumps(j.extra or {}), j.id),
            )
    conn.commit()
    return new


def mark_closed(conn: sqlite3.Connection, seen_ids: set[str], boards: set[tuple[str, str]]) -> int:
    """Jobs from boards we just fetched that no longer appear are marked inactive."""
    closed = 0
    for source, company in boards:
        rows = conn.execute(
            "SELECT id FROM jobs WHERE source=? AND company=? AND active=1", (source, company)
        ).fetchall()
        for r in rows:
            if r["id"] not in seen_ids:
                conn.execute("UPDATE jobs SET active=0 WHERE id=?", (r["id"],))
                closed += 1
    conn.commit()
    return closed


def expire_unseen(conn: sqlite3.Connection, sources: set[str], days: int = 14) -> int:
    """Search results come and go, so a search-site job is only closed once it
    hasn't shown up for a while."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    cur = conn.execute(
        f"UPDATE jobs SET active=0 WHERE active=1 AND last_seen < ? AND source IN ({','.join('?' * len(sources))})",
        (cutoff, *sources),
    ) if sources else None
    conn.commit()
    return cur.rowcount if cur else 0


def tracked_ids(conn: sqlite3.Connection) -> set[str]:
    """Jobs you've acted on (saved, applied, or tailored): history Scout never drops."""
    rows = conn.execute("""SELECT id FROM jobs WHERE status IN ('saved', 'applied')
                           UNION SELECT job_id FROM applications""").fetchall()
    return {r[0] for r in rows}


def retire_old(conn: sqlite3.Connection, days: int) -> int:
    """Take jobs posted more than `days` ago off the list (active=0, nothing deleted).
    A job with no posted date goes once Scout has known it that long. Saved,
    applied and tailored jobs stay."""
    from . import freshness
    if not days:
        return 0
    keep = tracked_ids(conn)
    now = freshness._now()
    gone = 0
    for r in conn.execute("SELECT id, posted_at, first_seen FROM jobs WHERE active=1").fetchall():
        if r["id"] in keep:
            continue
        when = freshness.parse_posted(r["posted_at"]) or freshness.parse_posted(r["first_seen"])
        if freshness.is_old(when, days, now):
            conn.execute("UPDATE jobs SET active=0 WHERE id=?", (r["id"],))
            gone += 1
    conn.commit()
    return gone


def unscored(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM jobs WHERE active=1 AND score IS NULL").fetchall()


def active(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM jobs WHERE active=1").fetchall()


def save_score(conn: sqlite3.Connection, job_id: str, score: float, details: dict) -> None:
    conn.execute(
        "UPDATE jobs SET score=?, score_details=? WHERE id=?",
        (score, json.dumps(details), job_id),
    )


def save_deep(conn: sqlite3.Connection, job_id: str, score: float, details: dict) -> None:
    conn.execute(
        "UPDATE jobs SET deep_score=?, deep_details=? WHERE id=?",
        (score, json.dumps(details), job_id),
    )
    conn.commit()


def clear_deep(conn: sqlite3.Connection) -> None:
    """Forget deep scores (they were made against a different resume)."""
    conn.execute("UPDATE jobs SET deep_score=NULL, deep_details=NULL")
    conn.commit()


def top(conn: sqlite3.Connection, n: int = 20, newest: bool = False) -> list[sqlite3.Row]:
    order = "first_seen DESC, score DESC" if newest else "COALESCE(deep_score, score) DESC"
    return conn.execute(
        f"""SELECT * FROM jobs WHERE active=1 AND score IS NOT NULL AND status != 'hidden'
            ORDER BY {order} LIMIT ?""",
        (n,),
    ).fetchall()


def shortlist_for_deep(conn: sqlite3.Connection, n: int) -> list[sqlite3.Row]:
    """The top-n jobs by fast score that don't have a deep score yet."""
    return conn.execute(
        """SELECT * FROM (SELECT * FROM jobs WHERE active=1 AND score IS NOT NULL
               AND status != 'hidden' ORDER BY score DESC LIMIT ?)
           WHERE deep_score IS NULL""",
        (n,),
    ).fetchall()


def get(conn: sqlite3.Connection, job_id: str) -> sqlite3.Row | None:
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:  # allow a unique prefix or the board's own id
        rows = conn.execute(
            "SELECT * FROM jobs WHERE id LIKE ? OR id LIKE ?", (f"{job_id}%", f"%:{job_id}")
        ).fetchall()
        row = rows[0] if len(rows) == 1 else None
    return row


def save_tailored(conn: sqlite3.Connection, job_id: str, folder: str) -> None:
    conn.execute(
        """INSERT INTO applications (job_id, folder, tailored_at, approved, state)
           VALUES (?, ?, ?, 0, 'tailored')
           ON CONFLICT(job_id) DO UPDATE SET folder=excluded.folder,
               tailored_at=excluded.tailored_at, approved=0""",
        (job_id, folder, _now()),
    )
    conn.commit()


def application(conn: sqlite3.Connection, job_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM applications WHERE job_id=?", (job_id,)).fetchone()


def set_status(conn: sqlite3.Connection, job_id: str, status: str, by: str = "you") -> None:
    """by: who decided (you, claude for you, or auto mode). Only your choices teach the score."""
    if status not in ("new", "saved", "applied", "hidden"):
        raise ValueError(f"unknown status {status!r}")
    from . import feedback  # late import: feedback uses this module
    feedback.log_status(conn, job_id, status, by)
    conn.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
    conn.commit()


def search_words(text: str) -> list[str]:
    """Split a search box into words; "quoted phrases" stay together."""
    parts = re.findall(r'"([^"]+)"|(\S+)', text or "")
    return [w.strip() for pair in parts for w in pair if w.strip()][:8]


def _search_sql(min_score: float, status: str | None, text: str, remote_only: bool,
                source: str | None, sort: str) -> tuple[str, str, list, list]:
    """WHERE clause, ORDER BY clause and their arguments for the dashboard list."""
    where = ["j.active=1", "j.score IS NOT NULL", "COALESCE(j.deep_score, j.score) >= ?"]
    args: list = [min_score]
    if status:
        where.append("j.status=?"); args.append(status)
    else:
        where.append("j.status != 'hidden'")
    words = search_words(text)
    for w in words:  # every word has to show up somewhere in the job
        where.append("(j.title LIKE ? OR j.company LIKE ? OR j.location LIKE ? OR j.description LIKE ?)")
        args += [f"%{w}%"] * 4
    if remote_only:
        where.append("j.remote=1")
    if source:
        where.append("j.source=?"); args.append(source)
    order = {"score": "COALESCE(j.deep_score, j.score) DESC",
             "new": "j.first_seen DESC, COALESCE(j.deep_score, j.score) DESC",
             "posted": "j.posted_at DESC"}.get(sort, "COALESCE(j.deep_score, j.score) DESC")
    order_args: list = []
    if words:  # jobs with the words in the title or company come first
        hits = " + ".join(["(j.title LIKE ? OR j.company LIKE ?)"] * len(words))
        order = f"({hits}) DESC, {order}"
        order_args = [a for w in words for a in (f"%{w}%", f"%{w}%")]
    return " AND ".join(where), order, args, order_args


def search(conn: sqlite3.Connection, *, min_score: float = 0, status: str | None = None,
           text: str = "", remote_only: bool = False, source: str | None = None,
           sort: str = "score", limit: int = 100, offset: int = 0) -> list[sqlite3.Row]:
    """Jobs for the dashboard list. status None = everything but hidden."""
    where, order, args, order_args = _search_sql(min_score, status, text, remote_only, source, sort)
    return conn.execute(
        f"""SELECT j.*, a.folder AS tailored_folder, a.approved, a.state AS app_state
            FROM jobs j LEFT JOIN applications a ON a.job_id = j.id
            WHERE {where} ORDER BY {order}, j.id LIMIT ? OFFSET ?""",
        (*args, *order_args, limit, max(0, offset)),
    ).fetchall()


def search_count(conn: sqlite3.Connection, *, min_score: float = 0, status: str | None = None,
                 text: str = "", remote_only: bool = False, source: str | None = None) -> int:
    """How many jobs search() would find with no limit."""
    where, _, args, _ = _search_sql(min_score, status, text, remote_only, source, "score")
    return conn.execute(f"SELECT COUNT(*) FROM jobs j WHERE {where}", args).fetchone()[0]


def counts(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        """SELECT COUNT(*) AS total,
                  SUM(score IS NOT NULL) AS scored,
                  SUM(deep_score IS NOT NULL) AS deep,
                  SUM(status='saved') AS saved,
                  SUM(status='applied') AS applied
           FROM jobs WHERE active=1"""
    ).fetchone()
    return {k: (row[k] or 0) for k in row.keys()}


def set_approved(conn: sqlite3.Connection, job_id: str, approved: bool = True) -> None:
    conn.execute("UPDATE applications SET approved=? WHERE job_id=?", (int(approved), job_id))
    conn.commit()


def set_application_state(conn: sqlite3.Connection, job_id: str, state: str, note: str | None = None,
                          how: str | None = None, confirmation: str | None = None,
                          screenshot: str | None = None) -> None:
    """Create the row if needed (you can apply without tailoring).
    how: who sent it (auto, phone, dashboard, you, claude), kept with the confirmation."""
    applied = _now() if state == "submitted" else None
    conn.execute(
        """INSERT INTO applications (job_id, state, note, applied_at, how, confirmation, screenshot)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(job_id) DO UPDATE SET state=excluded.state,
               note=COALESCE(excluded.note, applications.note),
               applied_at=COALESCE(excluded.applied_at, applications.applied_at),
               how=COALESCE(excluded.how, applications.how),
               confirmation=COALESCE(excluded.confirmation, applications.confirmation),
               screenshot=COALESCE(excluded.screenshot, applications.screenshot)""",
        (job_id, state, note, applied, how, confirmation, screenshot),
    )
    conn.commit()


def kv_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    if value is None:
        conn.execute("DELETE FROM kv WHERE key=?", (key,))
    else:
        conn.execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, value))
    conn.commit()
