"""Turn gateway timestamps and schedules into the short labels the cockpit shows."""

from __future__ import annotations

from datetime import UTC, datetime

from hachi.core.display import EMPTY_VALUE


def _humanize_last_used(iso_date: str | None) -> str:
    """Return a human-readable relative date string or 'never'."""
    if not iso_date:
        return "never"
    try:
        d = datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
        now = datetime.now(tz=UTC)
        diff_days = (now - d).days
        if diff_days == 0:
            return "today"
        if diff_days == 1:
            return "yesterday"
        if diff_days < 7:
            return f"{diff_days}d ago"
        if diff_days < 30:
            return f"{diff_days // 7}w ago"
        if diff_days < 365:
            return f"{diff_days // 30}mo ago"
        return f"{diff_days // 365}y ago"
    except Exception:
        return "never"


def _is_stale(iso_date: str | None) -> bool:
    """True when last_used is None or more than 30 days ago."""
    if not iso_date:
        return True
    try:
        d = datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
        now = datetime.now(tz=UTC)
        return (now - d).total_seconds() > 30 * 24 * 3600
    except Exception:
        return True


def _humanize_schedule(kind: str, cron: str | None, interval_seconds: float | None) -> str:
    if kind == "cron" and cron:
        parts = cron.split()
        if len(parts) >= 5:
            mn, hr, dom, month, dow = parts[:5]
            if dom == "*" and month == "*":
                if dow == "*":
                    day_str = "every day"
                elif dow in ("1-5", "1,2,3,4,5"):
                    day_str = "weekdays"
                else:
                    day_str = f"day {dow}"
                time_str = f" at {hr.zfill(2)}:{mn.zfill(2)}" if hr != "*" and mn != "*" else ""
                return f"{day_str}{time_str}"
        return cron
    if kind == "interval" and interval_seconds is not None:
        secs = int(interval_seconds)
        if secs < 60:
            return f"every {secs}s"
        if secs < 3600:
            return f"every {round(secs / 60)}m"
        if secs < 86400:
            return f"every {round(secs / 3600)}h"
        return f"every {round(secs / 86400)}d"
    return "scheduled"


def _humanize_next_run(next_run: str | None) -> str:
    if not next_run:
        return EMPTY_VALUE
    try:
        d = datetime.fromisoformat(next_run.replace("Z", "+00:00"))
        now = datetime.now(tz=UTC)
        diff_s = (d - now).total_seconds()
        if diff_s < 0:
            return "overdue"
        if diff_s < 60:
            return "< 1 min"
        if diff_s < 3600:
            return f"in {round(diff_s / 60)} min"
        if diff_s < 86400:
            return f"in {round(diff_s / 3600)}h"
        return d.strftime("%a %H:%M")
    except Exception:
        return next_run


def _format_ts(iso_ts: str | None) -> str:
    if not iso_ts:
        return EMPTY_VALUE
    try:
        d = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        return d.strftime("%H:%M:%S")
    except Exception:
        return iso_ts or EMPTY_VALUE
