# Plan: hiring contacts on each job

Approved by the maintainer on 2026-12-12 and built the same day. See "Status"
at the end for what is and isn't verified.

## What it does

A job page gets a **People to reach** panel. It lists recruiters, HR people and
the hiring team at that company, each with an email, their title, a badge that
says how sure the address is, and where it was seen. From any person you can
open a short email draft, written only from your resume. You send it yourself
from your own email app; Scout never sends anything.

## Where the people come from

- **Hunter.io**, with your own free API key (50 credits a month, about one
  credit per email found, nothing when nothing is found, half a credit to
  verify). The key lives only in your gitignored `config.yaml` (or the
  `HUNTER_API_KEY` environment variable). It is never shown on a page, never
  logged, never sent anywhere but Hunter (as a header), and Claude can't read
  or change it through MCP.
- **Emails printed in the posting** (like careers@company.com), for free.

Ruled out: Apollo (its API terms bar building it into another product or
using someone else's key without approval), Snov.io (no API on the free plan),
scraping LinkedIn, and pinging mail servers to guess addresses.

## How it saves credits

- It is off until you turn it on in Settings, step 9, and only looks people
  up when you press **Find** on a job. Nothing runs in the background.
- Each company is looked up once and the list is kept for 30 days
  (`contacts.cache_days`); every job at that company uses the same list.
- Each search asks for at most `contacts.per_lookup` people (default 5).
- A monthly budget (`contacts.monthly_budget`, default 50) stops lookups before
  Hunter would refuse them.
- Contacts are deleted after 90 days (`contacts.keep_days`), and **Forget this
  company** deletes them at once.

## Finding the right company

Job boards name companies by a board slug, which can match more than one
company. Scout uses, in order: an email domain in the posting, the posting's
own web address when it isn't a job board, Hunter's match for the company
name, and the domain you type in **Wrong company?**.

## Badges

- **Verified**: Hunter checked the mailbox recently.
- **Likely**: seen on a public page, good confidence.
- **Guessed**: built from the company's email pattern, or low confidence.
- **In the posting**: printed in the job post.

## Drafts, not sending

The draft greets the person by first name, says which role you mean, gives
one or two facts from your resume, and asks one short question. Like cover
letters, every sentence is checked: a skill or number that isn't on your
resume is dropped, and the plain template is used if the model fails. You can
edit it, open it in your email app (a mailto link), copy it, or mark it sent.
**Don't contact** keeps an address out of every list and refuses drafts to it.

Write to one person about one job. Don't send bulk or marketing email; honor
anyone who asks you to stop.

## Claude (MCP)

`find_contacts(job_id, who, refresh)` and `draft_outreach(job_id, email)`.
There is no tool to send email.

## Status

Built and tested with a fake Hunter (`tests/test_contacts.py`). Not yet
verified: a real Hunter key and response, the account endpoint behind
**Test key**, and a real draft from qwen2.5.

## Monid's free people search (2026-12-15)

A second, free source next to Hunter, off by default (`contacts.monid.enabled`,
code in `jobhunt/monid.py`). Find lists people at the company from LinkedIn
data; Get email looks up one person's work email. Both are Monid's $0 tools, so
the earlier "no LinkedIn" choice was relaxed for this: Monid collects the data,
Scout never opens LinkedIn. Scout still never sends an email.
