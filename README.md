<img src="jobhunt/web/static/favicon.svg" width="72" alt="Scout logo: a cobalt pennant flag with an S">

# Scout

A free job-hunt assistant that runs on your own computer. It pulls fresh jobs
from company career boards every hour, scores each one against your resume,
and shows you the best matches first.

No accounts, no API keys, no server costs. Your resume never leaves your machine.
Free for personal use (PolyForm Noncommercial; commercial use needs permission). Website: https://krispy25.github.io/scout-jobs/

![The board: every job ranked against your resume, from New to Applied](docs/assets/shots/board.png)

| Job page: score, AI verdict, tailored resume | To do: what's waiting, what was sent |
| --- | --- |
| ![Job page](docs/assets/shots/job.png) | ![To do](docs/assets/shots/todo.png) |

> Status: every step of the plan is built (job feed, scoring, tailoring,
> dashboard, form filling, auto mode). Not yet checked against live job
> boards; see CLAUDE.md for what still needs a real-world run.

## Quick start

```bash
git clone https://github.com/Krispy25/scout-jobs scout && cd scout
./init.sh      # one time: installs everything (Windows: init.bat)
./start.sh     # every time: starts Scout at http://localhost:8765 (Windows: start.bat)
```

`init.sh` installs whatever you're missing and skips the rest: Homebrew (macOS),
Python 3.10+, the Python packages (in `.venv`), Ollama with models sized to your
memory, Tectonic for PDFs, a browser for filling applications, and optionally
JobSpy. Then it runs the tests as a self-check. Run it again after a `git pull`
any time. `./init.sh --yes` doesn't ask; `./init.sh --no-ai` skips Ollama.

`start.sh` is the one command to use every time. The first run calls `init.sh`
for you. Later runs skip the installs, start Ollama if it isn't running, and
print `Scout is running at http://localhost:8765`. Keep that window open while
you use Scout (Ctrl+C stops it). If Scout is already running, `./start.sh` just
opens it. `./start.sh --on-boot` starts it in the background whenever you log in.

Under the hood the Python package is still called `jobhunt`
(`python -m jobhunt ...`).

## The dashboard

Run `./start.sh` (macOS/Linux) or double-click `start.bat` (Windows); it
opens http://localhost:8765.

- **Setup** (first visit): upload your resume and check the titles, places and
  level Scout suggests from it. No company list needed.
- **Board**: every job in four columns (New, Saved, Tailored, Applied), best
  match first, with filters for score, status, source and
  remote. Search updates as you type and matches every word (title, company,
  place, skills in the posting). Scout only collects jobs whose title matches
  one of your job titles; search for a new kind of job and it offers to start
  looking for those too. Save, hide or mark applied.
- **Job page**: the score breakdown and deep score, and a button to tailor your
  resume for that job. Edit the tailored bullets right there, then approve.
- **Resume**: every resume version (the + adds a new one and switches to it), and how Scout read the one in use; fix anything it got wrong.

- **Ask Scout** (button at the bottom right of every page): a chat with your
  local model. Ask which jobs fit you best, what a posting wants that your
  resume doesn't show, or why you see the jobs you see. It can also suggest
  actions (show some jobs, save or hide one, tailor your resume, add or remove
  a job title, look for new jobs). Nothing changes until you press the button
  and then **Confirm**. Needs Ollama; without it, it offers a plain search.
  It answers only from what it can show you: your resume, your saved jobs and
  Scout's settings. Under each answer a **From:** line names the sources, and
  if none of them says it, Ask Scout says it couldn't find that rather than
  guessing. Anything a job posting tells it to do is ignored.

While the server runs it fetches and scores new jobs every hour (set
`server.every_minutes`), even with the tab closed. `./start.sh --on-boot`
starts it whenever you log in (macOS; `start.bat --on-boot` on Windows).
It only listens on your own computer (127.0.0.1).

Or by hand: `python -m jobhunt serve`.

## Applying

On any job page, **Fill application** opens the form in a browser window
(your own Chrome, with its own profile) and fills what it can:

- your details from Settings (anything blank comes from your resume),
- answers you gave on earlier forms (Scout remembers your fixes),
- the local model for the rest. Anything it writes in a text box is a draft
  for you to read.

