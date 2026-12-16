"""Hiring contacts: recruiters, HR and hiring managers at a job's company.

Off by default. Each person who runs Scout uses their own free Hunter.io key
(hunter.io, free plan: 50 credits a month, about one credit per email found).
The key lives only in their config.yaml (or the HUNTER_API_KEY environment
variable): it's never shown on a page, never logged, and Claude (MCP) can't
read or change it.

Rules this module keeps:
  - a lookup only happens when you press Find people (or ask Claude to);
    nothing runs on its own,
  - one lookup per company and kind is kept for `cache_days` (30), so jobs at
    the same company share it and cost nothing,
  - a monthly budget (50) stops lookups before Hunter starts refusing,
  - contacts kept longer than `keep_days` (90) are deleted,
  - only Hunter's API, the posting text Scout already has and, if you turn it
    on, Monid's free people tools (monid.py): Scout itself never opens LinkedIn,
    scrapes pages or pings mail servers,
  - Scout never sends anything to these people. outreach.py writes a draft that
    you send yourself.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlparse

import httpx

from . import db

log = logging.getLogger(__name__)

HUNTER = "https://api.hunter.io/v2"
SIGNUP = "https://hunter.io/users/sign_up"
DEFAULTS = {"enabled": False, "provider": "hunter", "per_lookup": 5, "cache_days": 30,
            "keep_days": 90, "monthly_budget": 50}
WHO = {"recruiters": "Recruiters and HR", "team": "Hiring team"}

# job boards and job sites: their web address isn't the company's
NOT_COMPANY = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com", "workday.com", "smartrecruiters.com",
               "icims.com", "jobvite.com", "bamboohr.com", "workable.com", "recruitee.com", "breezy.hr",
               "himalayas.app", "themuse.com", "jobicy.com", "adzuna.com", "usajobs.gov", "indeed.com",
               "linkedin.com", "glassdoor.com", "ziprecruiter.com", "google.com", "wellfound.com",
               "builtin.com", "dice.com", "monster.com", "simplyhired.com", "x.com", "twitter.com",
               "facebook.com", "instagram.com", "youtube.com", "github.com", "medium.com", "eeoc.gov",
               "dol.gov", "e-verify.gov", "uscis.gov", "example.com")
# personal mail providers: an address there doesn't tell you the company's domain
WEBMAIL = ("gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "aol.com", "proton.me",
           "protonmail.com", "live.com", "msn.com", "me.com")
_EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![\w-])")
_TWO_PART = {"co.uk", "com.au", "co.in", "co.nz", "com.br", "co.jp", "com.sg", "co.za", "com.mx"}
EU = {"AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV", "LT",
      "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "IS", "LI", "NO"}

# a job title's words -> the Hunter department of the team that's hiring
TEAM_DEPARTMENTS = [
    (("product manager", "product owner"), "product"),
    (("design", "ux", "ui "), "design"),
    (("marketing", "growth", "seo", "content"), "marketing"),
    (("sales", "account executive", "business development"), "sales"),
    (("finance", "accountant", "accounting", "analyst, fp"), "finance"),
    (("legal", "counsel", "paralegal"), "legal"),
    (("research", "scientist"), "research"),
    (("support", "customer success"), "support"),
    (("operations", "ops", "supply chain", "logistics"), "operations"),
    (("engineer", "developer", "software", "data", "devops", "security", "it ", "sre", "machine learning",
      "programmer", "architect"), "it"),
]


class ContactsError(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def settings(cfg: dict) -> dict:
    c = cfg.get("contacts") if isinstance(cfg.get("contacts"), dict) else {}
    out = {**DEFAULTS, **{k: v for k, v in c.items() if k != "hunter" and v is not None}}
    hunter = c.get("hunter") if isinstance(c.get("hunter"), dict) else {}
    out["key"] = (str(hunter.get("api_key") or "").strip() or os.environ.get("HUNTER_API_KEY", "").strip() or None)
    out["enabled"] = bool(out["enabled"])
    try:
        out["per_lookup"] = max(1, min(10, int(out["per_lookup"])))   # Hunter's free plan shows 10 at most
    except (TypeError, ValueError):
        out["per_lookup"] = DEFAULTS["per_lookup"]
    for k in ("cache_days", "keep_days", "monthly_budget"):
        try:
            out[k] = max(0, float(out[k]))
        except (TypeError, ValueError):
            out[k] = DEFAULTS[k]
    return out


def company_key(company: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (company or "").lower()).strip("-") or "unknown"


def company_label(company: str) -> str:
    s = str(company or "")
    return s if any(ch.isupper() for ch in s) or " " in s else s.replace("-", " ").replace("_", " ").title()


# ---------- Hunter ----------

class Hunter:
    """A tiny Hunter.io client. The key goes in a header and never into logs or errors."""

    def __init__(self, key: str, client: httpx.Client | None = None):
        if not key:
            raise ContactsError("no Hunter key: add yours in Settings, step 9")
        self.key = key
        self.client = client or httpx.Client(timeout=30)
        logging.getLogger("httpx").setLevel(logging.WARNING)

    def _redact(self, text) -> str:
        return str(text).replace(self.key, "<key>")

    def get(self, path: str, **params) -> tuple[dict, float | None, int]:
        """(data, credits used or None, HTTP status)."""
        params = {k: v for k, v in params.items() if v not in (None, "")}
        try:
            r = self.client.get(f"{HUNTER}/{path}", params=params, headers={"X-API-KEY": self.key})
        except Exception as e:
            raise ContactsError(self._redact(f"couldn't reach Hunter: {e}")) from None
        if r.status_code == 401:
            raise ContactsError("Hunter didn't accept the key. Check it in Settings, step 9.")
        if r.status_code == 429:
            raise ContactsError("Hunter says this month's free credits are used up. They reset each month.")
        if r.status_code == 403:
            raise ContactsError("Hunter is limiting requests right now. Try again in a minute.")
        try:
            body = r.json()
        except Exception:
            body = {}
        if r.status_code >= 400:
            errs = body.get("errors") if isinstance(body, dict) else None
            detail = ""
            if isinstance(errs, list) and errs:
                detail = errs[0].get("details") or errs[0].get("id") or ""
            elif isinstance(errs, dict):
                detail = errs.get("details") or ""
            raise ContactsError(self._redact(f"Hunter said no ({r.status_code}){': ' + detail if detail else ''}"))
        used = r.headers.get("X-Credits-Used")
        try:
            used = float(used) if used is not None else None
        except ValueError:
            used = None
        return (body.get("data") or {}) if isinstance(body, dict) else {}, used, r.status_code

    def domain_search(self, *, domain: str | None = None, company: str | None = None, who: str = "recruiters",
                      limit: int = 5, title: str = "") -> tuple[dict, float | None]:
        params = {"domain": domain, "company": None if domain else company, "limit": int(limit)}
        if who == "team":
            params["seniority"] = "senior,executive"
            dept = team_department(title)
            if dept:
                params["department"] = dept
        else:
            params["department"] = "hr"
        data, used, _ = self.get("domain-search", **params)
        return data, used

    def verify(self, email: str) -> tuple[dict, float | None, bool]:
        """(data, credits used, finished). Hunter answers 202 while it's still checking."""
        data, used, status = self.get("email-verifier", email=email)
        return data, used, status != 202

    def account(self) -> dict:
        """Credits left this month, read loosely (Hunter's account reply has changed over time)."""
        data, _, _ = self.get("account")
        req = data.get("requests") if isinstance(data.get("requests"), dict) else {}
        for name in ("credits", "searches"):
            part = req.get(name)
            if isinstance(part, dict) and "available" in part:
                used, avail = float(part.get("used") or 0), float(part.get("available") or 0)
                return {"plan": data.get("plan_name"), "used": used, "available": avail,
                        "left": max(0.0, avail - used), "resets": data.get("reset_date")}
        return {"plan": data.get("plan_name"), "used": None, "available": None, "left": None,
                "resets": data.get("reset_date")}


