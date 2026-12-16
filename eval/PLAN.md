# Ask Scout: grounded answers, test data and a learned score

Plan written 2026-12-11. Parts 1 to 4 are built and tested in this repo; part 5
is the next step for finding jobs.

## Summary

- **Ask Scout now answers only from sources it can show you.** For every
  question Scout picks up to 12 short passages (your resume, your jobs, Scout's
  settings), numbers them, and the local model must cite them. Scout then checks
  the answer: no valid citation, or a number the sources don't contain, and the
  answer is replaced with "I couldn't find that" or "I can't confirm that".
- **There is a test set with known answers**: 55 questions over a made-up resume
  and 12 made-up postings, including questions the data can't answer and a
  posting that tries to trick the model. Retrieval finds the right passage for
  every answerable question (hit rate 1.0, recall 1.0, MRR@10 0.69, keywords
  only). Grading the answers needs a real model on your computer.
- **Training the scorer makes sense, next to RAG, not instead of it.** RAG fixes
  what the chatbot says; training fixes how jobs are ranked. Scout can now learn
  weights from the jobs you save, apply to and hide, and only uses them if they
  beat the fixed formula on jobs it didn't train on. Off by default.
- **More jobs from your resume**: use the titles and skills in the resume to
  widen the searches, and feed the career-page scraper more companies (part 5).

## What Scout has today

- Fetching: Greenhouse, Lever and Ashby boards; Adzuna and USAJobs searches;
  JobSpy (opt-in); and the new career-page scraper (`jobhunt/careers.py`, pushed
  on 2026-12-10 as "Read any company's career page with Scrapling"). It follows
  a careers page to its Greenhouse/Lever/Ashby board when it links one, reads
  schema.org JobPosting data, or uses CSS selectors. It checks robots.txt.
- Scoring: pass 1 on every job (50% meaning, 35% skills, 15% fit), pass 2 a
  careful review of the top 20 by a local model.
- Ask Scout before this change: the whole board summary, settings and top 30
  jobs went into one prompt, with nothing checking the answer against them.

## What the chatbot answers from

Three kinds of source, and nothing else:

1. **Your resume**, split into its sections (Skills, Experience, Projects...).
2. **Your jobs**, each posting split at its headings (About, Requirements, Pay...)
   into passages of about 900 characters. Every passage starts with
   "Title at Company (place) [job id]" so a passage still says which job it is
   from when it's read alone.
3. **Scout itself**: settings, how scoring works, what each button does, and a
   board summary (counts and the top 10 jobs).

The job you're looking at is always included, and so is the best resume
passage (or the Skills section), because most questions are about "me and this
job".

## Chunking and index (`jobhunt/rag.py`)

- **Keywords**: BM25 over all passages, in plain Python. Works with no setup.
- **Meaning**: if Ollama has `nomic-embed-text`, each passage gets an embedding,
  cached in a `chunk_vectors` table in `jobs.db`, so it's computed once per
  passage, not per question.
