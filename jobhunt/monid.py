"""People at a job's company through Monid's free people tools (optional).

Monid (monid.ai) is one account for many data tools. Scout uses only two of
them, both $0 a call: a LinkedIn people search and a work-email lookup. It runs
the `monid` command, which keeps the key itself, so Scout never sees the key.

Rules this module keeps:
  - off by default, and nothing runs until you press Find or Get email,
  - only the free tools in FREE can be called, never a paid one,
  - it stays inside the free limits (30 a day per tool, 3 emails a minute),
  - only the company, a job title or one person's profile link is sent; never
    your resume or anything about you,
  - a search matches company names loosely ("Fountain" also finds "The Fountain
    Group"), so people at a company with another name are dropped, or marked
    "check the company" when there's nobody else,
  - an email found here joins the normal contacts list, with the same deletion
    after `keep_days`, "Don't contact" and drafts. Scout never sends anything.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from . import contacts
from .contacts import ContactsError

log = logging.getLogger(__name__)

SIGNUP = "https://app.monid.ai"
PROVIDER = "sft"
FREE = {"search": "/free/linkedin/search", "email": "/free/people/enrich"}
PER_DAY = 30        # Monid's free limit on each tool
EMAILS_PER_MINUTE = 3
MAX_SEARCHES = 3    # titles tried per Find
WAIT = 100          # seconds; an email lookup takes up to about 80

RECRUITERS = ["Recruiter", "Talent Acquisition", "Human Resources"]
TEAMS = {
    "it": ["Engineering Manager", "Director of Engineering", "Head of Engineering"],
    "data": ["Head of Data", "Data Manager", "Director of Data"],
    "product": ["Head of Product", "Director of Product", "Group Product Manager"],
    "design": ["Head of Design", "Design Manager", "Design Director"],
    "marketing": ["Head of Marketing", "Marketing Director", "Head of Growth"],
    "sales": ["Head of Sales", "Sales Director", "Sales Manager"],
    "finance": ["Head of Finance", "Finance Director", "Finance Manager"],
    "legal": ["General Counsel", "Head of Legal"],
    "research": ["Head of Research", "Research Director", "Research Manager"],
    "support": ["Head of Customer Success", "Support Manager"],
    "operations": ["Head of Operations", "Operations Director", "Operations Manager"],
}
ANY_TEAM = ["Director", "Head", "Manager"]
_SUFFIX = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "gmbh", "plc",
           "the", "pbc"}


def enabled(cfg: dict) -> bool:
    c = cfg.get("contacts") if isinstance(cfg.get("contacts"), dict) else {}
    m = c.get("monid") if isinstance(c.get("monid"), dict) else {}
    return bool(m.get("enabled"))


def command() -> str | None:
    """Where the monid command is. Scout started at login has a short PATH, so
    the usual npm folders are checked too."""
    found = shutil.which("monid")
    if found:
        return found
    home = Path.home()
    spots = sorted(home.glob(".nvm/versions/node/*/bin/monid"), reverse=True)
    spots += [Path("/opt/homebrew/bin/monid"), Path("/usr/local/bin/monid"), home / ".npm-global/bin/monid"]
    return next((str(p) for p in spots if p.exists()), None)


def run(tool: str, body: dict) -> dict | None:
    """One free call. The result, or None when Monid found nothing."""
    exe = command()
    if not exe:
        raise ContactsError("Monid isn't installed. Run ./init.sh and say yes to Monid, then try again.")
    env = {**os.environ, "PATH": f"{Path(exe).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
    args = [exe, "run", "-p", PROVIDER, "-e", FREE[tool], "-i", json.dumps(body), "--wait", str(WAIT), "--json"]
    try:
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=WAIT + 20, env=env)
    except subprocess.TimeoutExpired:
        raise ContactsError("Monid took too long to answer. Try again in a minute.") from None
    except OSError as e:
        raise ContactsError(f"couldn't start Monid: {e}") from None
    try:
        reply = json.loads(p.stdout)
    except ValueError:
        reply = None
    if not isinstance(reply, dict) or "status" not in reply:
        text = f"{p.stdout} {p.stderr}".lower()
        if "api key" in text or "unauthorized" in text:
            raise ContactsError("Monid isn't signed in on this computer. Add your key with: monid keys add -k YOUR_KEY -l main")
        if "rate limit" in text or "rate_limited" in text:
            raise ContactsError("Monid's free limit is reached for now. Wait a minute; if it says this again, try tomorrow.")
        raise ContactsError("Monid didn't give an answer Scout can read. Try again in a minute.")
    status = (reply.get("providerResponse") or {}).get("httpStatus")
    if status == 404:
        return None
    if status == 429:
        raise ContactsError("Monid's free limit is reached for now. Wait a minute; if it says this again, try tomorrow.")
    if reply["status"] == "BLOCKED":
        raise ContactsError("A limit in your Monid account stopped this. Check app.monid.ai.")
    if reply["status"] != "COMPLETED" or status != 200 or not isinstance(reply.get("output"), dict):
        raise ContactsError("Monid couldn't look that up just now. Try again in a minute.")
    return reply["output"]


# ---------- free limits ----------

def _since(conn, tool: str, **ago) -> int:
    cut = (contacts._now() - timedelta(**ago)).isoformat(timespec="seconds")
    return conn.execute("SELECT COUNT(*) FROM monid_calls WHERE tool = ? AND at > ?", (tool, cut)).fetchone()[0]


def left_today(conn, tool: str) -> int:
    return max(0, PER_DAY - _since(conn, tool, hours=24))


def _call(conn, tool: str, body: dict) -> dict | None:
    if not left_today(conn, tool):
        raise ContactsError(f"Today's {PER_DAY} free Monid {'searches' if tool == 'search' else 'email lookups'} "
                            "are used up. Try again tomorrow.")
    if tool == "email" and _since(conn, tool, minutes=1) >= EMAILS_PER_MINUTE:
        raise ContactsError(f"Monid allows {EMAILS_PER_MINUTE} free email lookups a minute. Try again in a minute.")
    # counted before the call: one that finds nothing uses the limit too
    conn.execute("INSERT INTO monid_calls(at, tool) VALUES (?,?)",
                 (contacts._now().isoformat(timespec="seconds"), tool))
    conn.commit()
    return run(tool, body)


# ---------- people ----------

def _plain(name: str) -> str:
    words = re.findall(r"[a-z0-9]+", (name or "").lower().replace("'", ""))
    return "".join(w for w in words if w not in _SUFFIX) or "".join(words)


def same_company(a: str, b: str) -> bool:
    return bool(_plain(a)) and _plain(a) == _plain(b)


def address_fits(email_domain: str | None, company: str, company_domain: str | None) -> bool:
    """False when an address looks like a school's, or another employer's."""
    if company_domain:
        return email_domain == company_domain
    name, site = _plain(company), re.sub(r"[^a-z0-9]", "", (email_domain or "").split(".")[0])
    return not (email_domain or "").endswith(".edu") and bool(site) and (site in name or name in site)


def titles_for(who: str, job_title: str) -> list[str]:
    if who == "recruiters":
        return RECRUITERS
    dept = contacts.team_department(job_title)
    if dept == "it" and re.search(r"\bdata\b|analytics|machine learning", (job_title or "").lower()):
        dept = "data"
    return TEAMS.get(dept, ANY_TEAM)


def profile_link(url) -> str | None:
    """Only a real https LinkedIn profile link."""
    u = urlparse(str(url or ""))
    host = (u.hostname or "").lower()
    ok = u.scheme == "https" and (host == "linkedin.com" or host.endswith(".linkedin.com")) and u.path.startswith("/in/")
    return f"https://{host}{u.path.rstrip('/')}" if ok else None


def people(conn, company: str, who: str | None = None) -> list[dict]:
    """People found who don't have an email in the contacts list yet."""
    rows = conn.execute("SELECT * FROM monid_people WHERE company = ? AND hidden = 0 AND email IS NULL "
                        "ORDER BY who, same DESC, id", (contacts.company_key(company),)).fetchall()
    return [dict(r) for r in rows if who is None or r["who"] == who]


