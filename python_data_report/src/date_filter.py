"""Date / range filtering on the packets' own timestamps, in a chosen timezone."""
from datetime import date, datetime

from .timestamp_analyzer import date_of


def parse_date(text):
    for f in ("%Y-%m-%d", "%d-%m-%Y", "%d%m%Y"):
        try:
            return datetime.strptime(text, f).date()
        except ValueError:
            pass
    raise ValueError(f"invalid date '{text}' - use YYYY-MM-DD")


def build_range(date_arg=None, from_arg=None, to_arg=None):
    """-> (from_date|None, to_date|None); inclusive on both ends."""
    if date_arg and (from_arg or to_arg):
        raise ValueError("use either --date or --from/--to, not both")
    if date_arg:
        d = parse_date(date_arg)
        return d, d
    f, t = (parse_date(from_arg) if from_arg else None), (parse_date(to_arg) if to_arg else None)
    if f and t and f > t:
        raise ValueError("--from is after --to")
    return f, t


def apply_filter(packets, tz_minutes, d_from, d_to):
    """Flag packets outside the range (Packet.filtered). Returns how many usable packets were removed."""
    if not d_from and not d_to:
        return 0
    removed = 0
    for p in packets:
        if p.status == "valid" and p.role == "packet" and p.ts_utc and not p.bad_time:
            d = date_of(p.ts_utc, tz_minutes)
            if (d_from and d < d_from) or (d_to and d > d_to):
                p.filtered = True
                removed += 1
    return removed


def describe(d_from, d_to):
    if not d_from and not d_to:
        return "All available dates"
    if d_from == d_to:
        return d_from.isoformat()
    return f"{d_from.isoformat() if d_from else 'start'}  to  {d_to.isoformat() if d_to else 'end'}"
