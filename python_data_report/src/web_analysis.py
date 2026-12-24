"""Run the existing report engine and expose its summary to the local dashboard."""
import json
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from . import date_filter, report_naming
from .analysis import run_analysis
from .excel_report_generator import ReportBuilder
from .operating_intervals import ip_label
from .timestamp_analyzer import NA, tz_obj


def _metrics(row, zone):
    """Keep aggregate values only. Unknown measurements must stay distinct from zero."""
    result = {}
    for key, value in row.items():
        if key == "gaps":
            continue
        if isinstance(value, datetime):
            value = value.astimezone(zone).isoformat()
        result[key] = None if value == NA else value
    return result


def _packet_counts(packets, meta, zone):
    # Hourly categories are exclusive. The workbook's packet type table instead
    # groups by each packet's L/H flag, including flags carried by alert packets.
    hourly = defaultdict(Counter)
    types = {}
    flags = meta["classification"]
    for packet in packets:
        if not packet.bad_time:
            hour = packet.ts_utc.astimezone(zone).replace(minute=0, second=0, microsecond=0)
            hourly[hour][packet.category] += 1
        key = (packet.packet_type, packet.alert_id)
        if key not in types:
            description = packet.alert_name or meta["packet_id_names"].get(str(packet.alert_id))
            types[key] = {
                "type": packet.packet_type, "id": packet.alert_id, "description": description,
                "kind": packet.kind, "live": 0, "history": 0,
            }
        if packet.live_history in flags["live_values"]:
            types[key]["live"] += 1
        elif packet.live_history in flags["history_values"]:
            types[key]["history"] += 1
    hours = [
        {"start": hour.isoformat(), "live": counts["live"], "history": counts["history"],
         "alert": counts["alert"], "unclassified": counts["unclassified"]}
        for hour, counts in sorted(hourly.items())
    ]
    return hours, list(types.values())


def _dataset_summary(dataset, meta, zone):
    overall = dataset["overall"]
    sources = dataset["operating"]
    protocols = sorted({source["protocol"] for source in sources})
    hourly, types = _packet_counts(overall["unique_packets"], meta, zone)
    loss = _metrics(overall["loss"], zone)
    if loss["expected"] is None:
        loss["missing"] = loss["unrecovered"] = None
    return {
        "name": dataset["name"],
        "ip": sources[0]["ip"] if len(sources) == 1 else ip_label(dataset["name"]),
        "protocol": ", ".join(protocols) or None,
        "imeis": dataset["imeis"],
        "status": dataset["status"],
        "status_reasons": dataset["status_reasons"],
        "warnings": dataset["warnings"],
        **_metrics(overall["span"], zone),
        "counts": overall["counts"],
        "processing": {k: v for k, v in dataset["processing"].items() if k != "reasons"},
        "loss": loss,
        "frame": _metrics(overall["frame"], zone),
        "segments": [
            {"source": source["source"], **_metrics(segment, zone)}
            for source in sources for segment in source["segments"]
        ],
        "hourly": hourly,
        "types": types,
    }


def summarize(res):
    meta = res["meta"]
    zone = tz_obj(meta["tz_minutes"])
    return {
        "files": meta["files"],
        "imeis": report_naming.distinct_imeis(res["datasets"]),
        "date_range": meta["date_range"],
        "date_from": meta["d_from"].isoformat() if meta["d_from"] else None,
        "date_to": meta["d_to"].isoformat() if meta["d_to"] else None,
        "timezone": meta["date_tz"],
        "merged": meta["merged"],
        "datasets": [_dataset_summary(dataset, meta, zone) for dataset in res["datasets"]],
    }


def _publish(workbook, output_dir, name):
    # Device identifiers come from uploaded data. Never interpret them as paths.
    name = name.replace("\\", "-").replace("/", "-")
    if Path(name).name != name:
        raise ValueError("Invalid report filename")
    # Both operations fail if a concurrent job already published the same name.
    publish = os.rename if os.name == "nt" else os.link
    candidate = name
    sequence = 1
    while True:
        try:
            publish(workbook, output_dir / candidate)
            return candidate
        except FileExistsError:
            sequence += 1
            candidate = f"{Path(name).stem}_{sequence}.xlsx"


def generate_report(base_dir, input_dir, output_dir, *, date_from=None, date_to=None,
                    timezone="IST", merge=False, details=False, progress=None, network=None, ports=None, emg_ip=None):
    """Create one workbook and return JSON-ready metrics from the same analysis."""
    cfg = json.loads((Path(base_dir) / "config.json").read_text(encoding="utf-8"))
    start, end = date_filter.build_range(from_arg=date_from, to_arg=date_to)
    if progress:
        progress("Reading files and analyzing packets")
    result = run_analysis(cfg, base_dir, start, end, merge=merge, tz_name=timezone,
                          input_dir=input_dir, network=network)
    summary = summarize(result)
    if network is not None:
        cfg["report_title"] = f"{network}-{cfg.get('report_title', 'Data-consistency-report')}"
        cfg["report_heading"] = f"{network} DATA CONSISTENCY REPORT"
        summary["network"] = network
        if isinstance(ports, dict):
            cfg.setdefault("network_ports", {})[network] = ports
            summary["ports"] = ports
            summary["emg_ip"] = emg_ip
    if progress:
        progress("Writing Excel report")
    tag = "AllDates"
    if start or end:
        tag = start.isoformat() if start == end else f"{start or 'start'}_to_{end or 'end'}"
    now = datetime.now().astimezone()
    name = report_naming.file_name(cfg, result["datasets"], tag, now.strftime("%Y%m%d_%H%M%S"))
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_dir) as staging:
        workbook = Path(staging) / "report.xlsx"
        ReportBuilder(result, cfg).build(workbook, details=details)
        summary["filename"] = _publish(workbook, output_dir, name)
    summary["generated"] = now.astimezone(tz_obj(result["meta"]["tz_minutes"])).isoformat(timespec="seconds")
    summary["details"] = details
    return summary
