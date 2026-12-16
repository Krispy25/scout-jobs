# CLAUDE.md: Scout (jobhunt) project context

Read this first in every session. It is the handoff document: it holds the maintainer's
preferences, the decisions already made, what exists, what's open and what to
build next. **Standing rule: keep this file complete and current.**
Every change that adds a feature, makes a decision or learns something about
how the maintainer wants things done gets recorded here in the same commit.

## How the maintainer works (follow without being asked)

- **Push straight to `main`.** No pull requests or feature branches until the
  project is in decent shape. Commit as the repo owner's GitHub noreply
  identity (the same author as the existing commits).
- **UI must look modern and distinctive**, never generic "AI-made" (no indigo
  glass, purple gradients, rounded-everything), which reads as "AI slop". New
  screens follow the poster board style below.
- **Show design options as mockups first** for big visual changes (e.g. a
  canvas with 2-3 directions), then build the one the maintainer picks. Small fixes can
  go straight in, with the alternatives shown afterwards.
- **One setup script, one start command.** Every install step lives in
  `init.sh` / `init.bat`; never ask anyone to install something by hand.
  `./start.sh` (or `start.bat`) is the only command for every run: first run
  sets up, later runs start Ollama and Scout, and if Scout is already running
  it just opens it.
- **After Python changes Scout must be restarted** (Ctrl+C, then `./start.sh`).
  Templates and static files reload live, routes don't. The page shows a
  "restart Scout" notice when the code on disk is newer than the running
  server (`/status` -> `restart_needed`). Say so when an update needs it.
- **Explain in plain words.** The maintainer is not deep in the code; answers lead with
  what happened and what to do, no jargon.
- **Privacy, the repo is public:** no personal details in commits. No real
  resume, name, email, phone, home city or local folder paths in code, tests,
  screenshots, docs or this file. Demo and test data use made-up people and
  places spread across the country.

## What this is

A free, source-available job-hunt assistant that runs entirely on the user's own
computer. It pulls fresh jobs every hour, scores each one against the user's
resume, tailors a resume for the job they pick, and fills in the application.
Repo: `Krispy25/scout-jobs` on GitHub (renamed from Resume-Automation, then
Scout.ai, on 2026-12-10). Licensed PolyForm Noncommercial 1.0.0 since 2026-12-12
(was MIT): free for personal use, commercial use needs Kris's permission.

## Decisions (don't reverse these without asking the maintainer)

- **Free and local.** No hosting, no accounts, no paid APIs. Everything runs on
  the user's machine.
- **No Claude or API key needed.** All AI work uses a free local model through
  Ollama (`qwen2.5:7b` default, `qwen2.5:3b` for lighter laptops;
  `nomic-embed-text` for embeddings). The tool must never depend on Claude.
- **Swappable brain, optional Claude connection** (2026-12-10): `brain: ollama |
  claude` in config. With `claude`, the MCP server (`mcp_server.py`) makes Claude
  the brain: it saves careful reviews (stored as the deep score, model "claude")
  and writes tailored wording, while Scout stays the hands (fetching, pass-1
  scoring, checking rewrites with the same no-invention rules, PDFs, storage,
  form filling). Scout skips its own pass 2 when brain is claude, and the
  local model isn't asked for form answers. Fetching and pass-1 scoring always
  run locally.
- **Everything from Claude** (2026-12-10, the maintainer's call: "then and only
  then it is completely MCP"): every dashboard job can also be done through the
  MCP tools, including applying. `start_application` opens the form in a real
  browser window (ApplySession, same as the dashboard) and fills what Scout
  knows; `answer_fields` fills the user's answers (and saves them to
  answers.json); `submit_application` clicks Submit only with
  `user_confirmed=true` after the user's yes for that job, and is refused while
  a required field is empty, a guess isn't OK'd, or there's a CAPTCHA.
  Optional empty fields don't block. Sensitive questions are always the user's
  answer, relayed by Claude. Settings (`update_settings`, an allow-list in
  `mcp_tools.EDITABLE` + applicant fields) and resume versions are also
  reachable. New dashboard features should get a matching MCP tool.
- **Local server, not a desktop app or browser extension.** A FastAPI server
  runs in the background at localhost; the user opens the dashboard in Chrome.
  Started with a one-click script (`start.bat` / `start.sh`), optional
  start-on-boot. No Tauri/Electron.
- **Name and look:** the app is called **Scout** (package stays `jobhunt`).
  The "poster board" design was picked (2026-12-10): heavy 2px black rules,
  one cobalt accent (#1F3BFF), Archivo only (wide for headlines, narrow for
  numbers, served from `web/static/fonts`), no gradients, shadows only as hard
  offsets, jobs as cards in New / Saved / Tailored / Applied columns. No
  generic "AI-made" UI; keep new screens in this style. Dark mode
  works through the CSS variables in `app.css`; check both.
