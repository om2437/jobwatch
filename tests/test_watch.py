"""Offline tests for the parts of watch.py that decide what reaches Telegram."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import watch  # noqa: E402


# ── reading the experience a role asks for ──────────────────────────────────
@pytest.mark.parametrize("title, desc, years", [
    ("Business Analyst (2 to 4 Years) - Consumer", "", 2),
    ("Growth Management - UPI I Exp- 4- 6 Years", "", 4),
    ("Product Manager", "Minimum qualifications: 2 years of experience in product management.", 2),
    ("Product Manager", "BASIC QUALIFICATIONS\n5+ years of product or program management", 5),
    ("PM", "Requirements\n5–8 years across Inbound or PLG at a B2B SaaS company", 5),
    ("APM", "We are a 10 year old company. You have 0-1 years of experience in product.", 0),
    ("APM", "Minimum 6 months experience in product management", 0),
    ("APM", "At least 18 months of work experience", 1),
    ("APM", "Open to freshers from top colleges.", 0),
    ("APM", "Founded 20 years ago. Built on 15 years of trust.", None),
    ("APM", "Great communication and ownership.", None),
])
def test_required_years(title, desc, years):
    assert watch.required_years(title, desc) == years


# ── sorting into "For you" / "Worth a shot" ─────────────────────────────────
@pytest.mark.parametrize("years, title, big, expected", [
    (0, "Product Manager", True, "for_you"),             # fresher role, even at a big company
    (None, "Associate Product Manager", True, "for_you"),  # entry-level title, no years stated
    (1, "Product Manager", True, None),                  # big company asking for experience
    (1, "Associate Product Manager", False, "shot"),     # startup, under 2 years
    (None, "Program Manager", False, "shot"),
    (None, "Product Manager II/SPM", False, None),       # level-2 title, experience expected
    (2, "APM", False, None),                             # 2+ years is out
])
def test_tier(years, title, big, expected):
    assert watch.tier(years, title, big) == expected


# ── title keywords ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("title, expected", [
    ("Associate Product Manager", True),
    ("Founder’s Office: Revenue Operations", True),       # curly apostrophe
    ("Associate - Founder&#x27;s Office", True),          # HTML entity from a job board
    ("Senior Product Manager", False),
    ("Private Bank Underwriting Analyst", False),
    ("Analyst - Software Engineering", False),
    ("Summer Analyst", False),
])
def test_title_matches(title, expected):
    assert watch.title_matches(title) is expected


def test_company_specific_keywords():
    gs_include = watch._phrase_re(["analyst"])
    assert watch.title_matches("Human Capital Management - Analyst - HRIS", (), gs_include)
    assert not watch.title_matches("Human Capital Management - Analyst - HRIS")
    swiggy_exclude = watch._phrase_re(["growth manager"])
    assert not watch.title_matches("Growth Manager I", swiggy_exclude)


# ── careers-page links ──────────────────────────────────────────────────────
def test_title_from_url_slug():
    url = "https://www.google.com/about/careers/applications/jobs/results/129588321587208902-product-manager-google-one?q=pm"
    assert watch.title_from_url(url) == "Product Manager Google One"


def test_link_title_falls_back_to_aria_label():
    link = {"href": "https://x.com/jobs/1", "text": "", "aria": "Learn more about Product Manager, Pay", "title": ""}
    assert watch.link_title(link) == "Product Manager, Pay"


@pytest.mark.parametrize("url, is_job", [
    ("https://www.atlassian.com/company/careers/details/30177", True),
    ("https://careers.example.com/jobs/1234", True),
    ("https://www.atlassian.com/collections/strategy", False),
    ("https://itcportal.com/about-itc/sustainability/vision-and-strategy.html", False),
])
def test_menu_links_are_not_jobs(url, is_job):
    assert bool(watch.JOB_URL_RE.search(url)) is is_job


# ── "looking for" line ──────────────────────────────────────────────────────
def test_looking_for():
    desc = ("About us\nWe build payments.\nWhat we're looking for\n"
            "- 0-2 years in product or analytics roles\n"
            "- Strong SQL and Excel skills, comfortable with\nmetrics and dashboards\n- MBA preferred")
    want, tags = watch.looking_for(desc)
    assert want.startswith("0-2 years in product or analytics roles; Strong SQL and Excel skills")
    assert "metrics and dashboards" in want
    assert {"SQL", "Excel", "MBA", "Fintech"} <= set(tags)


def test_short_location():
    assert watch.short_location("Bengaluru, Karnataka, India") == "Bengaluru"
