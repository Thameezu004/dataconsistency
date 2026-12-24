"""Create the printable TATA MOTORS report from the same data as the dashboard."""
import re
from collections import defaultdict
from datetime import datetime
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

LOGO = Path(__file__).resolve().parents[1] / "web" / "kingsTrack.png"
NAVY = HexColor("#203864")
GRID = HexColor("#9d9d9d")
LABEL = HexColor("#E8EDF5")
WIDTH = 454
NA = "N/A"


def _number(value):
    return f"{value:,}" if value is not None else NA


def _duration(seconds, long=False):
    if seconds is None:
        return NA
    hours, rest = divmod(int(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    if long:
        parts = ((hours, "Hour"), (minutes, "Minute"), (seconds, "Second"))
        return " ".join(f"{n} {unit}{'' if n == 1 else 's'}" for n, unit in parts)
    return f"{hours} h {minutes} m {seconds} s"


def _measurements(report, ports):
    rows = []
    for data in report["datasets"]:
        label = data["ip"] or data["name"]
        port = ports.get(label)
        if not port and "MVT" in data["name"].upper():
            port = "MVT"
        expected = data["loss"]["expected"]
        missed = data["loss"]["unrecovered"]
        received = expected - missed if expected is not None and missed is not None else None
        rows.append({
            "label": label, "port": port or NA, "duration": data["duration_s"],
            "expected": expected, "received": received, "missed": missed,
            "difference": -missed if missed is not None else None,
            "status": f"{received / expected:.2%}" if expected and received is not None else NA,
        })
    return rows


def _summary(rows):
    known = [row for row in rows if row["received"] is not None]
    if not known:
        return "There are too few timed packets to calculate the expected counts."
    affected = [row for row in known if row["missed"]]
    if not affected:
        text = "All measured ports received the expected data."
    else:
        missed = sum(row["missed"] for row in known)
        expected = sum(row["expected"] for row in known)
        text = (f"The report shows {missed:,} missing out of {expected:,} expected packets "
                f"({(expected - missed) / expected:.2%} received).")
        if len(affected) > 1 and len({r["missed"] for r in known}) == 1:
            text += f" Each of the {len(known)} measured ports missed {known[0]['missed']:,} packets."
    if len(known) < len(rows):
        text += " Some ports have insufficient data to calculate expected counts."
    return text


def _p(text, size=10, bold=False, **style):
    font = "Helvetica-Bold" if bold else "Helvetica"
    fmt = ParagraphStyle("report", fontName=font, fontSize=size, leading=size + 1.3, **style)
    return Paragraph(escape(str(text)).replace("\n", "<br/>"), fmt)


def _heading(text):
    return _p(text, 12.5, True, textColor=NAVY, spaceBefore=3, spaceAfter=4, keepWithNext=True)


def _table(rows, widths, comparison=False):
    commands = [
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.4, GRID),
        ("TOPPADDING", (0, 0), (-1, -1), 1.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.2),
    ]
    if comparison:
        commands.append(("BACKGROUND", (0, 0), (-1, 0), NAVY))
    else:
        commands.append(("BACKGROUND", (0, 0), (0, -1), LABEL))
    return Table(rows, colWidths=widths, style=TableStyle(commands), repeatRows=int(comparison))


def _fields(items):
    return _table([[_p(label, bold=True), _p(value)] for label, value in items], [145, WIDTH - 145])


def _comparison(rows, ports, emg_ip=None):
    headers = ["Device", "PORT", "Expected\nData", "Received\nData", "Status"]
    result = [[_p(label, 10.4, True, textColor=white, alignment=TA_CENTER) for label in headers]]
    data = [[r["label"], r["port"], _number(r["expected"]), _number(r["received"]), r["status"]]
            for r in rows]
    if emg_ip and not any(row[0] == emg_ip for row in data):
        data.append([emg_ip, ports.get(emg_ip, NA), "EMG IP", "EMG IP", "EMG IP"])
    for row in data:
        if row[0] == emg_ip:
            row[2:] = ["EMG IP", "EMG IP", "EMG IP"]
    def ip_number(row):
        match = re.fullmatch(r"IP(\d+)", row[0], re.I)
        return int(match[1]) if match else 999
    for row in sorted(data, key=ip_number):
        result.append([_p(cell, 10.2, index == 0, alignment=TA_CENTER) for index, cell in enumerate(row)])
    return _table(result, [106, 117, 82, 82, 67], comparison=True)


def _per_ip_summary(report, rows):
    headers = ["Measure"] + [row["label"] for row in rows]
    values = [
        ("Source file", [row["name"] for row in report["datasets"]]),
        ("First packet (" + report["timezone"] + ")", [row.get("first") or NA for row in report["datasets"]]),
        ("Last packet (" + report["timezone"] + ")", [row.get("last") or NA for row in report["datasets"]]),
        ("Data span", [_duration(row.get("duration_s")) for row in report["datasets"]]),
        ("Expected packets", [_number(row["expected"]) for row in rows]),
        ("Received packets", [_number(row["received"]) for row in rows]),
    ]
    table = [[_p(cell, 8.4, index == 0, **({"textColor": white} if index == 0 else {}),
                 alignment=TA_CENTER if index else TA_LEFT) for index, cell in enumerate(headers)]]
    for label, cells in values:
        table.append([_p(label, 7.6, True)] + [_p(cell, 7.6, alignment=TA_CENTER) for cell in cells])
    widths = [105] + [(WIDTH - 105) / max(len(rows), 1)] * len(rows)
    return _table(table, widths, comparison=True)


def report_pdf(report, config):
    """Return an A4 PDF. Expected and received use net slots as in Overall Summary."""
    network = report["network"]
    if network not in ("2G", "4G") or len(report["imeis"]) != 1:
        raise ValueError("Choose a single-device 2G or 4G report.")
    ports = report.get("ports") or config.get("network_ports", {}).get(network, {})
    emg_ip = report.get("emg_ip")
    rows = _measurements(report, ports)
    starts = [datetime.fromisoformat(d["first"]) for d in report["datasets"] if d["first"]]
    ends = [datetime.fromisoformat(d["last"]) for d in report["datasets"] if d["last"]]
    duration = (max(ends) - min(starts)).total_seconds() if starts and ends else None
    generated = datetime.fromisoformat(report["generated"]) if report["generated"] else None
    groups = defaultdict(list)
    for row in rows:
        groups[row["duration"]].append(row["label"])

    def display_time(ts):
        return ts.strftime("%d-%m-%Y, %H:%M:%S ") + report["timezone"]

    def per_ip(key):
        return " | ".join(f"{row['label']}: {_number(row[key])}" for row in rows)

    title = f"{network} Data Consistency Report"
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, title=f"TATA MOTORS - {title}",
                             author="APM Kingstrack R&D Testing Team",
                             topMargin=14, bottomMargin=42, leftMargin=64, rightMargin=64)
    sections = [
        Image(str(LOGO), width=174, height=58),
        Spacer(1, 5),
        _p("TATA MOTORS", 20, True, alignment=TA_CENTER, textColor=NAVY),
        Spacer(1, 5),
        _p(title, 15, True, alignment=TA_CENTER),
        Spacer(1, 8),
        Table([[""]], colWidths=[WIDTH], rowHeights=[1.4],
              style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), NAVY)])),
        Spacer(1, 6),
        _heading("Device Details"),
        _fields([
            ("IMEI", report["imeis"][0]), ("Network", network), ("Test Type", "Data Consistency"),
            ("Tested By", config.get("tested_by") or NA),
            ("Testing Date", generated.strftime("%d-%m-%Y") if generated else NA),
        ]),
        _heading("Test Information"),
        _fields([
            ("Start Time", display_time(min(starts)) if starts else NA),
            ("End Time", display_time(max(ends)) if ends else NA),
            ("Total Duration", _duration(duration, long=True)),
            ("Duration per IP", " | ".join(f"{', '.join(ips)}: {_duration(sec)}" for sec, ips in groups.items())),
            ("Expected Packets", per_ip("expected")),
            ("Including First Packet", "Same as expected (includes the starting packet)"),
            ("Missed Packets", per_ip("missed")),
        ]),
        _heading("Data Comparison"),
        _comparison(rows, ports, emg_ip),
        Spacer(1, 5),
        _heading("Summary"),
        _fields([("Expected Data", per_ip("expected")), ("Received Data", per_ip("received")),
                 ("Difference", per_ip("difference"))]),
        Spacer(1, 4),
        _p(_summary(rows), 10.4),
        Spacer(1, 5),
        Spacer(1, 10),
        _p("Prepared by APM Kingstrack R&D Testing Team", 11, True, alignment=TA_RIGHT),
    ]
    doc.build(sections)
    return output.getvalue()