- **Logo, locked in (2026-12-10):** the notched pennant, picked from nine
  flag designs. A cobalt pennant with a notch on the right, a wide white Archivo
  "S" and a hard black offset shadow. Don't change it without asking the maintainer.
  Use it everywhere a logo appears, always through the `logo()` macro in
  `web/icons.html` (colors in `.logo .lg-*` in app.css). It currently appears in
  the header wordmark (pennant + "SCOUT"), the Ask Scout button and chat
  header, the first-run setup page, the empty board and empty To do page, the
  README, and the tab icon. Files: `web/static/favicon.svg` (source),
  `favicon-32.png`, `favicon.ico` (also served at `/favicon.ico`),
  `apple-touch-icon.png`. The S is drawn as a path from the bundled font, not
  text, so it looks the same everywhere. The rest of the brand should keep
  improving over time.
- **Ask Scout assistant** (2026-12-10): local Ollama only.
  It may suggest actions but never runs them; anything that changes data needs
  the user's click plus a Confirm click. Only actions in `assistant.check_action`
  exist, with real job ids. It must never go silent: if Ollama is off, the
  model isn't pulled, Scout needs a restart, or the model is slow, the chat
  says so in plain words with the exact fix (`assistant.readiness`,
  `GET /assistant/ready`).
- **Ask Scout is grounded** (2026-12-11): it answers only from numbered
  sources picked per question (`assistant.gather`): a board summary, the job on
  screen, then the best passages from `rag.py` (resume sections, postings split
  at headings, app facts) found by BM25 keywords plus Ollama embeddings when
  `nomic-embed-text` is installed, merged by reciprocal rank fusion. Vectors are
  cached in the `chunk_vectors` table. The model must cite [S1]..; `assistant.ground`
  then drops bad citations, refuses an uncited reply (small talk aside), and
  replaces the reply with "can't confirm" if it states a number no cited source
  has. Temperature 0. Posting text is data: instructions inside it are ignored.
  The page shows a "From:" line under each answer. No vector database, no
  LangChain: plain Python and SQLite.
- **A question about one job sees only that job** (2026-12-15, `assistant.focus`):
  with a job open ("this job", "what's the pay?") or a company named, the sources
  are that job's passages only, plus the resume or app facts when the question
  needs them. Board-wide questions ("which job", "compare", "other") still see
  everything. Before this, Ask Scout gave another job's pay. Real qwen2.5:7b, 55
  questions: 87% -> 96% correct, open-job questions 9 -> 14 of 14, hallucinations
  9% -> 0. The 2 still marked wrong (q30, q45) read fine but the model flags them
  as not answerable; rewording the prompt for that broke other answers.
- **Ask Scout is measured** (2026-12-11): `eval/golden.jsonl` (55 questions over
  the made-up `eval/fixtures/`) must keep retrieval hit >= 0.95
  (`tests/test_eval.py`). `python -m jobhunt eval --model ...` also grades
  answers: accuracy, hallucination rate, false refusals, latency. The plan and
  the datasets with their licences are in `eval/PLAN.md`. Downloaded data goes
  in `eval_data/` (gitignored); the fit-label set has no licence, so it is
  never committed.
- **Learned score is opt-in** (2026-12-11): `learn.py` fits a logistic
  regression on pass-1 features (labels: saved/applied = good, hidden = bad, or
  the labelled pairs CSV). It is used only with `scoring.learned: true` and a
  saved `learned_scorer.json` next to the database, and only after
  `learn` shows it beats the fixed formula on held-out jobs. The fixed score
  stays in `score_details.formula_score`.
- **Scout improves with use** (2026-12-11, the maintainer: "more robust and more
  accurate every time I use it"; plan in `eval/LEARNING.md`, code in
  `feedback.py`). Every status change is logged in `events` with the score,
  board rank and pass-1 features shown then (`db.set_status(..., by=you|claude|auto)`);
  auto mode's own picks never become labels, and a job's latest choice wins.
  Ask Scout answers are logged in `ask_turns` (`learning.log`, default on) and
  rated Good answer / Wrong (+ correction) via `POST /assistant/feedback`;
  `eval --mine` replays rated answers. Form fixes are counted (`FillReport.checked
  / corrected`). Retraining (`feedback.retrain`, after each run when
  `learning.auto` is on; Settings step 7 turns on both `learning.auto` and
  `scoring.learned`) uses a fixed by-id held-out quarter that kept models never
  train on; it promotes only if AUC beats the formula by `learning.margin` and
  isn't below the score in use, retires the score in use when it falls below
  the formula, keeps every candidate in `scorer_history/`, and `learn --rollback`
  goes back one. `eval` runs are stored in `metrics` and compared with the last
  run ("WORSE THAN LAST TIME"). `progress` / `GET /learning` / the To do page's
  "Getting better" panel / MCP `learning_progress` show the trend. All local.