def client_for(cfg: dict, client: httpx.Client | None = None) -> Hunter:
    return Hunter(settings(cfg)["key"], client)


def team_department(title: str) -> str | None:
    t = f" {(title or '').lower()} "
    for words, dept in TEAM_DEPARTMENTS:
        if any(w in t for w in words):
            return dept
    return None


# ---------- the company's web domain ----------

def registrable(host: str) -> str:
    host = (host or "").lower().strip().strip(".")
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in _TWO_PART:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def _is_company_domain(domain: str) -> bool:
    return bool(domain) and "." in domain and not any(
        domain == d or domain.endswith("." + d) for d in NOT_COMPANY + WEBMAIL)


def posting_emails(text: str) -> list[str]:
    """Email addresses printed in the posting itself (free: no lookup)."""
    seen, out = set(), []
    for m in _EMAIL.findall(text or ""):
        e = m.strip(".").lower()
        local, _, dom = e.partition("@")
        if not dom or local.startswith(("noreply", "no-reply", "donotreply")) or dom.endswith(("png", "jpg", "gif")):
            continue
        if e not in seen:
            seen.add(e)
            out.append(e)
    return out


def guess_domain(job: dict) -> tuple[str | None, str | None]:
    """(domain, how) from the posting, without any lookup: an address printed in
    it, then the posting's own web address when it's the company's site."""
    for e in posting_emails(job.get("description") or ""):
        dom = registrable(e.split("@", 1)[1])
        if _is_company_domain(dom):
            return dom, "posting"
    for url in (job.get("url"), job.get("apply_url")):
        host = urlparse(url or "").hostname or ""
        dom = registrable(host)
        if _is_company_domain(dom):
            return dom, "posting"
    return None, None


