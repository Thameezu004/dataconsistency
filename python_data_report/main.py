"""Data Consistency Report generator.

    python main.py run                          report for every date found
    python main.py run --date 2026-11-03        one date
    python main.py run --from 2026-11-01 --to 2026-11-03
    python main.py start                        same as run
"""
import argparse
import json
import os
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from src import date_filter, report_naming  # noqa: E402
from src.analysis import run_analysis  # noqa: E402
from src.excel_report_generator import ReportBuilder  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(prog="main.py", description="Generate an Excel data consistency report from raw device data files.")
    ap.add_argument("command", choices=["run", "start"], help="run / start: analyse the input folder and write the Excel report")
    ap.add_argument("--date", help="only this date, YYYY-MM-DD (date taken in --tz, default from config.json)")
    ap.add_argument("--from", dest="date_from", help="range start, YYYY-MM-DD (inclusive)")
    ap.add_argument("--to", dest="date_to", help="range end, YYYY-MM-DD (inclusive)")
    ap.add_argument("--tz", help="timezone used to assign packets to dates: IST or UTC (default: config.json date_timezone)")
    ap.add_argument("--merge", action="store_true", help="merge all input files into ONE dataset (default: each file separately, see config.json dataset_mode)")
    ap.add_argument("--input", help="input folder (default: config.json input_dir)")
    ap.add_argument("--output", help="output folder (default: config.json output_dir)")
    ap.add_argument("--details", action="store_true", help="also write the detail sheets (daily, live, history, alerts, intervals, loss, raw data)")
    ap.add_argument("--config", default=os.path.join(BASE, "config.json"))
    a = ap.parse_args(argv)

    try:
        with open(a.config, encoding="utf-8") as f:
            cfg = json.load(f)
        d_from, d_to = date_filter.build_range(a.date, a.date_from, a.date_to)
        print("Reading and analysing raw files ...", flush=True)
        res = run_analysis(cfg, BASE, d_from, d_to, merge=True if a.merge else None, tz_name=a.tz, input_dir=a.input)
    except (FileNotFoundError, ValueError, KeyError, json.JSONDecodeError) as e:
        print(f"ERROR: {e}")
        return 2

    out_dir = a.output or os.path.join(BASE, cfg["output_dir"])
    os.makedirs(out_dir, exist_ok=True)
    tag = "AllDates" if not (d_from or d_to) else (d_from.isoformat() if d_from == d_to else f"{d_from or 'start'}_to_{d_to or 'end'}")
    path = os.path.join(out_dir, report_naming.file_name(cfg, res["datasets"], tag, f"{datetime.now():%Y%m%d_%H%M%S}"))
    print("Writing Excel workbook (large files can take a few minutes) ...", flush=True)
    ReportBuilder(res, cfg).build(path, details=True if a.details else None)

    sc = report_naming.scenario(res["datasets"])
    print("Devices: " + {"single_device": "one device IMEI " + ", ".join(report_naming.distinct_imeis(res["datasets"])) if sc == "single_device" else "", "multiple_devices": "MULTIPLE devices (" + ", ".join(report_naming.distinct_imeis(res["datasets"])) + ")", "no_imei": "no IMEI found in the raw data"}[sc])
    print(f"Period: {res['meta']['date_range']}   (dates in {res['meta']['date_tz']})")
    for d in res["datasets"]:
        c, p, lo = d["overall"]["counts"], d["processing"], d["overall"]["loss"]
        pct = lambda v: "N/A" if v == "N/A" else f"{v * 100:.2f}%"
        loss = f"{pct(lo['loss'])} (net after history/alert cover {pct(lo['net_loss'])}; frame-counter {pct(d['overall']['frame']['loss'])})"
        print(f"  {d['name']}: records {p['total_records']}, parsed {p['parsed']}, invalid {p['invalid']}, duplicates {p['duplicates']} | "
              f"live {c['live']}, history {c['history']}, alerts {c['alert']} | expected {lo['expected']}, missing {lo['missing'] if lo['expected'] != 'N/A' else 'N/A'}, "
              f"loss {loss} | {d['status']}")
    if all(d["overall"]["counts"]["received"] == 0 for d in res["datasets"]):
        print("WARNING: no packets matched (check the date filter / file format).")
    print(f"\nReport saved: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