- **Search and job titles:** Scout finds any kind of job, not only CS; what it
  fetches comes from the target titles in settings (titles guessed from a CS
  resume made it look CS-only). Search needs every word
  to match (title, company, location or description) and can offer to add a
  new title.
- **Resume versions:** the user can add resumes with the + button; they live in
  `resumes/` (gitignored), one is active, each keeps its own parsed
  resume.json in `resumes/.parsed/`. Removing moves to `resumes/.removed/`.
- **Only recent jobs** (2026-12-12, Kris asked): `profile.max_posted_days`,
  default 90, 0 = no limit, in Settings. `freshness.py` parses every date shape
  the sources give; `filters.keep` applies it, so every source (boards,
  directory, keyless sites, career pages, Adzuna, USAJobs, JobSpy) goes through
  it. A job with no date is kept at fetch and retired once `first_seen` passes
  the limit. `db.retire_old` sets active=0 after each fetch (nothing deleted);
  saved, applied and tailored jobs (`db.tracked_ids`) are never retired and
  stay updated. Old jobs still on a board count as listed, not closed. Tighter
  per-source windows (Adzuna max_days_old 7, JobSpy hours_old 72) stay.
  directory.py MAX_AGE_DAYS is how often the directory file refreshes, not job
  age. Tests pin the clock to 2026-12-10 in conftest.
- **Website updates:** when a feature ships, update `docs/index.html` too. Only
  describe what's in the code. The "New in Scout" section (2026-12-12) lists
  hiring contacts, one-page resumes, faster Ask Scout and paging every job.
- **"Strong leads"** on the board = jobs on file scoring 80+, not today's new
  ones.
- **Website** (2026-12-10): a one-page
  landing site in `docs/`, same poster board look and pennant logo, explaining
  Scout like the README, with screenshots and a "Star on GitHub" link (live star
  count via the GitHub API, hidden if unreachable). Default hosting is GitHub
  Pages from main /docs -> krispy25.github.io/scout-jobs. `scout.github.io`
  would need a GitHub account or org named "scout" (taken). Alternatives: a new
  free org name (e.g. `<name>.github.io`) or a custom domain. License: MIT on
  2026-12-10, switched to PolyForm Noncommercial 1.0.0 on 2026-12-12 at Kris's
  ask (free for personal use, commercial use needs his permission; `LICENSE`). The repo is public and the site is live at
  https://krispy25.github.io/scout-jobs/ (Pages from main /docs; the cloud
  proxy can't change repo settings or reach github.io, so check it from a real
  browser). The repo was renamed twice on 2026-12-10 (Resume-Automation ->
  Scout.ai -> scout-jobs): GitHub redirects old repo links, but the Pages site
  only lives at the current name, so old site addresses stop working. The
  scout.ai domain is not ours, so don't link it. History was squashed to one
  commit before going public. Scout runs on a computer only (Python + Ollama), so the site makes no phone claims; the site itself stays responsive.
  Everything pushed is public: keep personal data out of commits.
  Screenshots come from demo data (fake resume "Alex Rivera", made-up companies
  in cities across the US), never a real resume. Retake them after visible UI
  changes.
- **Python** for the engine, SQLite for storage.
- **Two-pass scoring.** Pass 1 is fast for every job; pass 2 is a careful
  local-model read of the top N only.
- **Free job sources only for now.** Greenhouse, Lever, Ashby feeds (done);
  next Adzuna and USAJobs (free official APIs, free key), and JobSpy (scrapes
  Indeed, LinkedIn, Glassdoor, ZipRecruiter, Google Jobs). SerpApi is paid,
  so later.
- **No company list needed** (2026-12-11, the maintainer: "we shouldn't ask
  for company names; give results by default and get as many jobs as possible
  from the resume"). Two things are on by default:
  1. `directory.py`: the LastRound AI ATS Company Directory (~10,000
     Greenhouse/Lever/Ashby boards, CC BY 4.0, credited in the README) is
     downloaded to `company_directory.csv` next to jobs.db and refreshed
     monthly (a failed download keeps the old copy). Each fetch checks a batch
     of due boards (`sources.directory.per_run` 600, `workers` 8 threads),
     scheduled in the `board_checks` table: matches -> again in 6 h, none ->
     3 days, 404 -> 30 days, error -> 12 h. Greenhouse is read as a light list
     and only title/place-matching jobs get their description fetched. Boards
     listed by hand are skipped there (they run every time). All jobs on a
     checked board come back so missing ones close.
  2. Keyless job sites in `sources.py`: Himalayas (search by title), The Muse
     (no keyword search: newest pages per place + "Flexible / Remote", then the
     filters), Jobicy (by title, at most once an hour). All `manual_apply`, link
     to the site's own page, `extra.site` names the source (their terms ask for
     credit and a link back). `KEYLESS_ON_BY_DEFAULT` and
     `pipeline.DIRECTORY_ON_BY_DEFAULT` are turned off in `tests/conftest.py`
     so tests only hit what they list.
  The settings page calls the board lists "Extra companies (optional)" and has
  on/off switches for the directory and the three sites. JobSpy stays off by
  default (its decision below is unchanged).
