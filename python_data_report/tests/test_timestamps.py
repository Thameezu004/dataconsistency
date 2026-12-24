from datetime import date, datetime, timezone

import pytest

from conftest import at, frame, parse
from src import date_filter
from src.timestamp_analyzer import date_of, fmt_dur, naive_in, span


def test_utc_to_ist_offset_is_plus_0530():
    ts = datetime(2026, 11, 3, 10, 0, 0, tzinfo=timezone.utc)
    assert naive_in(ts, 330) == datetime(2026, 11, 3, 15, 30, 0)
    assert naive_in(ts, 0) == datetime(2026, 11, 3, 10, 0, 0)


def test_date_depends_on_timezone_near_midnight():
    ts = datetime(2026, 11, 3, 19, 0, 0, tzinfo=timezone.utc)      # 00:30 IST next day
    assert date_of(ts, 0) == date(2026, 11, 3)
    assert date_of(ts, 330) == date(2026, 11, 4)


def test_first_last_and_duration():
    pk = parse([frame(at(100), fno=2), frame(at(0), fno=1), frame(at(3700), fno=3)])
    sp = span(pk)
    assert sp["first"] == pk[1].ts_utc and sp["last"] == pk[2].ts_utc and sp["duration_s"] == 3700
    assert fmt_dur(3700) == "01h 01m 40s"
    assert span([])["duration_s"] is None


def test_date_filter_range_and_validation():
    pk = parse([frame(datetime(2026, 11, d, 6, 0, 0), fno=d) for d in (1, 2, 3, 4)])
    f, t = date_filter.build_range(None, "2026-11-02", "2026-11-03")
    assert date_filter.apply_filter(pk, 330, f, t) == 2
    assert [p.filtered for p in pk] == [True, False, False, True]
    f, t = date_filter.build_range("2026-11-04")
    assert (f, t) == (date(2026, 11, 4), date(2026, 11, 4))
    with pytest.raises(ValueError):
        date_filter.build_range("2026-11-04", "2026-11-01", None)
    with pytest.raises(ValueError):
        date_filter.parse_date("not-a-date")
