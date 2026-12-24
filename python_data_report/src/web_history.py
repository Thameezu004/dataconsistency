"""Read saved Excel reports without reprocessing the input logs."""
from contextlib import closing
from datetime import datetime, time, timezone
from functools import lru_cache
from pathlib import Path
import re

from openpyxl import load_workbook

from .date_filter import build_range, describe
from .operating_intervals import ip_label
from .packet_loss_analyzer import NA, overall_status
from .timestamp_analyzer import tz_obj


@lru_cache(maxsize=512)
def report_identity(path, modified):
    """Read the device from Excel, even if the workbook has been renamed."""
    with closing(load_workbook(path, read_only=True, data_only=True)) as workbook:
        rows = workbook["Overall Summary"].iter_rows(max_row=12, values_only=True)
        header = list(rows)
    if len(header) < 12 or header[11][0] != "IMEI":
        raise ValueError("The workbook has no per-source IMEI row.")
    devices = {item.strip() for cell in header[11][1:] if cell
               for item in str(cell).split(",") if item.strip() not in ("", "N/A")}
    if not devices:
        return "Unknown-device", None
    if len(devices) > 1:
        return "Multiple-device", None
    network = re.search(r"\b([24]G)\b", str(header[0][0]), re.I)
    return devices.pop(), network[1].upper() if network else None


def _summary(workbook, *, totals_only=False):
    if "Overall Summary" not in workbook.sheetnames:
        raise ValueError("The workbook has no Overall Summary sheet.")
    sheet = workbook["Overall Summary"]
    # The first block is a transposed table, with one column per dataset.
    # Keep the column order. Different devices can share an IP label.
    rows = sheet.iter_rows(values_only=True)
    measures = {}
    for row in rows:
        if not row or not row[0]:
            continue
        if row[0] == "Packet type":
            break
        measures[row[0]] = row
        if totals_only and row[0] == "History alert packets":
            break
    if "Measure" not in measures or "History alert packets" not in measures:
        raise ValueError("The workbook is missing the per-IP packet summary.")
    columns = [i for i, name in enumerate(measures["Measure"]) if i and name]
    return measures, columns, rows


def _counts(measures, column):
    # The workbook's L/H flags include alerts. The analysis uses exclusive classes.
    unique = measures["Total packets received"][column]
    alert_live = measures["Live alert packets"][column]
    alert_history = measures["History alert packets"][column]
    live = measures["Live packets (L)"][column] - alert_live
    history = measures["History packets (H)"][column] - alert_history
    alert = measures["Alert packets (all)"][column]
    return {
        "unique": unique, "live": live, "history": history, "alert": alert,
        "alert_live": alert_live, "alert_history": alert_history,
        "unclassified": unique - live - history - alert,
    }


def read_totals(path):
    """Read just the first 24 rows for the report trend."""
    with closing(load_workbook(path, read_only=True, data_only=True)) as workbook:
        measures, columns, _ = _summary(workbook, totals_only=True)
        counts = [_counts(measures, column) for column in columns]
        return {key: sum(item[key] for item in counts) for key in ("unique", "live", "history", "alert")}


def _period(filename, measures, workbook):
    # A date filter puts a midnight or end-of-day boundary in the selected zone.
    # All-dates workbooks carry both clocks and no explicit timezone preference.
    start, end = measures["Start"][1], measures["End"][1]
    utc = ((isinstance(start, datetime) and start.time() == time.min)
           or (isinstance(end, datetime) and end.time() == time(23, 59, 59)))
    match = re.search(r"_(AllDates|start|\d{4}-\d\d-\d\d)(?:_to_(end|\d{4}-\d\d-\d\d))?_\d{8}_\d{6}", filename)
    zone = "UTC" if utc else "IST"
    if match and match[1] == "AllDates":
        zone = "IST"
        if "Daily Summary" in workbook.sheetnames and workbook["Daily Summary"]["B4"].value == "Date (UTC)":
            zone = "UTC"
        return None, None, zone
    if match:
        begin = None if match[1] == "start" else match[1]
        finish = None if match[2] == "end" else (match[2] or begin)
        return *build_range(from_arg=begin, to_arg=finish), zone
    index = 1 if utc else 2
    dates = [measures[key][index] for key in ("Start", "End")]
    begin, finish = (value.date() if isinstance(value, datetime) else None for value in dates)
    return begin, finish, zone


