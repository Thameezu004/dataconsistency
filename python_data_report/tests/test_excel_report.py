import json
import os
import shutil
import subprocess
import sys

from openpyxl import load_workbook

from conftest import BASE, CFG, at, frame, hel
from src.analysis import run_analysis
from src.excel_report_generator import ReportBuilder

SHEETS = ["Overall Summary", "Notes", "Daily Summary", "Live Packet Analysis", "History Packet Analysis", "Alert Analysis",
          "Packet Interval Analysis", "Packet Loss Analysis", "Raw Data Details"]


def make_input(tmp_path):
    d = tmp_path / "in"
    d.mkdir()
    times = [t for t in range(0, 400, 20) if t not in (100, 120, 140)]
    fr = [hel()] + [frame(at(t), fno=4 * (i + 1)) for i, t in enumerate(times)]
    fr += [frame(at(105), "IN", 7, "L", fno=300), frame(at(110), "NR", 2, "H", fno=301), frame(at(0), fno=4), frame(at(0), fno=4)[:50]]
    (d / "cap.txt").write_text("\n".join(fr), encoding="utf-8")
    (d / "ignore.bin").write_bytes(b"x")
    return str(d)


def test_workbook_has_all_sheets_and_correct_numbers(tmp_path):
    res = run_analysis(CFG, BASE, input_dir=make_input(tmp_path))
    out = tmp_path / "r.xlsx"
    ReportBuilder(res, CFG).build(str(out), details=True)
    wb = load_workbook(out)
    assert wb.sheetnames == SHEETS
    assert all(not ws._charts for ws in wb)                               # no graphics anywhere
    ws = wb["Overall Summary"]
    rows = {r[0].value: r[1].value for r in ws.iter_rows(min_row=1, max_row=40) if r[0].value}
    assert rows["Expected packets"] == 20 and rows["Missing packets"] == 1 and rows["Received packets"] == 19
    assert rows["Packet loss %"] == 5.0 and rows["Data consistency % received"] == 95.0
    assert rows["Total packets received"] == 19 and rows["Live packets (L)"] == 18 and rows["History packets (H)"] == 1
    assert rows["Alert packets (all)"] == 1 and rows["Live alert packets"] == 1
    types = {(r[0].value, r[1].value): r for r in ws.iter_rows(min_row=30, max_row=60) if r[0].value}
    assert types[("IN", "07")][2].value == "Ignition ON" and types[("IN", "07")][3].value == "ALERT"
    assert types[("NR", "02")][2].value == "History"
    assert [r[0].value for r in ws.iter_rows(min_row=1, max_row=70) if r[0].value and str(r[0].value).startswith("TOTAL")] == ["TOTAL alert packets", "TOTAL all packets"]
    raw = wb["Raw Data Details"]
    statuses = [raw.cell(r, 5).value for r in range(4, raw.max_row + 1)]
    assert "invalid" in statuses and "settings" in statuses            # nothing silently discarded
    assert raw.freeze_panes and raw.auto_filter.ref
    assert wb["Alert Analysis"]["C5"].value == "Ignition ON"


def test_empty_date_selection_still_writes_report(tmp_path):
    from datetime import date
    res = run_analysis(CFG, BASE, d_from=date(2030, 1, 1), d_to=date(2030, 1, 1), input_dir=make_input(tmp_path))
    out = tmp_path / "e.xlsx"
    ReportBuilder(res, CFG).build(str(out))
    assert load_workbook(out).sheetnames == ["Overall Summary"]


def test_cli_run_and_error_paths(tmp_path):
    inp = make_input(tmp_path)
    out = tmp_path / "out"
    cmd = [sys.executable, os.path.join(BASE, "main.py")]
    r = subprocess.run(cmd + ["start", "--input", inp, "--output", str(out), "--date", "2026-11-03"], capture_output=True, text=True)
    assert r.returncode == 0 and "Report saved:" in r.stdout and any(f.endswith(".xlsx") for f in os.listdir(out))
    r = subprocess.run(cmd + ["run", "--input", str(tmp_path / "nope")], capture_output=True, text=True)
    assert r.returncode == 2 and "ERROR" in r.stdout
    r = subprocess.run(cmd + ["run", "--input", inp, "--date", "garbage"], capture_output=True, text=True)
    assert r.returncode == 2
