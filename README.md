# Job Watch 🎯

[![Job watcher](https://github.com/om2437/jobwatch/actions/workflows/watch.yml/badge.svg)](https://github.com/om2437/jobwatch/actions/workflows/watch.yml)
[![Tests](https://github.com/om2437/jobwatch/actions/workflows/tests.yml/badge.svg)](https://github.com/om2437/jobwatch/actions/workflows/tests.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A personal job-search assistant that runs on its own, twice a day, for free.
It reads the careers pages of 30+ companies, keeps only the **entry-level product,
strategy, program and founder's-office roles in India** that a new graduate can
realistically get, and sends them to Telegram with a short summary of what each
role asks for.

I built it during my final-year job search. Checking dozens of careers sites by hand
was slow, and many "Product Manager" postings quietly ask for 3–8 years of experience.
Job Watch reads the **job description**, not just the title, so the alerts stay short
and relevant.

---

## What an alert looks like

From a test run, shortened (each role title is a link to the posting):

```
🎯 For you · Sat, 19 Dec · 3:42 PM

3 new roles that ask for no experience (or up to 6 months)

🏢 PhonePe (1)
  • Associate Business Analyst (SRA) · Bengaluru · 🎓 fresher OK
      🏷 SQL · Excel · Analytics · Fintech · Stakeholders

🏢 Karya (1)
  • Associate - Founder's Office · Bengaluru
      ↳ Highly organised: You manage multiple threads at once, prioritise well, and
        thrive in a fast-moving…; Excellent communicator: You write clear, polished
        emails, briefs and decks, with strong attention to detail.
      🏷 Analytics · Stakeholders
```
```
🤞 Worth a shot · Sat, 19 Dec · 3:42 PM

4 startup roles asking for under 2 years of experience

🏢 Gushwork (1)
  • Associate Product Manager · Bengaluru · 1+ yr
      ↳ 1 to 3 years of experience in product, growth, ops, or founder's office roles
        in B2B SaaS / tech.; Strong analytical foundation; comfortable with dashboards,
        cohort analysis, funnel tracing, SQL/notebooks (or…
      🏷 SQL · Analytics · B2B/SaaS · ML/LLMs
──────────
📊 13 roles for you open across 31 companies
🧹 Left out 102 that need more experience
✅ All 31 sources working
⏰ Next check: 5:47 PM
```

Goldman Sachs roles, including every India role on its campus page, arrive in a
separate 🏦 message. On days with nothing new, one short status update still arrives,
so silence never hides a broken run.

---

## How it works

```mermaid
flowchart LR
    A["GitHub Actions<br/>8:47 AM & 5:47 PM IST"] --> B[watch.py]
    B --> C1["Job-board feeds<br/>Greenhouse · Lever · Ashby<br/>SmartRecruiters · Workable"]
    B --> C2["Careers pages<br/>headless Chromium"]
    C1 --> D["Title filter<br/>keywords + India"]
    C2 --> D
    D --> E["Read each new role's<br/>job description"]
    E --> F{"Experience<br/>asked?"}
    F -->|"none / up to 6 months"| G["🎯 For you"]
    F -->|"under 2 yrs, startup"| H["🤞 Worth a shot"]
    F -->|"2+ yrs"| I[left out]
    G --> J[Telegram]
    H --> J
    B --> K[("seen.json<br/>committed back")]
```

1. **Collect.** Companies that use a hiring platform (Greenhouse, Lever, Ashby,
   SmartRecruiters, Workable) are read from the platform's public job feed. Others
   (Google, Amazon, Microsoft, Atlassian, Goldman Sachs, ITC) are opened in headless
   Chromium with Playwright, and only links that point at a single job posting are kept,
   so menu and blog links are ignored.
2. **Filter titles.** A title must contain an include phrase ("associate product
   manager", "founder's office", "program manager", ...) and no exclude phrase ("senior",
   "lead", "director", "engineer", "intern", ...). Feeds with locations are limited to India.
3. **Read the description.** For each new match, the job text is fetched and parsed for
   the experience it asks for ("0-2 years", "5+ years of product management", "18 months",
   "freshers welcome"), while skipping false hits like "a 10 year old company".
   The first points of the requirements section become the "↳" line, and the skills it
   mentions become tags.
4. **Sort.** Roles needing no experience go to *For you*. Startup roles needing under
   2 years go to *Worth a shot*. Big companies only ever appear in *For you*.
   Everything else is dropped.
5. **Remember.** `seen.json` records what was sent (and what was left out), so the same
   role never arrives twice. The workflow commits it back to the repo after each run.
6. **Monitor itself.** Each message footer shows how many sources were read, and a ⚠️
   warning arrives if a company returns nothing for 3 runs in a row, which usually means
   its site changed.

## Design choices

- **Public pages only.** It reads what any visitor can see, at most twice a day,
  with no logins and no private APIs. Sites that block automated visitors
  (for example Uber, from GitHub's servers) are removed rather than worked around.
- **Description over title.** Titles are unreliable: "Product Manager" can be a fresher
  role at one company and a 6-year role at another. When a description says nothing
  about experience, entry-level titles are kept, so a good role isn't silently lost.
- **Zero cost, zero servers.** It runs on GitHub Actions' free tier, uses the repo
  itself as storage, and sends messages through the free Telegram Bot API.
- **Config, not code.** Companies, keywords and rules live in [`config.yaml`](config.yaml).
  Adding a company on a supported job board takes three lines.

## Tech stack

Python 3.12 · Playwright (headless Chromium) · Requests · PyYAML · GitHub Actions
(cron + commits as storage) · Telegram Bot API · pytest

## Project structure

```
watch.py                     fetch → filter → read descriptions → sort → send
config.yaml                  companies, keywords, locations and per-company rules
seen.json                    memory of roles already sent (updated by the workflow)
tests/test_watch.py          offline tests for parsing, filtering and sorting
.github/workflows/watch.yml  runs the watcher twice a day and saves seen.json
.github/workflows/tests.yml  runs the tests on every code change
```

---

## Run your own

### 1. Make a Telegram bot
1. In Telegram, open **@BotFather**, send `/newbot`, and copy the **token** it gives you.
2. Send your new bot any message, then open
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` and copy the number after
   `"chat":{"id":`. That is your **chat ID**.

### 2. Set up the repository
1. Fork or copy this repository.
2. **Settings → Secrets and variables → Actions**: add `TELEGRAM_BOT_TOKEN` and
   `TELEGRAM_CHAT_ID`.
3. **Settings → Actions → General → Workflow permissions**: choose
   **Read and write permissions**, so the workflow can save `seen.json`.
4. **Actions → Job watcher → Run workflow** to run it once. After that it runs on its own.

### Run it locally
```bash
pip install -r requirements.txt
python -m playwright install chromium
python watch.py        # without the Telegram variables it prints the messages instead
python -m pytest -q    # run the tests
```

## Configuration

Everything is in [`config.yaml`](config.yaml):

| Setting | What it does |
|---|---|
| `keywords.include` / `exclude` | Phrases a title must / must not contain |
| `locations` | Locations kept for job-board feeds (Indian cities) |
| `companies` | The sources: `type: greenhouse / lever / ashby / smartrecruiters / workable` with a `board`, or `type: page` with a `url` or `urls` |
| `link_pattern`, `wait_ms`, `stop_when_empty` | For careers pages: which links are jobs, extra load time, stop after the last results page |
| `big: true` | Big company: only roles needing no experience are sent |
| `include` / `exclude` | Extra title keywords for one company |
| `message: <name>` | Send that company's roles in their own message |
| `match_all`, `title_has` | Send every role (e.g. campus programmes), optionally only titles containing certain words |

## License

[MIT](LICENSE)
