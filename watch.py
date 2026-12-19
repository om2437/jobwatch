#!/usr/bin/env python3
"""Job Watch: entry-level job alerts on Telegram.

Reads the job boards and careers pages listed in config.yaml, keeps titles that
match your keywords, reads each new role's description to find the experience it
asks for, and sends the roles you can realistically get to Telegram:
"For you" (no experience or up to 6 months) and "Worth a shot" (startups, under
2 years). seen.json remembers what was already sent.

Run locally:  python watch.py   (prints the messages if Telegram isn't set)
Tests:        python -m pytest -q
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


def norm_title(title):
    return html.unescape(title or "").replace("\u2019", "'").replace("\u2018", "'").lower()


def title_matches(title, extra_exclude=(), extra_include=()):
    t = norm_title(title)
    return (any(p.search(t) for p in INCLUDE + list(extra_include))
            and not any(p.search(t) for p in EXCLUDE)
            and not any(p.search(t) for p in extra_exclude))


def location_ok(location):
    if not LOCATIONS or location is None:
        return True
    loc = location.lower()
    return any(l in loc for l in LOCATIONS)


def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


def strip_html(s):
    """HTML to plain text, one line per paragraph / list item."""
    t = html.unescape(s or "")
    t = re.sub(r"(?i)<\s*(?:br|/p|/li|li|/h\d|/div|/ul)[^>]*>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    return "\n".join(c for c in (clean(x) for x in t.split("\n")) if c)


# ── what the role is looking for ────────────────────────────────────────────
REQ_HEAD_RE = re.compile(
    r"(?im)^.{0,40}(?:what (?:we(?:'|\u2019)re|we are|you(?:'ll)?) (?:looking for|need|bring)|who you are|you (?:have|bring|are)"
    r"|requirements?|qualifications?|must[- ]haves?|you(?:'|\u2019)d be a (?:good|great) fit|about you|skills|eligibility"
    r"|what (?:it|you(?:'|\u2019)ll) (?:takes?|need))\b.{0,40}$"
)
SKILL_TAGS = [
    ("SQL", r"\bsql\b"), ("Python", r"\bpython\b"), ("Excel", r"\bexcel\b"),
    ("Analytics", r"analytic|data[- ]driven|metrics"), ("A/B tests", r"a/b test|experimentation"),
    ("MBA", r"\bmba\b"), ("B.Tech/Engg", r"b\.?\s?tech|engineering degree|computer science"),
    ("Consulting", r"consulting|consultant"), ("B2B/SaaS", r"\bb2b\b|\bsaas\b"),
    ("Fintech", r"fintech|payments?\b|lending|banking"), ("ML/LLMs", r"machine learning|\bml\b|\bllms?\b"),
    ("Stakeholders", r"stakeholder|cross[- ]functional"), ("Product sense", r"product sense|user research|prds?\b|roadmap"),
]


def looking_for(desc, max_items=2, max_len=110):
    """First points of the description's requirements section, plus skill tags."""
    if not desc:
        return "", []
    text = desc.replace("\u2019", "'")
    points = []
    m = REQ_HEAD_RE.search(text)
    if m:
        lines = []
        for line in text[m.end():].split("\n"):
            line = clean(line.lstrip("•·-*●▪◦– \t"))
            if lines and line[:1].islower():
                lines[-1] += " " + line  # a sentence broken over two lines
            elif line:
                lines.append(line)
            if len([x for x in lines if len(x) >= 15]) > max_items:
                break
        for line in lines:
            if len(line) < 15:
                continue
            if len(line) > max_len:
                line = line[:max_len].rsplit(" ", 1)[0] + "…"
            points.append(line)
            if len(points) == max_items:
                break
    low = desc.lower()
    tags = [name for name, rx in SKILL_TAGS if re.search(rx, low)][:5]
    return "; ".join(points), tags



# ── experience ──────────────────────────────────────────────────────────────
# A title can say "Product Manager" for a fresher role at one company and a
# 6-year role at another, so the job description is read too: roles that ask
# for more than `max_experience_years` are skipped.
YEARS_RE = re.compile(
    r"(?<![\d.])(\d{1,2})(?:\.\d+)?\s*(?:\+|plus)?\s*(?:(?:-|to)\s*\d{1,2}\s*\+?\s*)?(years?|yrs?|months?)\b"
)
EXP_CONTEXT_RE = re.compile(r"experience|\bexp\b|work|industry|relevant|professional|background|role")
YEARS_OF_RE = re.compile(
    r"\s*(?:'|\u2019)?\s*(?:of|in|across|as|at|with|working|building|leading|managing|running|owning|on)\s")  # "5+ years of product management"