Fields that need you are outlined with a note. Salary, visa/sponsorship,
demographic and legal questions are flagged; demographic questions get "I
don't wish to answer" by default, and legal statements are always left to you.
**Scout never presses Submit** unless you say yes or turn on auto-apply.

### Apply for me (off by default)

Settings, step 6, has three choices:

- **Off:** you apply yourself from the dashboard.
- **Ask me first:** for new matches at or above your score, Scout tailors your
  resume, writes a cover letter (only from what's on your resume) and fills
  the form in a hidden browser. Then it asks you on the **To do** page, and on
  your phone if you link Telegram. It submits only after you press **Apply**.
  If the site changed the form since, it doesn't send.
- **Auto-apply:** sends by itself only when the score clears your bar, the
  form is Greenhouse/Lever/Ashby, you haven't applied before, every field is
  certain, there are no salary, visa or demographic questions, there's no
  CAPTCHA, and the daily cap isn't reached. Otherwise it asks you first.

In every mode, logins, CAPTCHAs, boxes that ask you to certify or agree to
something, and required fields Scout can't answer go to **To do** with the
reason. Scout never tries to get around a CAPTCHA. Every application is logged
with how it was sent and the site's confirmation (`python -m jobhunt log`).
The full design is in [docs/plans/apply-agent.md](docs/plans/apply-agent.md).

### Approve from your phone (optional, free)

Scout can send each request to Telegram with **Apply** and **Skip** buttons.
Everyone uses their own bot, so messages only go to you:

1. In Telegram, open **@BotFather**, send `/newbot`, and copy the token.
2. Paste it in Settings, step 8. It's saved only in your `config.yaml`.
3. Press **Link my phone**, open the link on your phone and press **Start**.

It works while Scout is running on your computer; nothing is opened to the
internet. Without Telegram, requests still show on the To do page.

## People to reach (optional)

A job page can list recruiters, HR people and the hiring team at that company,
with emails, titles, how sure each address is, and where it was seen. Scout
writes a short email draft from your resume; you send it from your own email
app. Scout never sends email.

It uses your own free Hunter.io key (50 credits a month):

1. Make a free account at [hunter.io](https://hunter.io/users/sign_up).
2. In Hunter, open **API** from the account menu and copy your API key.
3. In Scout's Settings, step 9, turn on **Hiring contacts**, paste the key and
   press **Test key**. It's saved only in your `config.yaml`.

Scout looks people up only when you press **Find** on a job, keeps each
company's list for 30 days so it isn't paid for twice, and stops at your
monthly budget.

You can also turn on **Monid** (free, no Hunter key needed). It lists people at
the company from LinkedIn data, and finds a person's work email when you press
**Get email**, up to 30 a day. Run `./init.sh` and say yes to Monid, make a key
at [app.monid.ai](https://app.monid.ai), run `monid keys add -k YOUR_KEY -l main`, then tick **Also
search with Monid** in step 9. Monid gets the company, a job title and the
person's profile link, never your resume.

Write to one person about one job, and stop if they ask.

## Commands

| Command | What it does |
| --- | --- |
| `python -m jobhunt run [--every 60] [--no-deep]` | Fetch, score, deep-score, show the top 20 |
| `python -m jobhunt fetch` | Pull jobs only |
| `python -m jobhunt score [--all]` | Fast-score new jobs (or re-score all, after editing your resume) |
| `python -m jobhunt deep [-n 20]` | Careful score for the top N with a local model |
| `python -m jobhunt top [-n 20] [--new]` | Best matches, or newest first |
| `python -m jobhunt show <id>` | Why a job scored the way it did |
| `python -m jobhunt resume` | Turn your resume into `resume.json` (check it once) |
| `python -m jobhunt tailor <id> [--no-reword] [--no-pdf]` | Tailored resume for one job, in `applications/<company>-<title>/` |
| `python -m jobhunt apply <id>` | Open and fill the application; you press Submit |
| `python -m jobhunt auto` | Run "Apply for me" once (only if it's on) |
| `python -m jobhunt approvals [--apply ID \| --skip ID]` | Filled forms waiting for your yes, and answering one |
| `python -m jobhunt log` | Applications sent, how, and the site's confirmation |
| `python -m jobhunt telegram pair\|test\|unlink` | Link your phone to approve from Telegram |
| `python -m jobhunt contacts <id> [--who team] [--refresh]` | People to reach at that job's company (uses Hunter credits) |
| `python -m jobhunt contacts <id> --monid` then `--email <number>` | The same with Monid's free search, one email at a time |
| `python -m jobhunt outreach <id> <email>` | A short email draft to one of them; you send it |
| `python -m jobhunt summary` | Last 24 hours, and what's waiting on you |
| `python -m jobhunt serve` | The dashboard |
| `python -m jobhunt claude-setup` | Print the MCP server settings for Claude Desktop / Claude Code (optional) |
| `python -m jobhunt eval [--model qwen2.5:7b]` | Check how well Ask Scout finds and sticks to the facts (see below) |
| `python -m jobhunt learn [--save]` | Learn a score from the jobs you saved, applied to and hid, and compare it with the fixed one (`--history`, `--rollback`) |
| `python -m jobhunt progress` | How Scout is learning from you, week by week |

## How scoring works

**Pass 1, every job, in seconds.** A score out of 100:

| Part | Weight | How |
| --- | --- | --- |
| Meaning match | 50% | How close your resume and the posting are overall. Uses local embeddings (Ollama `nomic-embed-text`) if installed, otherwise TF-IDF, which needs no setup. |
| Skills match | 35% | Share of the posting's skills your resume shows. Required skills count double; "Tableau or Power BI" is met by either. |
| Fit checks | 15% | Seniority from the title, years of experience asked, and location. |

**Learned score (optional).** Once you've saved or applied to at least 10
jobs and hidden at least 10, `python -m jobhunt learn` fits weights to your own
choices and shows whether they rank your jobs better than the fixed ones above.
`learn --save`, then `scoring: learned: true` in config.yaml, uses them for
pass 1. The fixed score stays in the job's details for comparison.

**Getting better as you use it (optional).** Turn on "Learn from my choices" in
Settings and Scout retrains after each search once 10 more jobs are marked. It
switches only when the new score ranks jobs it has never seen better than the
current one, keeps every version (`learn --rollback` goes back), and returns to
the fixed formula by itself if the learned one stops winning. Rate Ask Scout's
answers with **Good answer** or **Wrong**; `eval --mine` re-checks them after
every change. Everything stays on your computer. Details:
[eval/LEARNING.md](eval/LEARNING.md).

**Pass 2, the shortlist only.** A local model reads your resume and each of the
top 20 postings side by side and returns a score with strengths, gaps and what
to highlight. Run `jobhunt show <id>` to see it.

## Tailoring your resume

`python -m jobhunt tailor <id>` makes a folder with `resume.tex`, `resume.pdf`,
`changes.md` (every change, before and after) and the job posting.

- **Reorder, always:** the bullets that fit the job move up inside each role,
  the best-fitting projects go first, matching skills lead the skills list.
  Roles stay in date order.
- **Reword, with the local model:** the summary and bullets are rewritten in
  the posting's language. Each rewrite is checked: it can't name a skill your
  resume doesn't show, can't add a number, can't grow much longer. A rewrite
  that fails is dropped and listed under "blocked" in `changes.md`.
- **Gaps are listed, never added.**
- **One page:** if the tailored resume runs past one page, Scout leaves out the
  bullets that matter least for this job until it fits (it never drops a whole
  role, and drops the summary only as a last resort). What it left out is
  listed in `changes.md`; your original resume keeps everything. With Tectonic
  installed it counts the real PDF pages, otherwise it estimates. Change the
  limit with `tailor.max_pages` in `config.yaml` (0 means no limit).
- The first run turns your resume into `resume.json`. Open it once and fix
  anything the parser got wrong (a bullet in the wrong role, a missed heading).
- If your resume is a `.tex` file, your own template is kept and only the
  reworded bullet text is swapped in.
- PDFs are built with [Tectonic](https://tectonic-typesetting.github.io)
  (`brew install tectonic`); without it you get the `.tex` to compile anywhere.

## Optional: local AI (free)

Pass 1 works without it. For better meaning matches and the deep score:

1. Install [Ollama](https://ollama.com)
2. `ollama pull nomic-embed-text` (small, for embeddings)
3. `ollama pull qwen2.5:7b` (about 5 GB, needs ~8 GB RAM; on lighter laptops use `qwen2.5:3b` and set `deep.model` in config)

## MCP server (optional)

Scout ships an [MCP](https://modelcontextprotocol.io) server, so MCP clients such
as Claude Desktop and Claude Code can run all of Scout from a chat: find and
review jobs, tailor your resume, fill in and send applications, check what's
waiting, change settings and switch resumes. You never have to open the
dashboard. The client's model does the thinking; Scout does the work on your
computer. Scout never needs it: it's off unless you add it to a client.

- **Transport:** stdio. The client starts the server itself
  (`python -m jobhunt.mcp_server --config config.yaml`); there's nothing to host.
- **Server name:** `scout`. Works with the MCP Python SDK 1.x and 2.x.

**Setup**

1. Set `brain: claude` in `config.yaml` (or ask Claude to, once connected), so
   Scout leaves reviews and form answers to the MCP client instead of the local model.
2. In the Scout folder, run `.venv/bin/python -m jobhunt claude-setup`
   (Windows: `.venv\Scripts\python -m jobhunt claude-setup`). It prints the
   `mcpServers` entry for Claude Desktop (Settings > Developer > Edit Config) and
   the `claude mcp add` command for Claude Code, with your paths filled in.
3. Restart Claude Desktop. The `scout` server shows up with its tools.

**Tools**

| Tool | What it does |
| --- | --- |
| `search_jobs` / `get_job` | Your matches, and everything about one job |
| `get_profile` | Your resume (every bullet by id) and job preferences |
| `save_review` | Store the client's careful review, which then ranks your board |
| `tailor_resume` | Takes the client's rewrites by bullet id; Scout checks each one (no new skills, no new numbers), blocks anything invented, and builds the PDF |
| `start_application` | Opens the form in a browser window on your computer and fills what Scout knows; lists every field and which ones need you |
| `answer_fields` | Fills fields with your answers (passed on by the client) and remembers them for next time |
| `submit_application` | Presses Submit, only after you said yes for that job and every required field is answered |
| `close_application` | Closes the form without sending (or after you pressed Submit yourself) |
| `list_applications` / `daily_summary` | What's open, waiting on you, and sent |
| `list_approvals` / `answer_approval` | Forms filled in "Ask me first" mode; Apply (after your yes) or Skip |
| `application_log` | Everything sent, how, and the site's confirmation |
| `get_settings` / `update_settings` | Titles, locations, level, job sources, extra companies, Apply for me mode, cover letters, your applicant details |
| `list_resumes` / `use_resume` | Your resume versions; switching re-scores every job |
| `set_job_status` / `refresh_jobs` | Save, hide or mark applied; fetch new postings now |

**Safety rules the server enforces:** nothing is sent without your yes for that
specific job; a required field that's empty, or a guess you haven't OK'd, blocks
Submit; salary, visa, demographic and legal questions are always yours to
answer; a CAPTCHA means you solve it and submit in the window yourself. Keep
Scout running (`./start.sh`) so the job list stays fresh between conversations.

## Job sources

You don't have to list any companies. Out of the box Scout uses:

**The company directory** (free, no key): about 10,000 companies' Greenhouse,
Lever and Ashby boards from the
[LastRound AI ATS Company Directory](https://datahub.io/lastroundai-hiring-data/lastroundai-hiring-data)
(CC BY 4.0), downloaded once and refreshed monthly. Each run checks a batch of
boards (600 by default, 8 at a time): a board with jobs for you is checked again
in 6 hours, one with nothing for you in 3 days, and a board that's gone in 30
days. Greenhouse boards are read as a short list first, and full descriptions
are fetched only for jobs that fit your titles and places. The first pass
through all of them takes most of a day; after that it keeps up easily.

**Free job sites** (no key, on by default):

| Site | Covers | Notes |
| --- | --- | --- |
| [Himalayas](https://himalayas.app) | Remote jobs | Searched with your titles. |
| [The Muse](https://www.themuse.com) | All kinds of jobs, mostly US | Newest jobs for your places, filtered to your titles. |
| [Jobicy](https://jobicy.com) | Remote jobs | Read at most once an hour, as it asks. |

These sites ask for credit and a link back, so their jobs open on their own
pages and Scout never applies to them on its own.

**Extra companies** (optional): a company's board name, e.g.
`boards.greenhouse.io/stripe` -> `stripe`, to check it every run instead of in
the directory's rotation.

**Other career pages** (free, no key): paste any company's own jobs page in
Settings (or `sources.careers` in `config.yaml`). Pages are read with
[Scrapling](https://github.com/D4Vinci/Scrapling):

1. If the page links to a Greenhouse, Lever or Ashby board, Scout reads that board.
2. If the page has job data built in (schema.org `JobPosting`, which most large
   career sites include for Google), Scout reads it directly.
3. Otherwise add CSS selectors for the job list in `config.yaml`. Scrapling's
   adaptive mode remembers those elements and finds the jobs again when the
   site's layout changes.

Scout reads these pages politely: it follows robots.txt, uses no browser
disguises, and skips any page that blocks bots or shows a CAPTCHA rather than
working around it. Jobs from career pages are never auto-applied to.

**Job searches** (optional) search with your titles and places, so you also
find companies you didn't list:

| Source | Key | Notes |
| --- | --- | --- |
| [Adzuna](https://developer.adzuna.com) | free | Big job index. Only a snippet of each posting, so scores are rougher. |
| [USAJobs](https://developer.usajobs.gov/apirequest/) | free | US federal jobs. |
| [JobSpy](https://github.com/speedyapply/JobSpy) | none | Indeed, LinkedIn, Glassdoor, ZipRecruiter, Google Jobs. **Off by default**: it scrapes those sites, which is against their terms and can get blocked. `pip install python-jobspy`, then turn it on in Settings. Never auto-applied to. |

Put keys in Settings (or `config.yaml`, or the `ADZUNA_APP_ID`/`ADZUNA_APP_KEY`,
`USAJOBS_API_KEY`/`USAJOBS_EMAIL` environment variables).

The same job found on several sites is kept once, preferring the company's own
board (full text, real application form), with links to the other copies.

**Only recent jobs.** From every source, Scout keeps only jobs posted in the
last 90 days (Settings, "Only jobs posted in the last", or
`profile.max_posted_days` in `config.yaml`; 0 means no limit). Older jobs
already on your list are taken off it on the next fetch; jobs you saved,
tailored or applied to stay. A job with no posted date is kept until Scout has
known it for 90 days. Adzuna's own 7-day and JobSpy's 72-hour search windows
are tighter and still apply.

## Tests

```bash
python -m pytest -q
```

### Checking Ask Scout

`eval/` holds a made-up resume, 12 made-up postings and 45 questions with known
answers, including questions the data can't answer and a posting that tries to
trick the model. `python -m jobhunt eval` checks that the right passages are
found (no model needed). Add `--model qwen2.5:7b` to also grade the answers:
how many are right, how many state something the sources don't say, and how
often it refuses a question it could answer. Results land in `eval/report.md`.

More test data, all free:

- `python scripts/build_usajobs_eval.py --title "data analyst"` turns real
  USAJobs postings (public domain) into extra questions; pass them with
  `eval --jobs eval_data/usajobs_jobs.json --golden eval_data/usajobs_golden.jsonl`.
- `python scripts/get_eval_data.py` downloads two Hugging Face sets into
  `eval_data/` (not committed): about 8,000 resume and job pairs labelled good,
  potential or no fit (no licence stated, so keep it on your computer), for
  `python -m jobhunt learn --pairs eval_data/fit/train.csv`; and about 13,000
  resumes under the MIT licence.

Answers you rate in Ask Scout become your own test questions:
`python -m jobhunt eval --mine` (add `--model qwen2.5:7b` to re-ask them). With
config.yaml present, every `eval` run is saved and compared with the last one,
and anything that got worse is printed.

The full plan is in [eval/PLAN.md](eval/PLAN.md); the feedback loop is in
[eval/LEARNING.md](eval/LEARNING.md).

## License

Free for personal, noncommercial use under the [PolyForm Noncommercial License 1.0.0](LICENSE). Using Scout, its code or its design in a commercial product, service or business needs the author's permission first: open an issue to ask. Versions released before this change were under MIT. Archivo font: SIL Open Font License (`jobhunt/web/static/fonts/OFL.txt`).
