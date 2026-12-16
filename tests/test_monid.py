"""Monid's free people search (monid.py), with a fake monid command. Everyone here is made up."""

import json
import subprocess

import pytest
from fastapi.testclient import TestClient

from jobhunt import config as config_mod
from jobhunt import contacts, monid, outreach
from jobhunt.mcp_tools import ScoutTools
from jobhunt.server import create_app
from test_contacts import home, job, load, make_home  # noqa: F401

JID = "greenhouse:northwind-labs:7"
ON = {"monid": {"enabled": True}}


def person(name, company="Northwind Labs", title="Recruiter", link=None):
    return {"name": name, "title": title, "company": company, "location": "Chicago, Illinois",
            "linkedinUrl": link or "https://www.linkedin.com/in/made-up-" + name.split()[0].lower()}


def reply(output=None, http=200, status="COMPLETED"):
    return {"status": status, "output": output, "providerResponse": {"httpStatus": http}}


class FakeMonid:
    def __init__(self, people=None, email=None):
        self.people, self.email, self.calls, self.raw = people or {}, email, [], None

    def __call__(self, args, **kw):
        tool, body = args[args.index("-e") + 1], json.loads(args[args.index("-i") + 1])
        self.calls.append((tool, body))
        if self.raw is not None:
            return subprocess.CompletedProcess(args, 1, self.raw, "")
        if tool == monid.FREE["search"]:
            found = self.people.get(body["title"])
            out = reply({"people": found}) if found else reply(None, 404)
        else:
            out = reply(self.email) if self.email else reply(None, 404)
        return subprocess.CompletedProcess(args, 0, json.dumps(out), "")


@pytest.fixture
def fake(monkeypatch):
    f = FakeMonid({"Recruiter": [person("Dana Okafor"), person("Sam Other", "The Northwind Labs Group")]},
                  {"email": "Dana.Okafor@northwind-labs.test", "verified": True})
    monkeypatch.setattr(monid, "command", lambda: "/fake/monid")
    monkeypatch.setattr(monid.subprocess, "run", f)
    return f


def test_off_by_default_and_only_free_tools(home, fake):
    c, conn = load(make_home(home))
    with pytest.raises(contacts.ContactsError, match="Monid search is off"):
        monid.find(conn, c, job(conn))
    assert not monid.enabled({}) and fake.calls == []
    assert all(e.startswith("/free/") for e in monid.FREE.values())


def test_company_names_must_match():
    assert monid.same_company("Northwind Labs, Inc.", "northwind-labs")
    assert monid.same_company("OpenWidget", "Open Widget")
    assert not monid.same_company("The Fountain Group", "Fountain")
    assert not monid.same_company(None, "Fountain")


def test_addresses_that_do_not_fit_the_company():
    assert monid.address_fits("northwind-labs.test", "northwind-labs", "northwind-labs.test")
    assert not monid.address_fits("old-job.test", "northwind-labs", "northwind-labs.test")
    assert monid.address_fits("tryglobex.test", "globex", None) and monid.address_fits("cow.test", "CoW Swap", None)
    assert not monid.address_fits("college.edu", "globex", None)
    assert not monid.address_fits("old-job.test", "globex", None)


def test_titles_follow_the_job():
    assert monid.titles_for("recruiters", "Anything")[0] == "Recruiter"
    assert monid.titles_for("team", "Senior Software Engineer")[0] == "Engineering Manager"
    assert monid.titles_for("team", "Data Analyst")[0] == "Head of Data"
    assert monid.titles_for("team", "Barista") == monid.ANY_TEAM


