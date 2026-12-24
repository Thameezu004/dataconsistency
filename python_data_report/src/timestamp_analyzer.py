"""Timestamp helpers: UTC / IST conversion, first / last packet, duration."""
from datetime import datetime, timedelta, timezone

NA = "N/A"


def tz_obj(minutes):
    return timezone(timedelta(minutes=minutes))


def naive_in(ts, minutes):
    """tz-aware datetime -> naive datetime in the requested offset (for Excel cells)."""
    return ts.astimezone(tz_obj(minutes)).replace(tzinfo=None) if ts else None


def fmt_dur(seconds):
    if seconds is None:
        return NA
    s = int(round(seconds))
    return f"{s // 86400}d {s % 86400 // 3600:02d}h {s % 3600 // 60:02d}m {s % 60:02d}s" if s >= 86400 else f"{s // 3600:02d}h {s % 3600 // 60:02d}m {s % 60:02d}s"


def span(packets):
    """First / last generation timestamp and duration of the given packets (None when there are none)."""
    ts = sorted(p.ts_utc for p in packets if p.ts_utc)
    if not ts:
        return {"first": None, "last": None, "duration_s": None}
    return {"first": ts[0], "last": ts[-1], "duration_s": (ts[-1] - ts[0]).total_seconds()}


def date_of(ts, minutes):
    return ts.astimezone(tz_obj(minutes)).date()