def last_search(conn, company: str, who: str) -> str | None:
    r = conn.execute("SELECT at FROM monid_searches WHERE company = ? AND who = ?",
                     (contacts.company_key(company), who)).fetchone()
    return r["at"] if r else None


def _check_on(cfg: dict) -> dict:
    s = contacts.settings(cfg)
    if not s["enabled"]:
        raise ContactsError("Hiring contacts are off. Turn them on in Settings, step 9.")
    if not enabled(cfg):
        raise ContactsError("Monid search is off. Turn it on in Settings, step 9.")
    return s


def find(conn, cfg: dict, job: dict, who: str = "recruiters", refresh: bool = False) -> dict:
    """List people at the job's company (no emails yet)."""
    if who not in contacts.WHO:
        raise ContactsError('who is "recruiters" or "team"')
    s = _check_on(cfg)
    contacts.purge(conn, cfg)
    company, key = job["company"], contacts.company_key(job["company"])
    label = contacts.company_label(company)
    last = last_search(conn, company, who)
    if last and not refresh and contacts._now() - datetime.fromisoformat(last) < timedelta(days=s["cache_days"]):
        return {"from_cache": True, "who": who, "people": people(conn, company, who), "message": "Already looked up."}
    exact, close = [], []
    for title in titles_for(who, job.get("title") or "")[:MAX_SEARCHES]:
        out = _call(conn, "search", {"title": title, "company": label, "limit": 10}) or {}
        for p in out.get("people") or []:
            link = profile_link(p.get("linkedinUrl")) if isinstance(p, dict) else None
            if link and p.get("name"):
                (exact if same_company(p.get("company"), label) else close).append({**p, "linkedinUrl": link})
        if exact:
            break
    picked = (exact or close)[:s["per_lookup"]]
    now = contacts._now().isoformat(timespec="seconds")
    for p in picked:
        conn.execute(
            """INSERT INTO monid_people(company, who, name, title, at_company, location, linkedin, same, fetched_at)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(company, linkedin) DO UPDATE SET who=excluded.who, name=excluded.name,
                 title=excluded.title, at_company=excluded.at_company, location=excluded.location,
                 same=excluded.same, fetched_at=excluded.fetched_at""",
            (key, who, str(p["name"])[:120], str(p.get("title") or "")[:160] or None,
             str(p.get("company") or "")[:160] or None, str(p.get("location") or "")[:160] or None,
             p["linkedinUrl"], 1 if exact else 0, now))
    conn.execute("INSERT INTO monid_searches(company, who, at) VALUES (?,?,?) "
                 "ON CONFLICT(company, who) DO UPDATE SET at=excluded.at", (key, who, now))
    conn.commit()
    n = len(picked)
    if exact:
        msg = f"Found {n} {'person' if n == 1 else 'people'} at {label}. Press Get email for the ones you want."
    elif close:
        msg = f"Nobody listed at exactly \"{label}\". These are at similar names, so check the company first."
    else:
        msg = f"Monid found nobody for that at {label}. Try the other button."
    return {"from_cache": False, "who": who, "people": people(conn, company, who), "message": msg}