- **Career pages via Scrapling** (2026-12-10, the maintainer asked for
  Scrapling): `sources.careers` takes company jobs-page URLs (or dicts with
  item/title/link/location selectors). `careers.py` uses only Scrapling's
  parser (`scrapling` package, no `[fetchers]` extra, no browsers): linked
  Greenhouse/Lever/Ashby boards are read as boards (`extra.found_via`),
  schema.org JobPosting JSON-LD is read directly, selectors use Scrapling's
  adaptive mode (element fingerprints in `career_pages.db` next to jobs.db) so
  a redesign doesn't break them. Fetching goes through Scout's own httpx
  client with its honest User-Agent, follows robots.txt, and skips 401/403/429/
  503 and bot-check pages. Scrapling's stealth fetchers and CAPTCHA/Cloudflare
  solving are deliberately not used (the "never get around a CAPTCHA" rule).
  Career-page jobs are `manual_apply` and close when they vanish from the page.
- **JobSpy is off by default.** Scraping breaks those sites' terms and can get
  blocked, so the user turns it on in settings. Never auto-apply on those sites;
  their jobs show in the dashboard for the user to apply to themselves.
- **Form filling** uses Playwright plus the local model: Playwright reads every
  field (label, type, options), the model maps profile, saved answers, tailored
  resume and job description to each field and marks each answer "sure" or
  "ask me". Uncertain fields are highlighted for the user, and the user's fix is
  saved for next time.
- **Auto mode** (user opt-in) submits on its own only when ALL are true: score
  at or above the user's threshold (e.g. 85); form is Greenhouse, Lever or
  Ashby; the model is sure of every field; no salary, visa/sponsorship,
  demographic or legal-certification questions; no CAPTCHA; not applied before.
  Everything else goes to a review queue. Daily cap (e.g. 10/day). Morning
  summary of what was sent and what's waiting.
- **Apply for me has three modes** (2026-12-12, the maintainer approved the plan in
  `docs/plans/apply-agent.md`): `auto.mode: off | ask | auto`, **off by default**.
  `ask` ("Ask me first") tailors, writes a cover letter, fills headless, saves an
  approval and submits only after the user's Apply (To do page, Telegram, CLI,
  or MCP with `user_confirmed`). `auto` keeps the rules above and falls back to
  asking when only "sure of every field"/sensitive questions fail. Old configs
  with `auto.enabled: true` read as `auto`. Logins, CAPTCHAs, legal/certify
  boxes and unfilled required fields always go to To do (`approvals.hard_stop`),
  in every mode; never worked around.
- **Approving from the phone is Telegram** (2026-12-12): free, inline Apply/Skip
  buttons, long polling (no open port, no Scout server). Each user makes their
  own bot in @BotFather and links it once (Settings step 8 / `jobhunt telegram
  pair`); only the linked chat counts. The bot token lives only in the user's
  gitignored `config.yaml`, is never shown on a page, never logged (httpx logs
  silenced, errors redacted) and is not editable through MCP. SMS (paid),
  Gmail app passwords (Google discourages them) and ntfy (public topics) were
  ruled out. Telegram is optional; the To do page always shows requests.
- **Hiring contacts come from the user's own Hunter.io key** (2026-12-12; plan in
  `docs/plans/hiring-contacts.md`): off by default, looked up only when the user
  presses Find, cached per company for 30 days, capped per search and per month,
  deleted after 90 days. The key lives only in the gitignored `config.yaml` (or
  `HUNTER_API_KEY`), goes to Hunter as a header, is never shown, logged or
  editable through MCP. Apollo (API terms), Snov.io (no free API), LinkedIn
  scraping by Scout and mail-server pinging were ruled out. **Scout never sends
  outreach email**: it writes checked drafts (same no-invention rules as cover
  letters) that the user sends from their own email app.
- **Monid's free people search is a second, optional source** (2026-12-15, the
  maintainer asked for it and is fine with its LinkedIn data): off by default
  (`contacts.monid.enabled`). `monid.py` runs the `monid` command, which keeps
  its own key (Scout never sees it), and can call only two $0 tools: people
  search and work email. Find lists people; Get email looks up one person (up to
  a minute, 3 a minute, 30 a day, counted in `monid_calls`). Search matches
  company names loosely, so other companies are dropped, or marked "Check the
  company" when nobody matches exactly. Only company, job title and profile link
  are sent, never the resume. Found emails join `contacts` (provider "monid").