NOT_EXP_RE = re.compile(r"[\s-]*(?:old|ago|history|warranty|legacy|journey|of (?:excellence|trust|history))")
FRESHER_RE = re.compile(
    r"\bfreshers?\b|new grad|recent grad|graduating|campus|\b20\d\d (?:batch|graduates?|pass ?outs?)\b"
    r"|batch of 20\d\d|entry[- ]level|no prior experience"
)


def required_years(title, text):
    """Smallest years of experience the job asks for: 0 for fresher roles, None if it doesn't say."""
    for part, is_title in ((title, True), (text, False)):
        t = (part or "").lower().replace("\u2013", "-").replace("\u2014", "-").replace("\xa0", " ")
        for m in YEARS_RE.finditer(t):
            n = int(m.group(1))
            if n > 20:
                continue
            after, before = t[m.end(): m.end() + 45], t[max(0, m.start() - 35): m.start()]
            line_start = before.rstrip(" \t•·*●▪◦-:").endswith("\n") or not before.strip()
            if not is_title and (NOT_EXP_RE.match(after) or not (
                    line_start or YEARS_OF_RE.match(after) or EXP_CONTEXT_RE.search(after + " " + before))):
                continue  # e.g. "a 10 year old company", "founded 20 years ago"
            return n // 12 if m.group(2).startswith("month") else n  # 6 months -> 0, 18 months -> 1
    if FRESHER_RE.search(f"{title} {text}".lower()):
        return 0
    return None


# Titles that are clearly entry-level, for roles whose description gives no years.
ENTRY_TITLE_RE = re.compile(
    r"\bassociate\b(?!\s*(?:director|vice|partner|manager))|\bapm\b|analyst|trainee|junior|\bjr\b"
    r"|graduate|new grad|fresher|entry|assistant program|campus"
)


LEVEL_TITLE_RE = re.compile(r"\b(?:ii|iii|iv|2|3|spm|sde ?2)\b")


def tier(years, title, big):
    """'for_you': asks for no experience (or up to 6 months).
    'shot': a startup role asking for under 2 years, worth applying to.
    None: leave it out (more experience, or a big company asking for any)."""
    if years == 0 or (years is None and ENTRY_TITLE_RE.search(norm_title(title))):
        return "for_you"
    if big:
        return None
    if years is None and LEVEL_TITLE_RE.search(norm_title(title)):
        return None  # "Product Manager II", "SPM": experience expected even if unstated
    if years is None or years < 2:
        return "shot"
    return None


# ── sources ─────────────────────────────────────────────────────────────────
def get_json(url):
    r = requests.get(url, headers={"User-Agent": UA}, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def fetch_greenhouse(board):
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
    return [
        {"title": j["title"], "location": (j.get("location") or {}).get("name", ""), "url": j["absolute_url"],
         "desc": strip_html(j.get("content"))}
        for j in data.get("jobs", [])
    ]


def fetch_lever(board):
    data = get_json(f"https://api.lever.co/v0/postings/{board}?mode=json")
    return [
        {"title": j["text"], "location": (j.get("categories") or {}).get("location", ""), "url": j["hostedUrl"],
         "desc": "\n".join([j.get("descriptionPlain") or ""]
                           + [f"{l.get('text', '')}\n{strip_html(l.get('content'))}" for l in j.get("lists") or []]
                           + [j.get("additionalPlain") or ""])}
        for j in data
    ]


def fetch_ashby(board):
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}")
    return [
        {"title": j["title"], "location": j.get("location", ""), "url": j["jobUrl"], "desc": j.get("descriptionPlain", "")}
        for j in data.get("jobs", [])
    ]


def fetch_workable(board):
    """Public jobs feed of a Workable careers page (apply.workable.com/<board>)."""
    data = get_json(f"https://apply.workable.com/api/v1/widget/accounts/{board}?details=true")
    return [
        {"title": j["title"], "location": ", ".join(x for x in (j.get("city"), j.get("country")) if x),
         "url": j["url"], "desc": f"{j.get('experience') or ''} {strip_html(j.get('description'))}"}
        for j in data.get("jobs", [])
    ]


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
                "detail_api": f"https://api.smartrecruiters.com/v1/companies/{board}/postings/{j['id']}",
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
                before = len(jobs)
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
                if src.get("stop_when_empty") and len(jobs) == before and not errors:
                    break  # past the last results page
            # Only report an error if every page failed.
            err = errors[0] if errors and len(errors) == len(urls) else None
            results[src["name"]] = (jobs, err)
        browser.close()
    return results