def _stamp(value, zone):
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc).astimezone(zone).isoformat()
    return None


def _duration(first, last):
    if isinstance(first, datetime) and isinstance(last, datetime):
        return (last - first).total_seconds()
    return None


def _segment(row, zone):
    first, last = row["Started (UTC)"], row["Ended (UTC)"]
    expected, received, missing = row["Expected Packets"], row["Received Packets"], row["Missing Packets"]
    packets = row["Total Packets in Interval (all types)"]
    angle, extra = row["Angle-Based Packets"], row["Extra Packets (short gap, no turn)"]
    alerts, health = row["Alert Packets"], row["Health Packets"]
    return {
        "state": row["Operating Interval"],
        "start": _stamp(first, zone), "end": _stamp(last, zone), "duration_s": _duration(first, last),
        "interval_s": row["Expected Interval (Seconds)"], "packets": packets,
        "regular": packets - angle - extra - alerts - health - row["Other Packets"],
        "angle": angle, "extra": extra, "alert": alerts, "health": health,
        "expected": expected, "received": received, "missing": missing,
        "loss": missing / expected if expected and missing is not None else None,
    }


def _tables(rows, zone):
    """Associate interval, clock and record blocks by the source order of their RESULT rows."""
    types, sources, segments = [], [], []
    heading = None
    for row in rows:
        if not row[0]:
            continue
        if row[:2] == ("IP", "Protocol"):
            heading = row[2]
            headers = row
            index = 0
            if heading == "Reason":
                break
            continue
        if heading is None:
            if str(row[3]).lower() in ("periodic", "health", "alert", "other"):
                types.append(row)
        elif heading == "Operating Interval":
            if str(row[0]).startswith("RESULT - "):
                sources.append({"label": row[0], "protocol": row[1], "segments": segments})
                segments = []
            elif isinstance(row[3], int):
                values = dict(zip(headers, (None if value == NA else value for value in row)))
                segments.append(_segment(values, zone))
        elif heading in ("Total Packets Received", "Records Found in File") and isinstance(row[2], int):
            if index >= len(sources):
                raise ValueError("The workbook's source and interval rows disagree.")
            source = sources[index]
            index += 1
            source["ip"] = row[0]
            if heading == "Total Packets Received":
                source["wrong_clock"] = row[14]
            else:
                source.update(total_records=row[2], skipped=row[3], invalid=row[4],
                              duplicates=row[5], filtered_out=row[6], parsed=row[2] - row[3] - row[4])
    for source in sources:
        prefix = f"RESULT - {source['ip']} ("
        if not source["label"].startswith(prefix):
            raise ValueError("The workbook's IP labels disagree across sections.")
        source["name"] = source["label"][len(prefix):-1]
        if source["ip"] == source["name"]:
            source["ip"] = None
        for segment in source["segments"]:
            segment["source"] = source["name"]
            segment["ip"] = source["ip"]
    return types, sources


def _types(rows, column):
    items = []
    offset = 4 + 2 * (column - 1)
    for row in rows:
        live, history = row[offset:offset + 2]
        if live or history:
            items.append({
                "type": row[0], "id": int(row[1]) if str(row[1]).isdigit() else None,
                "description": None if row[2] == NA else row[2],
                "kind": row[3].lower(), "live": live, "history": history,
            })
    return items