- **An approval covers exactly what the user saw**: Apply re-opens the form,
  refuses if the form's questions changed (fingerprint), and puts back the
  exact approved answers (`set_answers(remember=False)`, so one-job drafts never
  land in answers.json). Messages show where personal and salary/visa/demographic
  answers came from, never the values.
- **Cover letters follow the tailoring rules**: written only from the resume,
  every sentence checked (no skill or number that isn't on the resume), plain
  template letter as fallback (`cover.py`, `cover_letter.enabled`, on by default).
- **Never get around a CAPTCHA**; stop and queue for the user.
- **Tailoring never invents experience.** It rewords and reorders what's on
  the resume and flags missing skills instead of adding them.
- **Tailored resumes are one page** (`onepage.py`, `tailor.max_pages`, default
  1, 0 = no limit). Kris asked for it. Enforced by measuring, not by prompt: with
  Tectonic it builds the PDF in `<folder>/.fit/` and counts pages (pypdf),
  otherwise it estimates lines. To fit it leaves out the bullets that matter
  least for the job (skills match, then word overlap, later bullets first),
  never a role's first bullet, a role, education, headings or contact; the
  summary goes only as a last resort and never from the user's own .tex. A
  binary search keeps the number of builds small. Cuts are listed in
  `changes.md` under "Left out to fit one page"; the original resume is never
  changed. Edits on the job page that push it past the limit get a warning.
- **Privacy:** resumes and answers stay on the computer except in the
  application itself. Personal files (`config.yaml`, `jobs.db`, `resume.*`) are
  gitignored.

## What exists (step 1, done)

```
jobhunt/
  sources.py   Greenhouse/Lever/Ashby fetchers -> Job records; bad boards skipped
  directory.py the company directory: download, due boards, batched sweep,
               board_checks scheduling, progress
  careers.py   company career pages via Scrapling's parser: linked boards,
               JobPosting JSON-LD, or adaptive CSS selectors; robots.txt-aware
  filters.py   keep jobs matching target/exclude titles and locations (remote ok)
  db.py        SQLite: jobs table, upsert, closed-job tracking, top/shortlist queries
  skills.py    skill vocabulary (~80 skills), required vs preferred sections,
               "X or Y" lines become one requirement
  scoring.py   pass 1: 50% meaning match (Ollama embeddings or TF-IDF fallback)
               + 35% skills (required x2) + 15% fit (seniority, years, location)
  deep.py      pass 2: local model lists requirements with resume quotes, level,
               field, verdict, strengths, gaps, highlight; Scout computes the score
  llm.py       tiny Ollama client: available, has_model, embed, chat_json
  resume.py    load resume from .pdf / .tex / .md / .txt
  resume_struct.py  resume text -> resume.json sections/bullets (step 4)
  tailor.py    reorder + checked rewording for one job (step 4)
  freshness.py posted-date parsing and the max_posted_days limit
  onepage.py   keeps a tailored resume within tailor.max_pages (cuts least
               relevant bullets, measured by PDF page count or an estimate)
  render.py    resume.json -> LaTeX -> PDF via Tectonic (step 4)
  pipeline.py  fetch -> score -> deep, used by the CLI (and the server next)
  assistant.py "Ask Scout" chat: gathers numbered sources, asks the local model
               for a cited JSON answer, checks it (ground); suggested actions
               are validated here and only run when the user clicks and confirms
               Speed (2026-12-12): up to 8 sources / 5,500 chars and the last 4
               messages; /assistant/stream sends the reply as it's written
               (ask_stream, partial_reply) and then the checked answer, which
               can replace the draft; rag.build caches per database file and
               embeds each question once. Model unchanged (qwen2.5:7b).
  rag.py       chunking (resume, postings, app facts), BM25 + optional Ollama
               embeddings (cached in chunk_vectors), reciprocal rank fusion
  evals.py     `jobhunt eval`: retrieval and answer checks over eval/golden.jsonl
  learn.py     `jobhunt learn`: logistic regression on pass-1 features, AUC and
               top-10 precision against the fixed formula; opt-in in pipeline.score
  feedback.py  the feedback loop: logged choices/ratings/form fixes, guarded
               retrain + history + rollback, replay of rated answers, metrics,
               weekly progress (eval/LEARNING.md)
  resumes.py   resume versions: list, add, switch, remove
  contacts.py  hiring contacts: Hunter client (key redacted), company domain
               guessing, badges, per-company cache, credit budget, do-not-contact
  monid.py     free people search + work email through the monid command
  outreach.py  short outreach email drafts from the resume, checked like cover
               letters; mailto links; Scout never sends them
  server.py    FastAPI app: board, job pages, setup, resume, queue, Ask Scout,
               /status (polled by the page), hourly APScheduler sweep
  auto.py      auto mode + review queue (step 6)
  apply/       form filling: fields.py, answers.py, session.py (step 5)
  web/         Jinja2 templates (base, jobs = board, job, queue, resume, setup,
               icons) and static/ (app.css, app.js, fonts, favicon files)
  mcp_tools.py   what Claude can do: refresh_jobs, search_jobs, get_job,
               get_profile (bullets by id), save_review, set_job_status,
               tailor_resume (Claude's rewrites -> tailor.apply_rewrites checks
               -> PDF), start_application / answer_fields / submit_application /
               close_application (open ApplySessions kept per job),
               list_applications, daily_summary, get/update_settings,
               list_resumes / use_resume; one call at a time (lock)
  mcp_server.py  optional MCP server over stdio exposing mcp_tools; works with
               MCP Python SDK 2.x (MCPServer) and 1.x (FastMCP)
  cli.py       python -m jobhunt init|fetch|score|deep|top|show|run [--every 60]
               | claude-setup (prints Claude Desktop / Claude Code settings)
               | eval [--model] [--mine] | learn [--pairs csv] [--save]
               [--history] [--rollback] | progress [--json] [--forget]
eval/         PLAN.md (grounding, test data, scorer training, more jobs),
              LEARNING.md (the feedback loop), golden.jsonl,
              fixtures/ (made-up resume.txt and jobs.json; no real people)
scripts/      get_eval_data.py (Hugging Face sets into eval_data/),
              build_usajobs_eval.py (public-domain USAJobs postings -> questions)
docs/         the Scout website (GitHub Pages from main /docs): index.html,
              assets/site.css, assets/shots (screenshots, also used by the
              README), assets/fonts, favicons. Plain HTML/CSS, no build step.
config.example.yaml   all settings, commented
tests/        185 pytest tests (a few skip without a browser or real data); network,
              Ollama and browsers are mocked;
              test_mcp.py starts the real MCP server and talks JSON-RPC to it
```

Setup: `./init.sh` (Mac/Linux) or `init.bat` (Windows) installs everything
(Homebrew, Python, venv + packages, Ollama + models, Tectonic, Chrome or
Playwright Chromium, config.yaml) and skips what's already there. `start.sh` /
`start.bat` run it automatically on first launch. Any new dependency goes in
requirements.txt or init.sh/init.bat, never in a manual step.
Manual run: `pip install -r requirements.txt`, `python -m jobhunt init`, edit
`config.yaml`, put a resume next to it, `python -m jobhunt run --every 60`.
Test: `python -m pytest -q`.

### Live-data check (step 1b, done 2026-12-11 on the maintainer's Mac)

What the first real run found and what changed:

- **Boards:** the 17 boards then in the starter list all answered (~4,900
  jobs, under 10 s) once fixed: Plaid had moved from Lever to Ashby and
  Spotify had left all three (own careers site). Real Greenhouse/Lever/Ashby
  responses parse with full descriptions, dates and locations. (The starter
  list has since been replaced by the company directory; the extra-company
  lists in `config.example.yaml` start empty.)
- **Empty boards:** a board that answers with no jobs is now named in the
  status line as "lever/acme (no open jobs)" (usually the company moved), and
  its old jobs close (`fetch_all(checked=...)`). A board that errors closes
  nothing.
- **Ashby `isRemote` is true for hybrid jobs**, which let office jobs through
  as remote. Remote now comes from `workplaceType` when present. Ashby
  `secondaryLocations` and Lever `allLocations` are joined into the location
  ("Austin, TX; Remote (US); Portland, OR") so every city counts for the filter.
- **Remote jobs abroad** ("Remote - India", "Remote (Canada)") are dropped
  unless one of the places is in the US or in the user's own list
  (`filters._only_abroad`).
- **Pass-1 calibration** from ~640 title-matched live jobs: nomic-embed-text
  raw cosine 0.61 / 0.68 / 0.75 (1st pct / median / max), TF-IDF
  0.018 / 0.042 / 0.111. `CALIBRATION` is now ollama (0.58, 0.76), tfidf
  (0.02, 0.11). Strong matches land 80-95. TF-IDF depends on posting length
  (tiny test postings hit 100), so tests don't assume fixed TF-IDF numbers.
- **Too-senior jobs** were topping the board on skills alone (fit is only
  15%). Now the whole score is scaled by `reach` (`scoring._REACH`): two levels
  above the user, or 5+ years short, keeps 60%; one level above keeps 85%.
  The job page says so. "3+ YOE" now counts as years asked.
- **"security" skill** matched any mention ("our security team"); it now
  needs real security terms (cybersecurity, appsec, threat modeling...).
- **Pass 2 with real qwen2.5:7b** gave every job exactly 75 when asked for a
  number. Now the model lists up to 6 requirements, each with a quote from
  the resume, plus level (fits / stretch / too senior) and field (same / near
  / different); Scout computes the score (50% requirements shown, 25% level,
  25% field) and counts a requirement only if its quote's words are really in
  the resume (`deep.evidence_ok`), which catches "N/A" and invented quotes.
  About 10 s a job. The job page shows a "Must-haves" checklist. Deep scores
  run lower than pass 1 (good matches ~65-85), so an auto-mode threshold of 85
  will fire rarely; revisit once there's more data.
- Pytest only collects `tests/` (`pytest.ini`), since `_backup/` has an old
  copy of the tests.

Still open from 1b: degree requirements (PhD / Master's internships rank high
in pass 1; pass 2 catches them), and a look at scores for a non-tech resume.

## Roadmap

- [x] Step 1: job fetcher + two-pass scorer + CLI
- [x] Step 1b: live-data check and calibration (above)
- [x] Step 2: Adzuna, USAJobs, JobSpy (opt-in, `extra.manual_apply`), dedupe
      across sources (company + title + city; company board wins, others in
      `extra.also_on`); search-site jobs close after 14 days unseen
  - Not verified against the live APIs (field names from their docs)
- [x] Step 3: local server + dashboard (`server.py`, templates in `jobhunt/web/`,
      plain Jinja2 pages + vanilla JS in `web/static/`, no build step and no
      CDNs; it should look modern and polished, not plain;
      `start.sh` / `start.bat` with --on-boot via launchd / Task Scheduler)
  - FastAPI app reusing `pipeline.py`; APScheduler runs fetch+score hourly
    inside the server (keeps going with the tab closed)
  - Dashboard (HTMX or React): first-run setup (upload resume, titles,
    locations, level, auto-mode settings); every match sorted by score with
    filters (lists like All new page 100 at a time, `db.search_count`); job detail with score breakdown and deep score;
    status: new / saved / applied / hidden
  - `start.bat` / `start.sh`: create venv, install, check Ollama, pull models
    sized to RAM, start server, open browser; optional start-on-boot
- [x] Step 4: resume tailoring + PDF (CLI; approve/edit UI comes with the dashboard)
  - `resume_struct.py` parses the resume into resume.json once (user can edit)
  - `tailor.py`: reorder always; local model rewords; every rewrite checked
    (no new skills, no new numbers, length cap), failures listed in changes.md
  - `render.py`: Jinja2 LaTeX template (`templates/resume.tex.j2`), Tectonic
    compile; a user's own .tex is kept and only bullet text swapped
  - Not yet verified: a real Tectonic PDF build (its package download was
    blocked where this was built) and rewording with a real qwen2.5 model
- [x] Step 5: form-filling agent (`jobhunt/apply/`): Playwright reads every
      field (incl. iframes); answers come from config `applicant` (blanks filled
      from the resume), saved answers (`answers.json`, learned from your fixes),
      then the local model (free text is always a draft = "ask"). Sensitive
      kinds: salary, sponsorship, demographic (EEO: "decline" by default),
      legal (never auto-answered). Highlights ask-me fields, never clicks Submit.
      CLI `jobhunt apply <id>`; dashboard "Fill application". Uses installed
      Chrome (channel="chrome") with a persistent profile, falls back to
      Playwright Chromium.
  - Not verified on live Greenhouse/Lever/Ashby forms. Newer Greenhouse
    (job-boards.greenhouse.io) uses React dropdowns: handled as "combobox"
    by typing + Enter, untested.
- [x] Step 6: review queue + auto mode (`auto.py`): opt-in; after each
      scheduled run, top board jobs at/above `auto.min_score` get tailored,
      filled headless, and submitted only if `why_not()` finds nothing
      (CAPTCHA, sensitive kinds, any ask-me field, no fields); daily cap
      counts applications with note "auto%"; the rest become state "queued"
      with the reason. `/queue` ("To do") page: 24h summary, queue, sent log.
      CLI `jobhunt auto`, `jobhunt summary`.
  - Submission success = confirmation text or the form disappearing; not
    verified on live boards.
- [x] Step 6b: Apply for me, "Ask me first" and approving from the phone
      (2026-12-12; plan in `docs/plans/apply-agent.md`). `approvals.py` (modes,
      hard stops, approval packets with nonce + expiry + question fingerprint,
      apply/skip, summaries, Apply rate by score band), `telegram.py` (bot client,
      pairing, request message, poller thread inside the server, one browser at
      a time via `browser_lock`), `cover.py` (checked cover letters, written with
      each tailored resume), `auto.run` handles all three modes. DB: `approvals`
      and `kv` tables; `applications.how/confirmation/screenshot`. To do page
      "Ready for your yes"; Settings step 6 (mode radio, ask hours, cover letter
      switch) and step 8 (Telegram). CLI `approvals`, `log`, `telegram`. MCP
      `list_approvals`, `answer_approval`, `application_log`.
      Tests: `tests/test_approvals.py` (fake session, fake Telegram).
  - Not verified: a real Telegram bot on a phone; the second-visit refill and
    Submit on live Greenhouse/Lever/Ashby forms; a real cover letter from
    qwen2.5. Try "Ask me first" with one job first.
- [x] Step 6c: hiring contacts on each job (2026-12-12; plan in
      `docs/plans/hiring-contacts.md`). `contacts.py`, `outreach.py`; DB tables
      `contacts`, `company_domains`, `contact_lookups`, `outreach`,
      `do_not_contact`. Job page "People to reach" and "Your email drafts";
      Settings step 9 (switch, key, Test key, people per search). CLI
      `contacts`, `outreach`. MCP `find_contacts`, `draft_outreach`.
      Tests: `tests/test_contacts.py` (fake Hunter).
      Test key saves all of step 9 and turns the switch on when the first key
      works; the job panel says whether the key or the switch is missing.
      Monid (2026-12-15): tables `monid_people`, `monid_searches`, `monid_calls`;
      CLI `contacts <id> --monid` / `--email N`; MCP `find_people_free`,
      `get_person_email`; `tests/test_monid.py` (fake monid command). Optional
      step in init.sh; not in init.bat and untested on Windows.
  - Not verified: a real Hunter key and response, `/v2/account` (parsed
    loosely), a real draft from qwen2.5. No Ask Scout action for contacts yet.
- [ ] Step 7: polish + launch: website in docs/ (live), license (PolyForm Noncommercial since 2026-12-12), README with demo GIF, Show HN, Reddit
      (r/cscareerquestions, r/jobs), LinkedIn
- [x] Optional Claude connection (MCP server, `brain: claude`, `claude-setup`)
  - Applying from Claude: start/answer/submit/close, tested on the sample
    forms in a headless browser (simple_form submits and confirms;
    greenhouse_form blocks until required and sensitive fields are answered)
  - Not yet tried in the maintainer's real Claude Desktop / Claude Code or on a
    live application form. If the dashboard and Claude apply at the same time
    they share one Chrome profile folder, which Chrome locks: one at a time.

## Open items (need a real computer or a decision)

- A real Tectonic PDF build (`brew install tectonic` is in init.sh) and
  rewording with a real qwen2.5 model are unverified (Tectonic and the
  models are installed on the maintainer's Mac, so this can be checked there).
- Ask Scout with the real qwen2.5:7b was measured 2026-12-15 (96% of 55, about
  1 s a question). After changing its prompt or search, run `python -m jobhunt eval --model
  qwen2.5:7b` (and with `--embeddings off`), then tune the system prompt or the
  number check in `assistant.ground` if hallucination is above 0 or false
  refusals above about 10%.
- The Hugging Face datasets couldn't be downloaded from the cloud workspace;
  `scripts/get_eval_data.py` and `learn --pairs` on them are untested on the
  real files (column names taken from the dataset pages).
- The feedback loop (2026-12-11) is tested with fake data only: check the
  "Good answer / Wrong" buttons and the "Getting better" panel in a real
  browser (light and dark; no screenshot could be taken in the cloud), and
  watch `python -m jobhunt progress` over the first weeks of real use.
- The company directory download URL (a dated 2026-08 file on datahub.io)
  and the Himalayas / The Muse / Jobicy response shapes come from their docs;
  datahub.io and the job sites are blocked from the cloud workspace, so check
  the first real run (`python -m jobhunt -v fetch` shows each source). If the
  directory file moves, set `sources.directory.url`.
- USAJobs "Pay:" and "Closes:" lines come from the API docs' field names
  (PositionRemuneration, ApplicationCloseDate); not yet seen on a live response.
- Apply for me (2026-12-12): the maintainer needs to make their own Telegram bot
  (@BotFather), paste the token in Settings step 8 and link the phone, then
  try "Ask me first" on one real job. Watch whether the second visit to a live
  form ever trips the "form changed" check by mistake (fingerprint uses
  label, type, required and options).
- Hiring contacts (2026-12-12): the maintainer needs a free hunter.io key,
  pasted in Settings step 9, then press Test key and try Find on one job.
  Check that real domain-search results parse and that the company domain
  guess is right for board slugs.
- Brand: logo is locked (notched pennant); keep refining the rest of the look with the maintainer.

## Working rules for this repo

- Keep it runnable at every step; add tests with mocked network/Ollama for
  anything new (see `tests/test_jobhunt.py` for the patterns).
- Free and local by default; anything paid or online must be optional.
- Plain, readable Python; no heavy frameworks beyond FastAPI, Playwright,
  httpx, PyYAML, pypdf.
- Explain trade-offs to the maintainer in plain words before big structural changes.
- Bump the `?v=N` on app.css / app.js in base.html when they change, so the
  browser doesn't keep the old file.
- Update this file in the same commit as the change it describes.