def clean_domain(text: str) -> str | None:
    t = (text or "").strip().lower()
    if not t:
        return None
    if "@" in t:
        t = t.split("@", 1)[1]
    host = urlparse(t if "://" in t else "https://" + t).hostname or ""
    dom = registrable(host)
    return dom if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", dom or "") else None


def domain_for(conn, job: dict) -> tuple[str | None, str | None]:
    row = conn.execute("SELECT domain, how FROM company_domains WHERE company = ?",
                       (company_key(job["company"]),)).fetchone()
    if row:
        return row["domain"], row["how"]
    return guess_domain(job)


def set_domain(conn, company: str, domain: str, how: str = "you") -> None:
    conn.execute("INSERT INTO company_domains(company, domain, how, at) VALUES (?,?,?,?) "
                 "ON CONFLICT(company) DO UPDATE SET domain=excluded.domain, how=excluded.how, at=excluded.at",
                 (company_key(company), domain, how, _now().isoformat(timespec="seconds")))
    conn.commit()


# ---------- the stored list ----------

def badge(c: dict) -> str:
    """verified | likely | guessed | posting"""
    if c.get("provider") == "posting":
        return "posting"
    if (c.get("verification") or "") == "valid":
        return "verified"
    srcs = c.get("sources") or []
    if (c.get("provenance") or "") == "inferred" or not srcs or (c.get("confidence") or 0) < 70:
        return "guessed"
    return "likely"


BADGE_TEXT = {"verified": "Verified", "likely": "Likely", "guessed": "Guessed", "posting": "From the posting"}
BADGE_HELP = {
    "verified": "Hunter checked that this mailbox exists.",
    "likely": "Found on public web pages; not checked with the mail server.",
    "guessed": "Built from the company's usual email pattern. It may bounce: Verify first.",
    "posting": "Printed in the job posting.",
}