def _dataset(measures, column, sources, types, zone, detail):
    values = {key: row[column] if row[column] != NA else None for key, row in measures.items()}
    name = values["Measure"]
    first, last = values["First packet (UTC)"], values["Last packet (UTC)"]
    counts = _counts(measures, column)
    processing = {key: sum(s[key] for s in sources) if sources else None
                  for key in ("total_records", "parsed", "invalid", "skipped", "filtered_out", "duplicates")}
    # The file's duplicate count includes rows outside the date filter.
    duplicates = processing["duplicates"]
    if processing["filtered_out"] and duplicates:
        duplicates = None
    counts.update(received=counts["unique"] + duplicates if duplicates is not None else None,
                  duplicates=duplicates, wrong_clock=sum(s["wrong_clock"] for s in sources) if sources else None)
    for kind in ("periodic", "health"):
        counts[kind] = sum(item["live"] + item["history"] for item in types if item["kind"] == kind)

    expected, missing = values["Expected packets"], values["Missing packets"]
    loss = dict.fromkeys(("received", "missing", "recovered", "covered", "wrong_clock", "loss", "reason"))
    loss.update(expected=expected, unrecovered=missing, net_loss=missing / expected if expected else None)
    frame = dict.fromkeys(("unique_frames", "first", "last", "step", "expected", "missing", "loss", "reason"))
    if detail:
        counts.update(received=detail["actual"], duplicates=detail["duplicates"])
        loss.update(detail["loss"])
        frame.update(detail["frame"])
    status, reasons = overall_status(
        {"expected": expected if expected is not None else NA, "unrecovered": missing},
        {"missing": frame["missing"] if frame["missing"] is not None else NA},
        counts["duplicates"], (processing["invalid"] or 0) + counts["unclassified"],
    )
    return {
        "name": name, "ip": sources[0]["ip"] if len(sources) == 1 else ip_label(name),
        "protocol": ", ".join(sorted({s["protocol"] for s in sources})) or None,
        "imeis": str(values["IMEI"]).split(", ") if values["IMEI"] else [],
        "status": status, "status_reasons": reasons, "warnings": [],
        "first": _stamp(first, zone), "last": _stamp(last, zone), "duration_s": _duration(first, last),
        "counts": counts, "processing": processing, "loss": loss, "frame": frame,
        "segments": [segment for source in sources for segment in source["segments"]],
        "types": types, "hourly": [],
    }


def _details(workbook, columns):
    """Only the optional loss worksheet contains the live gap and frame counter breakdown."""
    if "Packet Loss Analysis" not in workbook.sheetnames:
        return {}
    metrics = {}
    for row in workbook["Packet Loss Analysis"].values:
        label = row[0]
        if label == "Why N/A (if any)":
            if "live_reason" in metrics:
                metrics["frame_reason"] = row
                break
            label = "live_reason"
        if label:
            metrics[label] = row
    details = {}
    for index in columns:
        values = {label: None if row[index] in (NA, "-") else row[index] for label, row in metrics.items()}
        missing = values["Missing live packets"]
        recovered = values["Recovered later by history packets"]
        covered = values["Covered by alert / health packets generated inside the gaps"]
        unrecovered = values["Unrecovered missing packets"]
        details[index] = {
            "actual": values["Actual packet count (all valid data packets, incl. duplicates)"],
            "duplicates": values["Duplicate packet count"],
            "loss": {
                "received": values["Unique periodic live packets (basis of expectation)"],
                "missing": missing, "recovered": recovered, "covered": covered,
                "wrong_clock": missing - recovered - covered - unrecovered if missing is not None else None,
                "loss": values["Packet loss % (live stream)"], "reason": values["live_reason"],
            },
            "frame": {
                "first": values["Frame numbers: first"], "last": values["Frame numbers: last"],
                "unique_frames": values["Distinct frame numbers received"],
                "step": values["Counter step (most common delta)"],
                "expected": values["Expected frame numbers in range"], "missing": values["Missing frame numbers"],
                "loss": values["Frame-counter loss %"], "reason": values["frame_reason"],
            },
        }
    return details


def read_report(path):
    """Return the saved workbook's dashboard data. Unrecorded metrics stay null."""
    path = Path(path)
    with closing(load_workbook(path, read_only=True, data_only=True)) as workbook:
        measures, columns, rows = _summary(workbook)
        start, end, zone_name = _period(path.name, measures, workbook)
        zone = tz_obj(330 if zone_name == "IST" else 0)
        packet_rows, sources = _tables(rows, zone)
        details = _details(workbook, columns)
    merged = measures["Measure"][1] == "All files (merged)"
    files = measures["Source file"][1].split(", ") if merged else [measures["Source file"][c] for c in columns]
    datasets = []
    for column in columns:
        selected = sources if merged else [s for s in sources if s["name"] == measures["Source file"][column]]
        datasets.append(_dataset(measures, column, selected, _types(packet_rows, column), zone, details.get(column)))
    return {
        "filename": path.name, "imeis": sorted({imei for dataset in datasets for imei in dataset["imeis"]}),
        "files": files, "date_range": describe(start, end), "date_from": start.isoformat() if start else None,
        "date_to": end.isoformat() if end else None, "timezone": zone_name, "merged": merged,
        "generated": _stamp(measures["Generated"][1], zone), "details": bool(details), "datasets": datasets,
    }
