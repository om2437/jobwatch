#!/usr/bin/env python3
"""Job watcher.

Checks the careers pages listed in config.yaml, finds roles whose titles match
your keywords, and sends the NEW ones to Telegram. Remembers what it has already
sent in seen.json so you never get the same job twice.

Run locally:  python watch.py          (prints instead of sending if Telegram isn't set)
"""
import html
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import requests
import yaml

HERE = Path(__file__).resolve().parent
CONFIG = yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))
SEEN_FILE = HERE / "seen.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
TIMEOUT = 30
FAIL_ALERT_AFTER = 3  # warn after this many failed runs in a row for one company


# ── matching ────────────────────────────────────────────────────────────────
def _phrase_re(words):
    return [re.compile(r"(?<![a-z0-9])" + re.escape(w.lower()) + r"(?![a-z0-9])") for w in words]


INCLUDE = _phrase_re(CONFIG["keywords"]["include"])
EXCLUDE = _phrase_re(CONFIG["keywords"]["exclude"])
LOCATIONS = [l.lower() for l in CONFIG.get("locations", [])]


def title_matches(title):
    t = title.lower()
    return any(p.search(t) for p in INCLUDE) and not any(p.search(t) for p in EXCLUDE)


def location_ok(location):
    if not LOCATIONS or location is None:
        return True
    loc = location.lower()
    return any(l in loc for l in LOCATIONS)


def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


# ── sources ─────────────────────────────────────────────────────────────────
def get_json(url):
    r = requests.get(url, headers={"User-Agent": UA}, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def fetch_greenhouse(board):
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs")
    return [
        {"title": j["title"], "location": (j.get("location") or {}).get("name", ""), "url": j["absolute_url"]}
        for j in data.get("jobs", [])
    ]


def fetch_lever(board):
    data = get_json(f"https://api.lever.co/v0/postings/{board}?mode=json")
    return [
        {"title": j["text"], "location": (j.get("categories") or {}).get("location", ""), "url": j["hostedUrl"]}
        for j in data
    ]


def fetch_ashby(board):
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}")
    return [{"title": j["title"], "location": j.get("location", ""), "url": j["jobUrl"]} for j in data.get("jobs", [])]


# When a page source has no link_pattern, only links whose address looks like a
# single job posting are kept (this drops menu, blog and "about us" links).
JOB_URL_RE = re.compile(
    r"/jobs?/|/careers?/details/|/positions?/|/openings?/|/roles?/|/vacanc|/requisition"
    r"|requisition|jobid|job_id|#!/job",
    re.I,
)
# Link texts that say nothing about the role; the URL slug is used instead.
GENERIC_TEXT = {"apply", "apply now", "learn more", "view", "view job", "details", "view details", "read more", "know more"}


def title_from_url(url):
    """Build a title from the last part of the URL, e.g. 12345-product-manager -> Product Manager."""
    path = url.split("?")[0].split("#")[0].rstrip("/")
    slug = path.rsplit("/", 1)[-1]
    slug = re.sub(r"^\d+[-_]?", "", slug)
    words = clean(re.sub(r"[-_+]+", " ", unquote(slug)))
    return words.title() if len(words) > 3 else ""


def link_title(link):
    lines = [clean(x) for x in (link.get("text") or "").split("\n") if clean(x)]
    title = next((x for x in lines if len(x) > 3 and x.lower() not in GENERIC_TEXT), "")
    for attr in ("aria", "title"):
        if not title:
            v = clean(link.get(attr))
            v = re.sub(r"^(learn more about|apply for|view)\s+", "", v, flags=re.I)
            if len(v) > 3 and v.lower() not in GENERIC_TEXT:
                title = v
    return title or title_from_url(link["href"])


LINKS_JS = """els => els.map(e => ({
  href: e.href,
  text: e.innerText || e.textContent || '',
  aria: e.getAttribute('aria-label') || '',
  title: e.getAttribute('title') || ''
}))"""


