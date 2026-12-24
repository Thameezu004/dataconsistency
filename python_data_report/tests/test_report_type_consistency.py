"""Single-date, date-range and All-Dates reports must use the same timestamp-based interval logic: every interval is found from the packet timestamps,
listed separately and in order; the date filter only decides which packets are looked at."""
import copy
from datetime import date, timedelta

import pytest
from openpyxl import load_workbook

from conftest import BASE, CFG, T0
from src.analysis import run_analysis
from src.excel_report_generator import ReportBuilder
from test_operating_intervals import ACTIVE, NORMAL, STANDBY, pvt

NAME = {ACTIVE: "Active", NORMAL: "Normal", STANDBY: "Standby"}
IST = timedelta(hours=5, minutes=30)
PATTERN = [ACTIVE] * 3 + [NORMAL] * 5 + [ACTIVE] * 2 + [STANDBY] * 2 + [NORMAL] * 4          # state changes several times a day


def make(tmp_path):
    """one packet per hour for 4 days; state follows PATTERN -> truth known"""
    truth = []
    for i in range(96):
        truth.append((T0 + timedelta(hours=i), PATTERN[i % len(PATTERN)]))
    d = tmp_path / "in"
    d.mkdir()
    (d / "ip1_data.txt").write_text("\n".join(pvt("AIS140", t, st, fno=i + 1) for i, (t, st) in enumerate(truth)), encoding="utf-8")
    return d, truth


def oracle(truth, d_from=None, d_to=None):
    rows = [(t, s) for t, s in truth if (d_from is None or (t + IST).date() >= d_from) and (d_to is None or (t + IST).date() <= d_to)]
    out = []
    for t, s in rows:
        if out and out[-1][0] == NAME[s]:
            out[-1][2] = t
        else:
            out.append([NAME[s], t, t])
    return [(s, a, b) for s, a, b in out]


def segments(res):
    o = res["datasets"][0]["operating"][0]
    return [(s["state"], s["start"].replace(tzinfo=None), s["end"].replace(tzinfo=None)) for s in o["segments"]]


CASES = [("all dates", None, None), ("single date", date(2026, 11, 4), date(2026, 11, 4)), ("date range", date(2026, 11, 4), date(2026, 11, 5)),
         ("open ended from", date(2026, 11, 5), None)]


@pytest.mark.parametrize("name,d_from,d_to", CASES)
def test_every_report_type_lists_every_timestamp_interval_separately(tmp_path, name, d_from, d_to):
    d, truth = make(tmp_path)
    res = run_analysis(copy.deepcopy(CFG), BASE, d_from, d_to, input_dir=str(d))
    got, want = segments(res), oracle(truth, d_from, d_to)
    assert got == want, name
    assert len(got) > 3 and [g[1] for g in got] == sorted(g[1] for g in got)           # several separate intervals, chronological
    assert all(a != b for (_, a, _), (_, b, _) in zip(got, got[1:]))
    # excel rows: one detailed record per interval, duration = last - first timestamp
    out = tmp_path / "r.xlsx"
    ReportBuilder(res, copy.deepcopy(CFG)).build(str(out))
    ws = load_workbook(out)["Overall Summary"]
    hdr = next(r for r in ws.iter_rows() if r[0].value == "IP" and r[3].value == "Interval No.")
    names = [c.value for c in hdr]
    rows = []
    for r in ws.iter_rows(min_row=hdr[0].row + 1):
        if r[0].value and str(r[0].value).startswith("RESULT"):
            break
        if r[0].value:
            rows.append({n: c.value for n, c in zip(names, r)})
    assert [(r["Operating Interval"], r["Started (UTC)"]) for r in rows] == [(s, a) for s, a, _ in got]
    assert [r["Ended (UTC)"] for r in rows] == [b for _, _, b in got]
    assert [r["Interval No."] for r in rows] == list(range(1, len(got) + 1))


def test_interval_inside_the_range_is_identical_to_all_dates(tmp_path):
    d, truth = make(tmp_path)
    allr = set(segments(run_analysis(copy.deepcopy(CFG), BASE, input_dir=str(d))))
    rng = segments(run_analysis(copy.deepcopy(CFG), BASE, date(2026, 11, 4), date(2026, 11, 5), input_dir=str(d)))
    assert len(rng) > 2 and all(s in allr for s in rng[1:-1])                  # only the two edge intervals can be clipped by the date filter
