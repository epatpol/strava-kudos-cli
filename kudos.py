#!/usr/bin/env python3
"""
Strava Kudos CLI — give kudos to a specific friend's activities via Playwright.

Usage:
    python kudos.py https://www.strava.com/athletes/12345 --months 3
    python kudos.py https://www.strava.com/athletes/12345 --since 2026-01-01 --stop-on-kudosed
    python kudos.py https://www.strava.com/athletes/12345 --dry-run --headed
"""

import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import click
from dateutil.parser import parse as parse_date
from dateutil.relativedelta import relativedelta

try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright
except ImportError:
    print("Playwright not installed. Run:\n  pip install playwright\n  playwright install chromium")
    sys.exit(1)

# ── Constants ────────────────────────────────────────────────────────────────

STRAVA_LOGIN_URL = "https://www.strava.com/login"
BROWSER_PROFILE = Path.home() / ".strava-kudos-browser"  # persists login between runs

SEL_FEED_ENTRY = '[data-testid="web-feed-entry"]'
SEL_UNFILLED_KUDOS = '[data-testid="unfilled_kudos"]'
SEL_FILLED_KUDOS = '[data-testid="filled_kudos"]'
SEL_MONTH_LABEL = "#interval-value"         # "Activities for May 2026"
SEL_ACTIVITY_DATE = 'time[data-testid="date_at_time"]'

# ── Helpers ──────────────────────────────────────────────────────────────────

def extract_athlete_id(url: str) -> str:
    m = re.search(r"/athletes/(\d+)", url)
    if not m:
        print(f"Invalid friend URL: {url}")
        print("Expected: https://www.strava.com/athletes/12345")
        sys.exit(1)
    return m.group(1)