def get_email(conn, cfg: dict, company: str, person_id: int) -> dict:
    """Look up one person's work email and add them to the contacts list."""
    _check_on(cfg)
    key = contacts.company_key(company)
    p = conn.execute("SELECT * FROM monid_people WHERE id = ? AND company = ?", (int(person_id), key)).fetchone()
    if p is None:
        raise ContactsError("That person isn't in this company's list any more. Press Find again.")
    if p["email"]:
        return {"email": p["email"], "message": f"Already found: {p['email']}."}
    out = _call(conn, "email", {"url": p["linkedin"]}) or {}
    email = str(out.get("email") or "").strip().lower()
    now = contacts._now().isoformat(timespec="seconds")
    if not contacts._EMAIL.fullmatch(email):
        conn.execute("UPDATE monid_people SET tried_at = ? WHERE id = ?", (now, p["id"]))
        conn.commit()
        return {"email": None, "message": f"No work email found for {p['name']}."}
    first, _, last = p["name"].partition(" ")
    conn.execute(
        """INSERT INTO contacts(company, domain, who, email, type, first_name, last_name, position, verification,
                                verified_at, sources, linkedin, provider, fetched_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(company, email) DO UPDATE SET hidden = 0, linkedin = COALESCE(contacts.linkedin, excluded.linkedin)""",
        (key, contacts.registrable(email.split("@", 1)[1]), p["who"], email, "personal", first, last or None, p["title"],
         "valid" if out.get("verified") is True else "unknown", now[:10] if out.get("verified") is True else None,
         "[]", p["linkedin"], "monid", now))
    conn.execute("UPDATE monid_people SET email = ?, tried_at = ? WHERE id = ?", (email, now, p["id"]))
    conn.commit()
    return {"email": email, "message": f"Found {p['name']}'s work email."}


def hide(conn, company: str, person_id: int) -> None:
    conn.execute("UPDATE monid_people SET hidden = 1 WHERE id = ? AND company = ?",
                 (int(person_id), contacts.company_key(company)))
    conn.commit()


def view(conn, cfg: dict, company: str) -> dict:
    """What the job page shows. No network."""
    return {"on": enabled(cfg), "people": people(conn, company),
            "looked": {w: last_search(conn, company, w) for w in contacts.WHO},
            "searches_left": left_today(conn, "search"), "emails_left": left_today(conn, "email")}
