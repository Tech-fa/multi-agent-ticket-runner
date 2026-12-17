"""Token budgets: the most tokens a user wants their own agents to spend per day, week or month.

The budget is soft. Nothing is stopped mid-run: `trun work` checks GET /api/me/budget before it asks for a job
and waits for the reset when the budget is reached, and next_job refuses implement, review and draft jobs (merge
jobs use no tokens and stay allowed). A job already running always finishes, so the total can go past the limit.

Only the user sets their own budget. The admin can read anyone's status, never change it.

`used` is the "total tokens" of the /usage dashboard (input + output + cache read + cache write) over every
job_runs row of the user (every machine, every project, measured or self-reported, open runs with their last
heartbeat's totals) whose started_at falls in the current period. Periods are calendar periods in the user's
timezone: a day from 00:00, a week from Monday 00:00, a month from the 1st at 00:00.

Date math is done here in Python; the SQL only compares ISO stamps (2026-12-16T10:00:00+00:00) as text.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from ..db import fetch_one, transaction
from ..php import to_int

PERIODS = ("day", "week", "month")
MAX_TOKENS_LIMIT = 10**12
DEFAULT_PERIOD = "week"
DEFAULT_TIMEZONE = "UTC"
PERIOD_WORDS = {"day": "today", "week": "this week", "month": "this month"}
BLOCKED_KINDS = ("implement", "review", "draft")  # merge jobs use no tokens


def _utc(now: datetime | None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _stamp(moment: datetime) -> str:
    """The app's ISO form, in UTC: 2026-12-16T10:00:00+00:00 (the form job_runs.started_at is stored in)."""
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat()


@lru_cache(maxsize=1)
def _zone_names() -> frozenset[str]:
    return frozenset(available_timezones()) | {"UTC"}


def valid_timezone(name: Any) -> bool:
    if not isinstance(name, str) or not name or len(name) > 64:
        return False
    if name not in _zone_names():
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def _local_midnight(day: date, tz: ZoneInfo) -> datetime:
    """00:00 of that day in tz. Where midnight does not exist (a DST jump at 00:00), the first moment after it."""
    return datetime(day.year, day.month, day.day, tzinfo=tz)


def period_window(period: str, tz: str, now: datetime | None = None) -> tuple[str, str]:
    """(start, end) of the calendar period containing now, in the timezone tz, as UTC ISO stamps.
    start is inclusive, end exclusive (the reset moment). Weeks start on Monday."""
    if period not in PERIODS:
        raise ValueError("period must be day, week or month.")
    zone = _zone(tz)
    today = _utc(now).astimezone(zone).date()
    if period == "day":
        first, after = today, today + timedelta(days=1)
    elif period == "week":
        first = today - timedelta(days=today.weekday())
        after = first + timedelta(days=7)
    else:
        first = today.replace(day=1)
        after = date(first.year + 1, 1, 1) if first.month == 12 else date(first.year, first.month + 1, 1)
    return _stamp(_local_midnight(first, zone)), _stamp(_local_midnight(after, zone))


# --- reading and setting ------------------------------------------------------------------------------------------

def get_budget(db: sqlite3.Connection, user_id: int) -> dict:
    """{max_tokens: int|None, period, timezone}. A user who never set one has no limit."""
    row = fetch_one(db, "SELECT max_tokens, period, timezone FROM user_budgets WHERE user_id = :u", {"u": int(user_id)})
    if row is None:
        return {"max_tokens": None, "period": DEFAULT_PERIOD, "timezone": DEFAULT_TIMEZONE}
    period = str(row.get("period") or DEFAULT_PERIOD)
    tz = str(row.get("timezone") or DEFAULT_TIMEZONE)
    return {"max_tokens": None if row.get("max_tokens") is None else to_int(row["max_tokens"]),
            "period": period if period in PERIODS else DEFAULT_PERIOD,
            "timezone": tz if valid_timezone(tz) else DEFAULT_TIMEZONE}


def clean_budget(max_tokens: Any, period: Any, tz: Any) -> dict:
    """The values to store. Raises ValueError with a message for the person."""
    if max_tokens is not None:
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 0 < max_tokens <= MAX_TOKENS_LIMIT:
            raise ValueError("max_tokens must be a whole number of tokens from 1 to 1,000,000,000,000, or null for no limit.")
    if period not in PERIODS:
        raise ValueError("period must be day, week or month.")
    if not valid_timezone(tz):
        raise ValueError("timezone must be an IANA timezone name, like Europe/Berlin or UTC.")
    return {"max_tokens": max_tokens, "period": period, "timezone": tz}