def test_find_then_email_then_draft(home, fake):
    c, conn = load(make_home(home, key=None, **ON))
    out = monid.find(conn, c, job(conn))
    assert [p["name"] for p in out["people"]] == ["Dana Okafor"]        # the similar company is left out
    assert fake.calls == [("/free/linkedin/search", {"title": "Recruiter", "company": "Northwind Labs", "limit": 10})]
    assert monid.find(conn, c, job(conn))["from_cache"] and len(fake.calls) == 1
    got = monid.get_email(conn, c, "northwind-labs", out["people"][0]["id"])
    assert got["email"] == "dana.okafor@northwind-labs.test"
    assert fake.calls[-1][1] == {"url": "https://www.linkedin.com/in/made-up-dana"}
    saved = contacts.stored(conn, "northwind-labs")[0]
    assert saved["badge"] == "verified" and saved["where"] == "Monid · address at northwind-labs.test"
    assert monid.people(conn, "northwind-labs") == []                   # now in the contacts list
    assert outreach.draft(conn, c, JID, got["email"])["body"].startswith("Hi Dana,")
    assert contacts.credits_this_month(conn) == 0
    assert contacts.last_lookup(conn, "northwind-labs", "recruiters") is None   # Hunter can still look
    assert contacts.forget(conn, "northwind-labs") == 1
    assert monid.last_search(conn, "northwind-labs", "recruiters") is None


def test_similar_company_is_flagged_when_nobody_matches(home, fake):
    c, conn = load(make_home(home, **ON))
    fake.people = {"Talent Acquisition": [person("Sam Other", "The Northwind Labs Group"),
                                          person("Bad Link", link="javascript:alert(1)")]}
    out = monid.find(conn, c, job(conn))
    assert len(fake.calls) == monid.MAX_SEARCHES
    assert [(p["name"], p["same"]) for p in out["people"]] == [("Sam Other", 0)]
    assert "check the company" in out["message"]


def test_no_email_found_and_limits(home, fake):
    c, conn = load(make_home(home, **ON))
    pid = monid.find(conn, c, job(conn))["people"][0]["id"]
    fake.email = None
    for _ in range(3):
        assert monid.get_email(conn, c, "northwind-labs", pid)["email"] is None
    with pytest.raises(contacts.ContactsError, match="a minute"):
        monid.get_email(conn, c, "northwind-labs", pid)
    n = len(fake.calls)
    conn.execute("DELETE FROM monid_calls")
    conn.executemany("INSERT INTO monid_calls VALUES (?, 'search')", [(contacts._now().isoformat(),)] * 30)
    with pytest.raises(contacts.ContactsError, match="used up"):
        monid.find(conn, c, job(conn), refresh=True)
    assert len(fake.calls) == n


@pytest.mark.parametrize("raw,says", [
    ('monid: error: No active API key. Run "monid keys add"', "isn't signed in"),
    (json.dumps({"error": {"code": "RATE_LIMITED", "message": "Rate limited"}}), "free limit"),
    (json.dumps(reply(None, 503)), "couldn't look that up"),
    (json.dumps(reply(None, None, "BLOCKED")), "stopped this"),
    ("garbage", "can read"),
])
def test_errors_in_plain_words(fake, raw, says):
    fake.raw = raw
    with pytest.raises(contacts.ContactsError, match=says):
        monid.run("search", {"title": "Recruiter"})


def test_not_installed(monkeypatch):
    monkeypatch.setattr(monid, "command", lambda: None)
    with pytest.raises(contacts.ContactsError, match="isn't installed"):
        monid.run("search", {})


def test_pages_settings_and_claude(home, fake):
    cfg = make_home(home, key=None)
    app = TestClient(create_app(cfg, schedule=False))
    assert "Free search (Monid)" not in app.get(f"/job/{JID}").text
    app.post("/setup", data={"target_titles": "data analyst", "locations": "IL", "contacts_shown": "1",
                             "contacts_enabled": "on", "monid_enabled": "on"})
    assert config_mod.load_raw(cfg)["contacts"]["monid"] == {"enabled": True}
    assert "Also search with Monid" in app.get("/setup").text
    r = app.post(f"/job/{JID}/monid/find", data={"who": "recruiters"})
    assert "Dana Okafor" in r.text and "Get email" in r.text and "Hunter credits left" not in r.text
    c, conn = load(cfg)
    pid = monid.people(conn, "northwind-labs")[0]["id"]
    r = app.post(f"/job/{JID}/monid/email", data={"person": pid})
    assert "dana.okafor@northwind-labs.test" in r.text and "Draft email" in r.text and ">Verify<" not in r.text
    t = ScoutTools(c, conn=conn, config_path=cfg)
    out = t.find_people_free(JID, refresh=True)
    assert out["message"].startswith("Found") and t.get_settings()["contacts"]["monid"] is True
    assert t.get_person_email(JID, pid)["email"] == "dana.okafor@northwind-labs.test"