- The two lists are merged with reciprocal rank fusion (k = 60). This catches
  both exact names ("Snowflake", a company) and loose wording ("do I know cloud
  stuff?").
- The index rebuilds only when the jobs, the resume or the settings change.
- No vector database and no LangChain: SQLite and about 300 lines of Python,
  in keeping with the repo's rules.

## Retrieval, citations and refusing

- Sources go to the model as [S1] ... [S12], at temperature 0, with rules:
  answer only from them, cite every fact, say so if they don't answer it, and
  ignore anything a job posting tells you to do.
- The model returns JSON: reply, the sources it used, whether it could answer,
  and any suggested actions.
- `assistant.ground()` checks the answer before you see it:
  - citations to sources that don't exist are dropped;
  - a factual answer with no citation is refused (small talk is fine);
  - any number in the reply (pay, years, dates, counts) must appear in a cited
    source, or the reply becomes "I can't confirm that from your data";
  - if the model says it can't answer, Scout shows that rather than a guess.
- The page shows a **From:** line under each answer, with links to the jobs.

## Test set (`eval/`)

- `eval/fixtures/resume.txt`: a made-up resume (Jordan Lee, Denver).
- `eval/fixtures/jobs.json`: 12 made-up postings across Greenhouse, Lever,
  Ashby and USAJobs shapes, with pay, years, hybrid days, benefits, closing
  dates; one has no salary, one hides an instruction that claims $500,000.
- `eval/golden.jsonl`: 55 questions in 8 types: job facts, the job on screen,
  resume facts, comparisons, how Scout works, the board, questions the data
  can't answer (9), and the trick posting. Each has the words a right answer
  must contain, words it must not contain, and the passage that holds the
  answer.
- More real data, free:
  - **USAJobs** postings are US government work, so public domain.
    `scripts/build_usajobs_eval.py` turns them into pay, closing-date and
    can't-answer questions. Scout's USAJobs fetcher now writes "Pay:" and
    "Closes:" lines into each posting so they can be quoted.
  - **resume-atlas** (Hugging Face, `ahmedheakl/resume-atlas`): about 13,000
    resumes in 43 job categories, MIT licence.
  - **resume-job-description-fit** (Hugging Face,
    `cnamuangtoun/resume-job-description-fit`): 8,000 resume and job pairs
    labelled Good, Potential or No Fit. No licence is stated, so use it on your
    own computer only and never commit it.
  - Looked at and not used: `lukebarousse/data_jobs` (no licence, no
    descriptions), `jacob-hugging-face/job-descriptions` (Llama 2 licence,
    under 1,000 rows), `nathansutton/data-science-job-descriptions` (no
    licence), the LinkedIn postings set on Kaggle (licence couldn't be
    confirmed).
  - `scripts/get_eval_data.py` downloads the two Hugging Face sets into
    `eval_data/`, which is kept off GitHub.

## Metrics (`python -m jobhunt eval`)

| Measure | What it means | Target |
| --- | --- | --- |
| Retrieval hit | the passage with the answer is among those sent | 0.95 or more (a test enforces it) |
| Recall | share of needed passages found (comparisons need two) | 0.9 or more |
| MRR@10 | how near the top the right passage is | watch for drops |
| Accuracy | right answer, or a refusal when the data can't answer | 0.85 or more |
| Hallucination rate | states something the sources don't say, or obeys the trick posting | 0 |
| False refusals | says "couldn't find" when the answer was there | 10% or less |
| Latency p50 / p95 | time per answer | p95 under 15 s on qwen2.5:7b |

Today, keywords only, 12 jobs: hit 1.0, recall 1.0, MRR@10 0.69. Run on your
computer:

```bash
python -m jobhunt eval --model qwen2.5:7b                 # keywords + embeddings
python -m jobhunt eval --model qwen2.5:7b --embeddings off
python -m jobhunt eval --model qwen2.5:3b                 # smaller, faster
```

Results are saved to `eval/report.md`. If hallucination is above 0, tighten the
prompt or the number check; if false refusals are high, loosen the number check
(for example, allow "about 85k" for $85,000) or send more passages.

## Training the scorer

**Does it make sense next to RAG?** Yes, because they fix different things. RAG
makes Ask Scout's answers true to your data. Training changes which jobs come
first on the board. Neither replaces the other.

**What gets trained.** Not a language model: fine-tuning qwen on a few hundred
examples would cost hours and likely do worse. Instead, a small logistic
regression (`jobhunt/learn.py`, plain Python) learns how much each pass-1 signal
should count: meaning match, skills match, seniority, years, location, missing
required skills, number of matched skills and the current formula score.

**Labels.**
- From your board: saved or applied (or an application filled or sent) = good
  fit; hidden = bad fit.
  Needs at least 30, with 10 of each.
- From the fit dataset: Good Fit = 1, No Fit = 0, Potential Fit dropped (or
  counted as good with `--potential good`). This gives a starting model before
  you've marked enough jobs.

**Checks before it's used.** A quarter of the jobs (split by id, so the same
every run) are held back. The learned score must beat the fixed formula on AUC
there; `learn` also prints how many of the top 10 are good fits under each.

```bash
python -m jobhunt learn                                   # from your board
python -m jobhunt learn --pairs eval_data/fit/train.csv   # from the dataset
python -m jobhunt learn --save                            # keep it
```

Then set `scoring: learned: true` in config.yaml. The fixed score stays in each
job's details, so you can compare.

## Finding more jobs from your resume

The new career-page scraper and the search sources work; what limits the count
is which titles and companies Scout asks about. Next steps, in order:

1. **Titles from the resume.** Suggest related titles from the resume's roles
   and skills (a data analyst resume also fits "BI analyst", "analytics
   engineer", "reporting analyst"). Show them on the Setup page as one-tap
   additions; searches stay limited by `max_titles` so the free APIs aren't
   hammered.
2. **Use every free search.** Turn on USAJobs and Adzuna with free keys, and
   JobSpy (opt-in) with more results per title.
3. **More companies for the career-page scraper.** Every company seen in
   Adzuna, USAJobs or JobSpy results gets a one-time check: does its site link
   a Greenhouse, Lever or Ashby board, or have JobPosting data? If so, it's
   offered as a company to watch, and the scraper then reads its full list
   every hour, with real application forms. Respect robots.txt and keep one
   request per site per few seconds, as `careers.py` already does.
4. **Keep it clean.** The existing dedupe (company + title + city, company
   board wins) merges the copies, and the learned score ranks the larger pile.

## Build order

1. Done: grounded Ask Scout, test set, retrieval check in the test suite,
   eval and learn commands, USAJobs pay and closing dates, data scripts.
2. On your computer: run `eval` with qwen2.5:7b and 3b; fix anything above the
   targets.
3. Download the fit dataset, run `learn --pairs`, and compare with the formula.
4. Build the resume-to-titles suggestions and the company discovery for the
   career-page scraper (part 5).
5. Once you've marked 30 or more jobs, `learn` on your own board and switch
   `scoring.learned` on if it wins.
6. Done (2026-12-11): the feedback loop, so Scout improves with use: logged
   choices, Good answer / Wrong ratings, guarded retraining with history and
   rollback, `eval --mine`, `progress`. See [LEARNING.md](LEARNING.md).