def compute_cutoff(months: int, since_str: str | None) -> datetime:
    if since_str:
        d = parse_date(since_str)
    else:
        d = datetime.now() - relativedelta(months=months)
    return d.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def month_url(athlete_id: str, target_month: datetime) -> str:
    """Direct URL to a specific month on an athlete's profile."""
    yyyymm = target_month.strftime("%Y%m")
    now = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    months_back = (now.year - target_month.year) * 12 + (now.month - target_month.month)
    year_offset = max(0, months_back // 12)
    return (
        f"https://www.strava.com/athletes/{athlete_id}"
        f"?num_entries=900"
        f"#interval_type?chart_type=miles&interval_type=month&interval={yyyymm}&year_offset={year_offset}"
    )


def parse_activity_date(entry) -> datetime | None:
    """Parse date from Strava's <time data-testid="date_at_time"> text."""
    time_el = entry.locator(SEL_ACTIVITY_DATE).first
    if time_el.count() == 0:
        return None
    text = time_el.inner_text().strip()
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        if text.lower().startswith("today"):
            return today
        if text.lower().startswith("yesterday"):
            return today - timedelta(days=1)
        # "May 29, 2026 at 6:06 AM" — strip the "at" part for cleaner parse
        cleaned = re.sub(r"\bat\b", "", text).strip()
        return parse_date(cleaned)
    except Exception:
        return None


def activity_title(entry) -> str:
    try:
        link = entry.locator('[data-testid="activity_name"]').first
        if link.count():
            return link.inner_text().strip()[:70]
    except Exception:
        pass
    return "(unknown)"


# ── Login ────────────────────────────────────────────────────────────────────

def ensure_logged_in(page) -> None:
    """Open Strava; if not logged in, wait for the user to complete login manually in the browser."""
    page.goto("https://www.strava.com/dashboard")
    page.wait_for_load_state("networkidle")

    if "/login" not in page.url:
        print("Already logged in.")
        return

    print("Login required. Complete it in the browser window:")
    print("  1. Enter your email and click Log In")
    print("  2. Enter the OTP code from your email")
    print("Waiting up to 3 minutes...")
    try:
        page.wait_for_url(lambda url: "/login" not in url, timeout=180000)
    except PlaywrightTimeout:
        print("Login timed out.")
        sys.exit(1)

    print("Logged in. Session saved — future runs will skip this step.")


# ── Per-month processing ─────────────────────────────────────────────────────

def process_month(page, stop_on_kudosed: bool, dry_run: bool, delay: float) -> tuple[int, bool]:
    """
    Process all visible activity entries on the current month page.
    Returns (kudos_given, should_stop_entirely).
    """
    # Wait for the feed to render
    try:
        page.wait_for_selector(SEL_FEED_ENTRY, timeout=8000)
    except PlaywrightTimeout:
        print("  (no activities found on this page)")
        return 0, False

    entries = page.locator(SEL_FEED_ENTRY).all()
    kudosed = 0

    for entry in entries:
        date = parse_activity_date(entry)
        title = activity_title(entry)
        date_str = date.strftime("%Y-%m-%d") if date else "?"

        already_kudosed = entry.locator(SEL_FILLED_KUDOS).count() > 0
        if already_kudosed:
            print(f"  [✓ already] {title} ({date_str})")
            if stop_on_kudosed:
                print("--stop-on-kudosed triggered. Stopping.")
                return kudosed, True
            continue

        unfilled = entry.locator(SEL_UNFILLED_KUDOS)
        if unfilled.count() == 0:
            continue  # own activity, group post, etc.

        if dry_run:
            print(f"  [→ would kudos] {title} ({date_str})")
            kudosed += 1
        else:
            try:
                unfilled.first.click()
                kudosed += 1
                print(f"  Kudosed:  {title} ({date_str})")
                time.sleep(delay)
            except Exception as e:
                print(f"  Failed:   {title} — {e}")

    return kudosed, False


# ── CLI ───────────────────────────────────────────────────────────────────────

@click.command()
@click.argument("friend_url")
@click.option("--months", default=1, show_default=True, type=int, help="How many months back to kudos")
@click.option("--since", "since_str", default=None, metavar="DATE", help="Cutoff date e.g. 2026-01-01 (overrides --months)")
@click.option("--stop-on-kudosed", is_flag=True, default=False, help="Stop at first already-kudos'd activity")
@click.option("--dry-run", is_flag=True, default=False, help="Show what would be kudosed without clicking")
@click.option("--delay", default=0.8, show_default=True, type=float, help="Seconds between kudos clicks")
@click.option("--headed/--headless", default=True, show_default=True, help="Show browser window")
def main(friend_url, months, since_str, stop_on_kudosed, dry_run, delay, headed):
    """Give kudos to a Strava friend's activities.

    FRIEND_URL: e.g. https://www.strava.com/athletes/12345
    """
    athlete_id = extract_athlete_id(friend_url)

    cutoff = compute_cutoff(months, since_str)
    print(f"Kudos range: back to {cutoff.strftime('%B %Y')}")
    if dry_run:
        print("[DRY RUN — nothing will be clicked]")

    # Build list of months to process (newest first)
    now = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    target_months = []
    m = now
    while m >= cutoff:
        target_months.append(m)
        m -= relativedelta(months=1)

    total_kudosed = 0

    with sync_playwright() as p:
        # Persistent context keeps cookies/session between runs — OTP only needed once
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(BROWSER_PROFILE),
            headless=not headed,
        )
        page = context.new_page()

        try:
            ensure_logged_in(page)

            for target_month in target_months:
                url = month_url(athlete_id, target_month)
                label = target_month.strftime("%B %Y")
                print(f"\n--- {label} ---")

                # Navigate via blank to force a full SPA reload (hash-only changes are ignored)
                page.goto("about:blank")
                page.goto(url)
                page.wait_for_load_state("networkidle")

                given, stop = process_month(page, stop_on_kudosed, dry_run, delay)
                total_kudosed += given

                if stop:
                    break

        finally:
            context.close()

    print(f"\nTotal kudosed: {total_kudosed}")


if __name__ == "__main__":
    main()