def _row(r) -> dict:
    c = dict(r)
    c["sources"] = json.loads(c.get("sources") or "[]")
    c["name"] = " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x) or None
    c["badge"] = badge(c)
    c["badge_text"] = BADGE_TEXT[c["badge"]]
    c["badge_help"] = BADGE_HELP[c["badge"]]
    if c["verification"] == "accept_all":
        c["badge_help"] += " The company's mail server accepts any address, so it can't be fully checked."
    if c.get("provider") == "monid":
        c["badge_help"] = ("Monid's source checked this address." if c["badge"] == "verified" else
                           "Found by Monid, but nobody checked the address. It may bounce.")
        c["where"], c["first_source"] = f"Monid · address at {c['domain']}", None
        return c
    seen = [s.get("last_seen_on") for s in c["sources"] if s.get("last_seen_on")]
    c["where"] = ("Hunter · seen on " + (f"{len(c['sources'])} page" + ("s" if len(c["sources"]) != 1 else ""))
                  + (f", last {max(seen)[:7]}" if seen else "")) if c["sources"] else "Hunter · email pattern"
    c["first_source"] = next((s.get("uri") for s in c["sources"] if str(s.get("uri") or "").startswith("http")), None)
    return c


def purge(conn, cfg: dict) -> int:
    days = settings(cfg)["keep_days"]
    if not days:
        return 0
    cut = (_now() - timedelta(days=days)).isoformat(timespec="seconds")
    n = conn.execute("DELETE FROM contacts WHERE fetched_at < ?", (cut,)).rowcount
    n += conn.execute("DELETE FROM monid_people WHERE fetched_at < ?", (cut,)).rowcount
    conn.commit()
    return n


def stored(conn, company: str, *, hidden: bool = False) -> list[dict]:
    rows = conn.execute("SELECT * FROM contacts WHERE company = ? AND hidden = ? "
                        "ORDER BY who, (verification = 'valid') DESC, confidence DESC, id",
                        (company_key(company), 1 if hidden else 0)).fetchall()
    return [_row(r) for r in rows]


def last_lookup(conn, company: str, who: str):
    return conn.execute("SELECT * FROM contact_lookups WHERE company = ? AND who = ? AND ok = 1 "
                        "ORDER BY at DESC LIMIT 1", (company_key(company), who)).fetchone()


def credits_this_month(conn) -> float:
    start = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
    v = conn.execute("SELECT COALESCE(SUM(credits), 0) FROM contact_lookups WHERE at >= ?", (start,)).fetchone()[0]
    return float(v or 0)