def fetch_smartrecruiters(board):
    """Public postings feed of a SmartRecruiters careers site (jobs.smartrecruiters.com/<board>)."""
    jobs, offset = [], 0
    while True:
        data = get_json(f"https://api.smartrecruiters.com/v1/companies/{board}/postings?limit=100&offset={offset}")
        for j in data.get("content", []):
            loc = j.get("location") or {}
            jobs.append({
                "title": clean(j["name"]),
                "location": loc.get("fullLocation") or loc.get("city") or "",
                "url": f"https://jobs.smartrecruiters.com/{board}/{j['id']}",
            })
        offset += 100
        if not data.get("content") or offset >= data.get("totalFound", 0):
            return jobs


def fetch_pages(sources):
    """Open each public careers page in a headless browser and read its job links.

    A source can have one `url` or a list of `urls`; jobs from all of them are combined.
    """
    results = {}
    if not sources:
        return results
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(user_agent=UA, locale="en-IN", viewport={"width": 1366, "height": 2000})
        for src in sources:
            urls = src.get("urls") or [src["url"]]
            pat = re.compile(src["link_pattern"]) if src.get("link_pattern") else JOB_URL_RE
            jobs, seen_urls, errors = [], set(), []
            for url in urls:
                page = ctx.new_page()
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                    try:
                        page.wait_for_load_state("networkidle", timeout=20_000)
                    except Exception:
                        pass
                    page.wait_for_timeout(src.get("wait_ms", 4000))
                    links = page.eval_on_selector_all("a[href]", LINKS_JS)
                    if not any(pat.search(l["href"]) for l in links):
                        # Slow page: give it one more chance before giving up.
                        page.wait_for_timeout(10_000)
                        links = page.eval_on_selector_all("a[href]", LINKS_JS)
                    for l in links:
                        href = l["href"] if "#!" in l["href"] else l["href"].split("#")[0]
                        if not pat.search(href):
                            continue
                        # Drop the query string (search terms, tracking) when the
                        # address still points at the job without it.
                        short = href.split("?")[0]
                        if "#!" not in href and pat.search(short):
                            href = short
                        title = link_title(l)
                        if not title or href in seen_urls:
                            continue
                        seen_urls.add(href)
                        jobs.append({"title": title, "location": None, "url": href})
                except Exception as e:  # keep going if one page breaks
                    errors.append(f"{type(e).__name__}: {str(e)[:120]}")
                finally:
                    page.close()
            # Only report an error if every page failed.
            err = errors[0] if errors and len(errors) == len(urls) else None
            results[src["name"]] = (jobs, err)
        browser.close()
    return results


# ── telegram ────────────────────────────────────────────────────────────────
def send(text):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("\n--- (Telegram not set, printing instead) ---\n" + re.sub("<[^>]+>", "", text))
        return
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3800:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    for c in chunks:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": c, "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=TIMEOUT,
        )
        if not r.ok:
            print("Telegram error:", r.status_code, r.text[:300], file=sys.stderr)


IST = timezone(timedelta(hours=5, minutes=30))


def short_location(loc):
    """'Bengaluru, Karnataka, India' -> 'Bengaluru'."""
    return clean((loc or "").split(",")[0].split("|")[0])


def fmt_job(job):
    t = html.escape(job["title"])
    loc = short_location(job.get("location"))
    loc = f" · <i>{html.escape(loc)}</i>" if loc else ""
    return f"  • <a href=\"{html.escape(job['url'])}\">{t}</a>{loc}"