def fill_descriptions(jobs, max_pages=40):
    """Get the job text for roles whose list didn't include it (SmartRecruiters, careers pages)."""
    for j in jobs:
        if "desc" not in j and j.get("detail_api"):
            try:
                secs = get_json(j["detail_api"]).get("jobAd", {}).get("sections", {})
                j["desc"] = " ".join(strip_html(v.get("text")) for v in secs.values() if isinstance(v, dict))
            except Exception:
                j["desc"] = ""
    pages = [j for j in jobs if "desc" not in j][:max_pages]
    if not pages:
        return
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(user_agent=UA, locale="en-IN", viewport={"width": 1366, "height": 2000})
        for j in pages:
            page = ctx.new_page()
            try:
                page.goto(j["url"], wait_until="domcontentloaded", timeout=45_000)
                try:
                    page.wait_for_load_state("networkidle", timeout=15_000)
                except Exception:
                    pass
                page.wait_for_timeout(3000)
                j["desc"] = page.inner_text("body")[:30_000]
            except Exception:
                j["desc"] = ""
            finally:
                page.close()
        browser.close()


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
    t = html.escape(clean(html.unescape(job["title"])), quote=False)
    loc = short_location(job.get("location"))
    loc = f" · <i>{html.escape(loc)}</i>" if loc else ""
    y = job.get("years")
    exp = "" if y is None else " · 🎓 fresher OK" if y == 0 else f" · {y}+ yr"
    out = f"  • <a href=\"{html.escape(job['url'])}\">{t}</a>{loc}{exp}"
    want, tags = looking_for(job.get("desc", ""))
    if want:
        out += f"\n      ↳ <i>{html.escape(want, quote=False)}</i>"
    if tags:
        out += "\n      🏷 " + html.escape(" · ".join(tags), quote=False)
    return out


def build_separate_message(title, new_jobs):
    """Its own message for one company (or group, e.g. Goldman Sachs + its campus page)."""
    when = datetime.now(IST).strftime("%a, %d %b · %I:%M %p").replace(" 0", " ")
    n = len(new_jobs)
    lines = [f"🏦 <b>{html.escape(title)}</b> · {when}", "",
             f"<b>🆕 {n} new role{'s' if n != 1 else ''}</b>"]
    by_source = {}
    for source, job in new_jobs:
        by_source.setdefault(source, []).append(job)
    for source, jobs in by_source.items():
        if len(by_source) > 1 or source != title:
            lines += ["", f"📂 <b>{html.escape(source)}</b> ({len(jobs)})"]
        else:
            lines.append("")
        lines += [fmt_job(j) for j in jobs]
    return "\n".join(lines)


def company_blocks(new_jobs):
    by_company = {}
    for company, job in new_jobs:
        by_company.setdefault(company, []).append(job)
    lines = []
    for company, jobs in by_company.items():
        lines += ["", f"🏢 <b>{html.escape(company)}</b> ({len(jobs)})"]
        lines += [fmt_job(j) for j in jobs]
    return lines


def when_text():
    return datetime.now(IST).strftime("%a, %d %b · %I:%M %p").replace(" 0", " ")


def list_message(title, intro, new_jobs):
    return [f"{title} · {when_text()}", "", intro] + company_blocks(new_jobs)