def set_budget(db: sqlite3.Connection, user_id: int, max_tokens: Any, period: Any, tz: Any,
               now: datetime | None = None) -> dict:
    """Store the user's own budget (max_tokens None removes the limit) and return its status."""
    clean = clean_budget(max_tokens, period, tz)
    params = {**clean, "u": int(user_id), "now": _stamp(_utc(now))}
    with transaction(db):
        updated = db.execute("""UPDATE user_budgets SET max_tokens = :max_tokens, period = :period,
                                timezone = :timezone, updated_at = :now WHERE user_id = :u""", params).rowcount
        if not updated:
            db.execute("""INSERT INTO user_budgets (user_id, max_tokens, period, timezone, updated_at)
                          VALUES (:u, :max_tokens, :period, :timezone, :now)""", params)
    return budget_status(db, user_id, now)


# --- status -------------------------------------------------------------------------------------------------------

def human_tokens(n: int) -> str:
    """2100000 -> 2.1M, 500000 -> 500k, 1500 -> 1.5k, 900 -> 900."""
    n = int(n)
    for size, suffix in ((10**12, "T"), (10**9, "B"), (10**6, "M")):
        if abs(n) >= size:
            return f"{n / size:.1f}{suffix}"
    if abs(n) >= 10_000:
        return f"{n / 1000:.0f}k"
    if abs(n) >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


def _reset_words(period: str, local: datetime, tz: str) -> str:
    """Mon 00:00 Europe/Berlin (day, week) or Fri 1 Jan 00:00 Europe/Berlin (month)."""
    when = local.strftime("%a %H:%M") if period != "month" else f"{local:%a} {local.day} {local:%b %H:%M}"
    return f"{when} {tz}"


def used_tokens(db: sqlite3.Connection, user_id: int, start: str, end: str) -> dict:
    row = fetch_one(db, """SELECT COALESCE(SUM(input_tokens), 0) AS input, COALESCE(SUM(output_tokens), 0) AS output,
                              COALESCE(SUM(cache_read_tokens), 0) AS cache_read,
                              COALESCE(SUM(cache_write_tokens), 0) AS cache_write, COUNT(*) AS runs
                           FROM job_runs WHERE user_id = :u AND started_at >= :lo AND started_at < :hi""",
                    {"u": int(user_id), "lo": start, "hi": end}) or {}
    return {k: to_int(row.get(k) or 0) for k in ("input", "output", "cache_read", "cache_write", "runs")}


def budget_status(db: sqlite3.Connection, user_id: int, now: datetime | None = None) -> dict:
    """The user's budget and what the current period has used. exceeded is used >= max_tokens; with no budget,
    max_tokens and remaining are null and exceeded is false."""
    budget = get_budget(db, user_id)
    period, tz, limit = budget["period"], budget["timezone"], budget["max_tokens"]
    start, end = period_window(period, tz, now)
    sums = used_tokens(db, user_id, start, end)
    breakdown = {k: sums[k] for k in ("input", "output", "cache_read", "cache_write")}
    used = sum(breakdown.values())
    exceeded = limit is not None and used >= limit
    local_reset = datetime.fromisoformat(end).astimezone(_zone(tz))
    summary = (f"{human_tokens(used)} of {human_tokens(limit)} {PERIOD_WORDS[period]}; "
               f"resets {_reset_words(period, local_reset, tz)}") if limit is not None else (
               f"{human_tokens(used)} {PERIOD_WORDS[period]}; no limit")
    return {
        "max_tokens": limit, "period": period, "timezone": tz,
        "window_start": start, "resets_at": end, "resets_at_local": local_reset.isoformat(),
        "used": used, "remaining": None if limit is None else max(0, limit - used), "exceeded": exceeded,
        "runs": sums["runs"], "breakdown": breakdown, "summary": summary,
    }


def budget_message(status: dict) -> str:
    """What trun prints and the jobs API answers when the budget is reached."""
    return "Token budget reached: " + str(status.get("summary") or "")