def do_not_contact(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT email FROM do_not_contact")}


def mark_do_not_contact(conn, email: str, note: str = "") -> None:
    conn.execute("INSERT OR REPLACE INTO do_not_contact(email, at, note) VALUES (?,?,?)",
                 (email.strip().lower(), _now().isoformat(timespec="seconds"), note or None))
    conn.commit()


def hide(conn, company: str, email: str) -> None:
    conn.execute("UPDATE contacts SET hidden = 1 WHERE company = ? AND email = ?",
                 (company_key(company), email.strip().lower()))
    conn.commit()


def forget(conn, company: str) -> int:
    """Delete a company's contacts and its domain. The credit log stays, so the
    monthly count stays right."""
    key = company_key(company)
    n = conn.execute("DELETE FROM contacts WHERE company = ?", (key,)).rowcount
    n += conn.execute("DELETE FROM monid_people WHERE company = ? AND email IS NULL", (key,)).rowcount
    conn.execute("DELETE FROM monid_people WHERE company = ?", (key,))
    conn.execute("DELETE FROM monid_searches WHERE company = ?", (key,))
    conn.execute("DELETE FROM company_domains WHERE company = ?", (key,))
    conn.execute("UPDATE contact_lookups SET ok = 0 WHERE company = ?", (key,))   # a new Find looks again
    conn.commit()
    return n


def _log_lookup(conn, company, domain, who, credits, found, ok, note="") -> None:
    conn.execute("INSERT INTO contact_lookups(at, company, domain, who, provider, credits, found, ok, note) "
                 "VALUES (?,?,?,?,?,?,?,?,?)",
                 (_now().isoformat(timespec="seconds"), company_key(company), domain, who, "hunter",
                  float(credits or 0), int(found), 1 if ok else 0, note or None))
    conn.commit()


def _save(conn, company: str, domain: str | None, who: str, e: dict) -> None:
    email = str(e.get("value") or "").strip().lower()
    if not email or "@" not in email:
        return
    ver = e.get("verification") if isinstance(e.get("verification"), dict) else {}
    srcs = [{k: s.get(k) for k in ("domain", "uri", "extracted_on", "last_seen_on", "still_on_page")}
            for s in (e.get("sources") or [])[:20] if isinstance(s, dict)]
    linkedin = e.get("linkedin")
    if linkedin and not str(linkedin).startswith("http"):
        linkedin = None   # only a full link that Hunter gave; Scout never looks LinkedIn up
    conn.execute(
        """INSERT INTO contacts(company, domain, who, email, type, first_name, last_name, position, department,
                                seniority, confidence, verification, verified_at, provenance, sources, linkedin,
                                provider, fetched_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(company, email) DO UPDATE SET
             domain=excluded.domain, who=excluded.who, type=excluded.type, first_name=excluded.first_name,
             last_name=excluded.last_name, position=excluded.position, department=excluded.department,
             seniority=excluded.seniority, confidence=excluded.confidence,
             verification=COALESCE(excluded.verification, contacts.verification),
             verified_at=COALESCE(excluded.verified_at, contacts.verified_at), provenance=excluded.provenance,
             sources=excluded.sources, linkedin=excluded.linkedin, fetched_at=excluded.fetched_at""",
        (company_key(company), domain, who, email, e.get("type"), e.get("first_name"), e.get("last_name"),
         e.get("position"), e.get("department"), e.get("seniority"),
         int(e["confidence"]) if isinstance(e.get("confidence"), (int, float)) else None,
         ver.get("status"), ver.get("date"), e.get("provenance"), json.dumps(srcs), linkedin, "hunter",
         _now().isoformat(timespec="seconds")))


def find(conn, cfg: dict, job: dict, who: str = "recruiters", refresh: bool = False,
         hunter: Hunter | None = None) -> dict:
    """Look up people at the job's company (only when asked). Uses the stored list
    while it's fresh, so a second job at the same company costs nothing."""
    if who not in WHO:
        raise ContactsError('who is "recruiters" or "team"')
    s = settings(cfg)
    if not s["enabled"]:
        raise ContactsError("Hiring contacts are off. Turn them on in Settings, step 9.")
    purge(conn, cfg)
    company = job["company"]
    last = last_lookup(conn, company, who)
    if last and not refresh:
        age = _now() - datetime.fromisoformat(last["at"])
        if age < timedelta(days=s["cache_days"]):
            return {"from_cache": True, "credits_used": 0, "looked_up_at": last["at"], "who": who,
                    "people": [c for c in stored(conn, company) if c["who"] == who],
                    "message": "Already looked up; no credits used."}
    used_now = credits_this_month(conn)
    left = s["monthly_budget"] - used_now
    if left < 1:
        raise ContactsError(f"This month's budget of {s['monthly_budget']:g} Hunter credits is used up "
                            "(contacts.monthly_budget in config.yaml).")
    if not s["key"]:
        raise ContactsError("Add your free Hunter key in Settings, step 9, first.")
    hunter = hunter or client_for(cfg)
    domain, how = domain_for(conn, job)
    limit = int(min(s["per_lookup"], left))
    try:
        data, used = hunter.domain_search(domain=domain, company=None if domain else company_label(company),
                                          who=who, limit=limit, title=job.get("title") or "")
    except ContactsError as e:
        _log_lookup(conn, company, domain, who, 0, 0, False, str(e)[:200])
        raise
    emails = [e for e in (data.get("emails") or []) if isinstance(e, dict)]
    if not domain and data.get("domain"):
        domain = str(data["domain"]).lower()
        set_domain(conn, company, domain, "hunter")
    for e in emails:
        _save(conn, company, domain, who, e)
    credits = used if used is not None else float(len(emails))
    _log_lookup(conn, company, domain, who, credits, len(emails), True)
    if data.get("country"):
        conn.execute("UPDATE company_domains SET country = ? WHERE company = ?",
                     (str(data["country"]).upper()[:2], company_key(company)))
    conn.commit()
    people = [c for c in stored(conn, company) if c["who"] == who]
    msg = (f"Found {len(emails)} {'person' if len(emails) == 1 else 'people'} at {domain or company_label(company)}"
           f" ({credits:g} credit{'s' if credits != 1 else ''} used)." if emails else
           f"Hunter found nobody for that at {domain or company_label(company)}; no credits used. "
           "Check the company's web address, or try the other kind of contact.")
    return {"from_cache": False, "credits_used": credits, "domain": domain, "who": who, "people": people,
            "message": msg}


def verify(conn, cfg: dict, company: str, email: str, hunter: Hunter | None = None) -> dict:
    s = settings(cfg)
    if not s["enabled"]:
        raise ContactsError("Hiring contacts are off. Turn them on in Settings, step 9.")
    if s["monthly_budget"] - credits_this_month(conn) < 0.5:
        raise ContactsError("This month's Hunter budget is used up.")
    hunter = hunter or client_for(cfg)
    data, used, done = hunter.verify(email)
    if not done:
        return {"done": False, "message": "Hunter is still checking that address. Try Verify again in a minute."}
    status = str(data.get("status") or data.get("result") or "unknown")
    conn.execute("UPDATE contacts SET verification = ?, verified_at = ? WHERE company = ? AND email = ?",
                 (status, _now().date().isoformat(), company_key(company), email.strip().lower()))
    _log_lookup(conn, company, None, "verify", used if used is not None else 0.5, 1, False)
    conn.commit()
    words = {"valid": "The mailbox exists.", "invalid": "That address doesn't exist; don't use it.",
             "accept_all": "The company accepts mail for any address, so it can't be fully checked.",
             "webmail": "That's a personal webmail address.", "disposable": "That's a throwaway address.",
             "unknown": "Hunter couldn't tell."}
    return {"done": True, "status": status, "message": words.get(status, f"Hunter says: {status}.")}


def view(conn, cfg: dict, job: dict) -> dict:
    """Everything the job page's People to reach panel shows. No network."""
    from . import monid   # monid.py uses this module
    s = settings(cfg)
    company = job["company"]
    purge(conn, cfg)
    domain, how = domain_for(conn, job)
    crow = conn.execute("SELECT country FROM company_domains WHERE company = ?", (company_key(company),)).fetchone()
    blocked = do_not_contact(conn)
    people = stored(conn, company)
    for p in people:
        p["do_not_contact"] = p["email"] in blocked
        p["other_domain"] = p["provider"] == "monid" and not monid.address_fits(p["domain"], company, domain)
    known = {p["email"] for p in people}
    posting = [{"email": e, "badge": "posting", "badge_text": BADGE_TEXT["posting"], "badge_help": BADGE_HELP["posting"],
                "do_not_contact": e in blocked}
               for e in posting_emails(job.get("description") or "") if e not in known]
    looked = {w: (r["at"] if (r := last_lookup(conn, company, w)) else None) for w in WHO}
    used = credits_this_month(conn)
    return {
        "enabled": s["enabled"], "has_key": bool(s["key"]), "company": company_label(company),
        "domain": domain, "domain_how": how, "eu": bool(crow and crow["country"] in EU),
        "people": people, "posting": posting, "looked": looked, "per_lookup": s["per_lookup"],
        "budget": s["monthly_budget"], "used": used, "left": max(0.0, s["monthly_budget"] - used),
        "who_names": WHO, "signup": SIGNUP, "monid": monid.view(conn, cfg, company),
    }


def mailto(email: str, subject: str, body: str) -> str:
    return f"mailto:{quote(email, safe='@')}?subject={quote(subject or '')}&body={quote(body or '')}"