def status_lines(sources_ok, sources_total, failed, open_matches, newly_skipped):
    now = datetime.now(IST)
    lines = ["", "──────────", f"📊 {open_matches} roles for you open across {sources_total} companies"]
    if newly_skipped:
        lines.append(f"🧹 Left out {newly_skipped} that need more experience")
    if failed:
        lines.append(f"⚠️ {sources_ok}/{sources_total} sources working. Not read: " + ", ".join(html.escape(f) for f in failed))
    else:
        lines.append(f"✅ All {sources_total} sources working")
    # Scheduled at 8:47 AM and 5:47 PM IST (GitHub may start a run a little late).
    next_run = "8:47 AM" if now.hour < 8 else "5:47 PM" if now.hour < 17 else "8:47 AM tomorrow"
    lines.append(f"⏰ Next check: {next_run}")
    return lines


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
                "workable": fetch_workable,
            }[c["type"]]
            fetched[c["name"]] = (fn(c["board"]), None)
        except Exception as e:
            fetched[c["name"]] = ([], f"{type(e).__name__}: {str(e)[:120]}")

    new_jobs, report, warnings = [], [], []
    open_matches = 0
    skipped = state.setdefault("skipped", {})  # roles left out for experience: key -> years
    candidates = []
    for c in companies:
        name = c["name"]
        jobs, err = fetched.get(name, ([], "not fetched"))
        own_exclude = _phrase_re(c.get("exclude", []))  # optional per-company keywords
        own_include = _phrase_re(c.get("include", []))
        title_has = [w.lower() for w in c.get("title_has", [])]  # e.g. only India campus roles
        matched = [
            j for j in jobs
            if (c.get("match_all") or title_matches(j["title"], own_exclude, own_include))
            and location_ok(j.get("location"))
            and (not title_has or any(w in norm_title(j["title"]) for w in title_has))
        ]
        ok = err is None and len(jobs) > 0
        h = health.setdefault(name, {"fails": 0})
        h["fails"] = 0 if ok else h["fails"] + 1
        h["last_total"] = len(jobs)
        if h["fails"] == FAIL_ALERT_AFTER:
            warnings.append(f"⚠️ {name}: no jobs read for {FAIL_ALERT_AFTER} runs ({err or 'page found 0 links'}). Its page may have changed.")
        report.append(f"{'✅' if ok else '❌'} {name}: {len(jobs)} roles read, {len(matched)} match" + (f" ({err})" if err else ""))

        for j in matched:
            key = f"{name}|{j['url']}"
            if key in skipped:
                continue
            open_matches += 1
            if key not in seen:
                candidates.append((name, c, j, key))

    # Read the description of each new candidate and sort it into
    # "For you" / "Worth a shot", or leave it out.
    newly_skipped = 0
    fill_descriptions([j for _, c, j, _ in candidates if not c.get("match_all")])
    for name, c, j, key in candidates:
        if c.get("match_all"):
            j["tier"] = "for_you"
        else:
            j["years"] = required_years(j["title"], j.get("desc", ""))
            j["tier"] = tier(j["years"], j["title"], c.get("big"))
        if j["tier"] is None:
            skipped[key] = j["years"] if j["years"] is not None else -1
            newly_skipped += 1
            open_matches -= 1
            continue
        seen[key] = today
        new_jobs.append((name, j))
        j["_message"] = c.get("message")  # companies with "message:" get their own Telegram message

    print("\n".join(report))

    failed = [c["name"] for c in companies if health[c["name"]]["fails"] > 0]
    total = len(companies)
    footer = status_lines(total - len(failed), total, failed, open_matches, newly_skipped)
    today_ist = datetime.now(IST).date().isoformat()
    daily_due = state.get("last_message_date") != today_ist

    # Companies with "message: <name>" in config.yaml (e.g. Goldman Sachs) are
    # sent in their own message, so they don't get mixed into the main lists.
    separate = {}
    for n, j in new_jobs:
        if j.get("_message"):
            separate.setdefault(j["_message"], []).append((n, j))
    main_jobs = [(n, j) for n, j in new_jobs if not j.get("_message")]
    for_you = [(n, j) for n, j in main_jobs if j["tier"] == "for_you"]
    shot = [(n, j) for n, j in main_jobs if j["tier"] == "shot"]

    messages = []
    if for_you:
        k = len(for_you)
        messages.append(list_message(
            "🎯 <b>For you</b>",
            f"<b>{k} new role{'s' if k != 1 else ''}</b> that ask for no experience (or up to 6 months)", for_you))
    if shot:
        k = len(shot)
        messages.append(list_message(
            "🤞 <b>Worth a shot</b>",
            f"<b>{k} startup role{'s' if k != 1 else ''}</b> asking for under 2 years of experience", shot))
    if not messages and (first_run or manual or daily_due):
        # Nothing new: still one short update a day, so you know it's running.
        note = "☕ <b>No new roles for you</b> since the last check."
        if separate:
            note = "☕ No other new roles. " + ", ".join(html.escape(e) for e in separate) + " has its own message."
        messages.append([f"🔔 <b>Job Watch</b> · {when_text()}", "", note])
    if messages:
        messages[-1] += footer
    for m in messages:
        send("\n".join(m))
    for title, jobs in separate.items():
        send(build_separate_message(title, jobs))
    sent = bool(messages or separate)
    if warnings:
        send("\n".join(warnings))
    if manual:
        send("<b>🔎 Source check</b>\n" + "\n".join(html.escape(r) for r in report))
    if sent:
        state["last_message_date"] = today_ist

    SEEN_FILE.write_text(json.dumps(state, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