def build_message(headline, new_jobs, sources_ok, sources_total, failed, open_matches):
    """One tidy Telegram update: roles grouped by company, then a short status footer."""
    now = datetime.now(IST)
    when = now.strftime("%a, %d %b · %I:%M %p").replace(" 0", " ")
    lines = [f"🎯 <b>Job Watch</b> · {when}", ""]
    if new_jobs:
        by_company = {}
        for company, job in new_jobs:
            by_company.setdefault(company, []).append(job)
        n, c = len(new_jobs), len(by_company)
        lines.append(f"<b>{headline or '🆕'} {n} new role{'s' if n != 1 else ''}</b> at {c} compan{'ies' if c != 1 else 'y'}")
        for company, jobs in by_company.items():
            lines += ["", f"🏢 <b>{html.escape(company)}</b> ({len(jobs)})"]
            lines += [fmt_job(j) for j in jobs]
    else:
        lines.append("☕ <b>No new roles</b> since the last check.")
    lines += ["", "──────────"]
    lines.append(f"📊 {open_matches} matching roles open across {sources_total} companies")
    if failed:
        lines.append(f"⚠️ {sources_ok}/{sources_total} sources working. Not read: " + ", ".join(html.escape(f) for f in failed))
    else:
        lines.append(f"✅ All {sources_total} sources working")
    # Scheduled at 8:47 AM and 5:47 PM IST (GitHub may start a run a little late).
    next_run = "8:47 AM" if now.hour < 8 else "5:47 PM" if now.hour < 17 else "8:47 AM tomorrow"
    lines.append(f"⏰ Next check: {next_run}")
    return "\n".join(lines)


# ── main ────────────────────────────────────────────────────────────────────
def main():
    state = json.loads(SEEN_FILE.read_text()) if SEEN_FILE.exists() else {}
    seen = state.setdefault("seen", {})
    health = state.setdefault("health", {})
    first_run = not state.get("initialized")
    state["initialized"] = True
    manual = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"
    today = date.today().isoformat()

    companies = CONFIG["companies"]
    fetched = {}

    page_sources = [c for c in companies if c["type"] == "page"]
    fetched.update(fetch_pages(page_sources))

    for c in companies:
        if c["type"] == "page":
            continue
        try:
            fn = {
                "greenhouse": fetch_greenhouse,
                "lever": fetch_lever,
                "ashby": fetch_ashby,
                "smartrecruiters": fetch_smartrecruiters,
            }[c["type"]]
            fetched[c["name"]] = (fn(c["board"]), None)
        except Exception as e:
            fetched[c["name"]] = ([], f"{type(e).__name__}: {str(e)[:120]}")

    new_jobs, report, warnings = [], [], []
    open_matches = 0
    for c in companies:
        name = c["name"]
        jobs, err = fetched.get(name, ([], "not fetched"))
        matched = [
            j for j in jobs
            if (c.get("match_all") or title_matches(j["title"])) and location_ok(j.get("location"))
        ]
        open_matches += len(matched)
        ok = err is None and len(jobs) > 0
        h = health.setdefault(name, {"fails": 0})
        h["fails"] = 0 if ok else h["fails"] + 1
        h["last_total"] = len(jobs)
        if h["fails"] == FAIL_ALERT_AFTER:
            warnings.append(f"⚠️ {name}: no jobs read for {FAIL_ALERT_AFTER} runs ({err or 'page found 0 links'}). Its page may have changed.")
        report.append(f"{'✅' if ok else '❌'} {name}: {len(jobs)} roles read, {len(matched)} match" + (f" ({err})" if err else ""))

        for j in matched:
            key = f"{name}|{j['url']}"
            if key not in seen:
                seen[key] = today
                new_jobs.append((name, j))

    print("\n".join(report))

    failed = [c["name"] for c in companies if health[c["name"]]["fails"] > 0]
    total = len(companies)
    args = dict(new_jobs=new_jobs, sources_ok=total - len(failed), sources_total=total,
                failed=failed, open_matches=open_matches)
    today_ist = datetime.now(IST).date().isoformat()

    if first_run:
        send(build_message("🚀 Job watcher is live!", **args))
    # New roles are always sent. With nothing new, one short update a day
    # still arrives, so you know the watcher is running.
    sent = first_run or bool(new_jobs) or manual or state.get("last_message_date") != today_ist
    if sent and not first_run:
        send(build_message("🆕", **args))
    if warnings:
        send("\n".join(warnings))
    if manual:
        send("<b>🔎 Source check</b>\n" + "\n".join(html.escape(r) for r in report))
    if sent:
        state["last_message_date"] = today_ist

    SEEN_FILE.write_text(json.dumps(state, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
