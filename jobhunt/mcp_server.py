"""Optional MCP server: lets Claude (Desktop or Code) use Scout.

With it the user can run all of Scout from Claude: find and review jobs, tailor
resumes, fill and send applications, change settings and switch resumes. Claude
is the brain (reviews, wording, relaying the user's answers); Scout is the hands
(fetching, fast scoring, checking rewrites, PDFs, the browser, storage). Scout
never needs this to run.

Claude starts it once it's in Claude's settings (see README):
    .venv/bin/python -m jobhunt.mcp_server --config /path/to/config.yaml

Talks over stdio, so nothing may be printed to stdout; logs go to stderr.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from . import config
from .llm import Ollama
from .mcp_tools import ScoutTools

INSTRUCTIONS = """Scout is the user's local job-hunt app. It fetches jobs from company career
boards every hour, fast-scores each against the user's resume, tailors resumes, fills
in applications, and keeps everything on the user's computer. Through these tools the
user can run all of Scout from this chat.

Typical flow: search_jobs -> get_job -> compare with get_profile -> save_review (your
review ranks the board) -> tailor_resume with your rewrites -> start_application (opens
the form in a browser window on the user's computer and fills what Scout knows) ->
ask the user about every field marked "needs you" and send their answers with
answer_fields -> show them the filled form -> submit_application only after they say
yes for this job. Only call refresh_jobs if the user asks for fresh jobs or the list is
empty. daily_summary and list_applications show what's sent and what's waiting.

Rules: when rewriting, use only what the resume says; never add a skill, tool, number,
employer or responsibility. Scout blocks rewrites that add skills or numbers; tell the
user about blocked ones instead of retrying with invented facts. Never answer salary,
visa/sponsorship, demographic or legal/certification questions on the user's behalf:
ask them and pass their exact answer. Never submit without the user's clear yes for
that specific job. If a form has a CAPTCHA, the user solves it and submits in the
browser window themselves.

Hiring contacts (find_contacts, draft_outreach) are optional and spend the user's own
Hunter credits, so look people up only when the user asks. Scout never emails anyone:
show the draft and let the user send it from their own email, one person at a time."""


def _server_class():
    try:  # MCP Python SDK 2.x
        from mcp.server.mcpserver import MCPServer
        return MCPServer
    except ImportError:  # 1.x
        from mcp.server.fastmcp import FastMCP
        return FastMCP


def build_server(tools: ScoutTools):
    server = _server_class()("scout", instructions=INSTRUCTIONS)

    @server.tool()
    def refresh_jobs() -> dict:
        """Fetch new postings from the user's job sources and fast-score them.
        Can take a minute. Returns counts of fetched, new and closed jobs."""
        return tools.refresh_jobs()

    @server.tool()
    def search_jobs(text: str = "", min_score: float = 0, status: str = "", remote_only: bool = False,
                    sort: str = "score", limit: int = 20, offset: int = 0) -> list[dict]:
        """The user's jobs, best first. text: every word must match the title, company, location
        or description. min_score: 0-100. status: '' (all but hidden), new, saved, applied or hidden.
        sort: score, new (first seen) or posted. limit: 1-100; offset skips that many, to page past
        the first 100. review_score is a careful review
        if one was saved; fast_score is Scout's quick match score."""
        return tools.search_jobs(text, min_score, status, remote_only, sort, limit, offset)

    @server.tool()
    def get_job(job_id: str) -> dict:
        """Everything about one job: full description, apply link, fast-score breakdown (meaning
        match, skills matched and missing, fit checks), any saved review, the application state,
        and a link to open it in Scout's dashboard."""
        return tools.get_job(job_id)

    @server.tool()
    def get_profile() -> dict:
        """The user's resume (text, summary and every bullet by id) plus their target titles,
        locations, level and years of experience. Read before reviewing or tailoring."""
        return tools.get_profile()

    @server.tool()
    def save_review(job_id: str, score: float, verdict: str, strengths: list[str] | None = None,
                    gaps: list[str] | None = None, highlight: list[str] | None = None) -> dict:
        """Save your careful review of one job so it shows in Scout and ranks the list.
        score: 0-100 (90+ clearly qualified, 70-89 good fit, 50-69 stretch, under 50 poor fit).
        verdict: one sentence. strengths/gaps: up to 4 each. highlight: up to 3 resume items to
        lead with for this job. Judge only from what the resume shows."""
        return tools.save_review(job_id, score, verdict, strengths, gaps, highlight)

    @server.tool()
    def set_job_status(job_id: str, status: str) -> dict:
        """Mark a job new, saved, applied or hidden (hidden jobs drop out of the list)."""
        return tools.set_job_status(job_id, status)

    @server.tool()
    def tailor_resume(job_id: str, bullet_rewrites: dict[str, str] | None = None,
                      summary: str | None = None, pdf: bool = True) -> dict:
        """Make a tailored resume for one job. bullet_rewrites: {bullet id from get_profile: new
        text}; summary: optional new summary. Scout reorders bullets and skills for the job, checks
        each rewrite (no new skills, no new numbers, not much longer), keeps the ones that pass,
        and builds the PDF. Returns the files, blocked rewrites with reasons, and skill gaps it
        did not add. With no rewrites it only reorders."""
        return tools.tailor_resume(job_id, bullet_rewrites, summary, pdf)

    @server.tool()
    def start_application(job_id: str, show_browser: bool = True) -> dict:
        """Open the job's application form in a browser window on the user's computer and fill
        everything Scout knows (profile, saved answers, the tailored resume PDF). Returns every
        field with a number n, its value, and status "filled" or "needs you", plus
        blocking_submit: the field numbers that must be answered (or their guess OK'd) before
        submitting. Optional fields can stay empty. Takes up to a minute. The window stays open until submit_application or close_application."""
        return tools.start_application(job_id, show_browser)

    @server.tool()
    def answer_fields(job_id: str, answers: dict[str, str]) -> dict:
        """Fill fields of the open application: {field number n: value}. For dropdowns and
        radio buttons use one of the field's options exactly; for checkbox groups separate
        choices with ";". Use the user's own words for anything personal or sensitive. To accept
        Scout's guess for a "needs you" field after the user agrees, send that same value."""
        return tools.answer_fields(job_id, answers)

    @server.tool()
    def submit_application(job_id: str, user_confirmed: bool = False) -> dict:
        """Press Submit on the open application. Only after the user saw the filled form and said
        yes for this job (then pass user_confirmed=true). Refused while a required field is empty,
        a guess hasn't been OK'd, or the form has a CAPTCHA. Marks the job applied when the site confirms."""
        return tools.submit_application(job_id, user_confirmed)

    @server.tool()
    def close_application(job_id: str, submitted_myself: bool = False) -> dict:
        """Close the application window without Scout submitting. submitted_myself=true if the
        user pressed Submit in the window themselves, so the job is marked applied. Answers the
        user typed in the window are remembered for next time."""
        return tools.close_application(job_id, submitted_myself)

    @server.tool()
    def list_applications() -> dict:
        """Applications open right now, ones waiting on the user (queued by auto mode, filled but
        not sent, or tailored and approved), and ones already sent."""
        return tools.list_applications()

    @server.tool()
    def list_approvals() -> dict:
        """Forms Scout filled in "Ask me first" mode and is waiting on: job, score, what was filled
        and from where, what to check. Personal and sensitive values aren't included."""
        return tools.list_approvals()

    @server.tool()
    def answer_approval(approval_id: int, action: str, user_confirmed: bool = False) -> dict:
        """Answer one waiting request. action "skip" hides the job. action "apply" fills the form
        again, checks it still matches what was approved, and submits: only after the user saw the
        request and said yes for this job (then pass user_confirmed=true)."""
        return tools.answer_approval(approval_id, action, user_confirmed)

    @server.tool()
    def application_log(limit: int = 50) -> dict:
        """Applications sent, newest first, with how each was sent (you, claude, dashboard, phone,
        auto) and the confirmation the site showed."""
        return tools.application_log(limit)

    @server.tool()
    def find_contacts(job_id: str, who: str = "recruiters", refresh: bool = False) -> dict:
        """People at the job's company: who "recruiters" (recruiters and HR) or "team" (managers and
        leads on the hiring team), with name, role, email, how sure (Verified, Likely, Guessed) and
        where the email came from. Uses the user's own Hunter credits (about 1 per email found) unless
        the company was looked up in the last 30 days; refresh=true looks again. Needs hiring contacts
        turned on in Settings, step 9. Scout never emails these people."""
        return tools.find_contacts(job_id, who, refresh)

    @server.tool()
    def find_people_free(job_id: str, who: str = "recruiters", refresh: bool = False) -> dict:
        """People at the job's company through Monid's free search (LinkedIn data, 30 searches a day), with
        name, title, employer and profile link, but no email yet. same_company false means only the name
        looks similar, so tell the user to check. Only when the user asks; needs Monid turned on in
        Settings, step 9."""
        return tools.find_people_free(job_id, who, refresh)

    @server.tool()
    def get_person_email(job_id: str, person_id: int) -> dict:
        """The work email of one person from find_people_free (free, 30 a day, 3 a minute, up to a minute
        each). Only for people the user picked. They then count as a contact for draft_outreach."""
        return tools.get_person_email(job_id, person_id)

    @server.tool()
    def draft_outreach(job_id: str, email: str) -> dict:
        """A short email draft to one contact of this job, written only from the user's resume
        (checked like the cover letter). The user reads, edits and sends it themselves; there is no
        send tool, and contacts marked Don't contact are refused."""
        return tools.draft_outreach(job_id, email)

    @server.tool()
    def daily_summary(hours: int = 24) -> dict:
        """What happened lately: new and strong matches, applications sent (and how many by auto
        mode), and what's waiting on the user."""
        return tools.daily_summary(hours)

    @server.tool()
    def learning_progress() -> dict:
        """How Scout is learning from the user: jobs they kept and hid, the learned score in use
        (checked on held-out jobs), week-by-week accuracy, and their Ask Scout ratings.
        Turning learning on is update_settings {"learning.auto": true, "scoring.learned": true},
        after the user's yes."""
        return tools.learning_progress()

    @server.tool()
    def get_settings() -> dict:
        """Scout's settings: brain, profile (titles, locations, level), job sources, auto mode,
        applicant details used on forms, refresh interval, and which keys can be changed."""
        return tools.get_settings()

    @server.tool()
    def update_settings(changes: dict) -> dict:
        """Change settings, e.g. {"profile.target_titles": ["data analyst"], "auto.min_score": 85,
        "sources.greenhouse": ["stripe", "figma"], "sources.careers": ["https://example.com/careers"],
        "applicant.phone": "..."}. Only the keys listed
        by get_settings can change. Confirm with the user before turning auto mode on."""
        return tools.update_settings(changes)

    @server.tool()
    def list_resumes() -> list[dict]:
        """The user's resume versions, with the one in use marked active."""
        return tools.list_resumes()

    @server.tool()
    def use_resume(path: str) -> dict:
        """Switch to another resume version (path from list_resumes). All jobs are re-scored
        against it and old reviews are cleared."""
        return tools.use_resume(path)

    return server


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="jobhunt.mcp_server", description="Scout MCP server (stdio)")
    ap.add_argument("--config", default=os.environ.get("SCOUT_CONFIG", "config.yaml"))
    args = ap.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="scout: %(message)s")
    cfg = config.load(args.config)
    tools = ScoutTools(cfg, ollama=Ollama(cfg["ollama_url"]), config_path=args.config)
    build_server(tools).run(transport="stdio")


if __name__ == "__main__":
    main()
