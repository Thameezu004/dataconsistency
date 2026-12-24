"""Build the .xlsx report with openpyxl.  Presentation only - every number comes from the analyzers."""
import collections
import os
import re
from datetime import datetime, timezone

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter, range_boundaries

from .interval_analyzer import stats
from .operating_intervals import STATES
from .timestamp_analyzer import fmt_dur, naive_in, tz_obj

NA = "N/A"
DETAIL_LIMIT = 300_000      # interval detail rows above this: list exceptions only
MAX_ROWS = 1_000_000        # rows per sheet (Excel allows 1,048,576)
DT, PCT, INT, DEC = "yyyy-mm-dd hh:mm:ss", "0.00%", "#,##0", "#,##0.0"
NAVY, BLUE, LIGHT, GREY = "1F3864", "2F5597", "DDEBF7", "F2F2F2"
RED, GREEN, AMBER, GREYF = "F8CBAD", "C6EFCE", "FFE699", "D9D9D9"
thin = Side(style="thin", color="BFBFBF")
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)


def hours_minutes(sec):
    """seconds -> '6 hours 15 minutes' (rounded to the nearest minute)"""
    m = int(sec / 60 + 0.5)
    h, m = divmod(m, 60)
    return f"{h} hour{'' if h == 1 else 's'} {m} minute{'' if m == 1 else 's'}"


def compact_dur(sec):
    s = int(round(sec))
    return f"{s // 3600}h{s % 3600 // 60:02d}m{s % 60:02d}s"


def fill(c):
    return PatternFill("solid", start_color=c, end_color=c)


class Sheet:
    def __init__(self, wb, name, title, subtitle=""):
        self.ws = wb.create_sheet(name)
        self.ws.sheet_view.showGridLines = False
        self.row = 1
        c = self.ws.cell(1, 1, title)
        c.font = Font(size=16, bold=True, color="FFFFFF")
        for col in range(1, 16):
            self.ws.cell(1, col).fill = fill(NAVY)
        self.ws.row_dimensions[1].height = 26
        if subtitle:
            self.ws.cell(2, 1, subtitle).font = Font(italic=True, color="595959")
        self.row = 4
        self.widths = {}

    def heading(self, text):
        c = self.ws.cell(self.row, 1, text)
        c.font = Font(size=12, bold=True, color=BLUE)
        self.row += 1

    def note(self, text, color="595959"):
        self.ws.cell(self.row, 1, text).font = Font(italic=True, color=color)
        self.row += 1

    def table(self, headers, rows, formats=None, filt=False, start_col=1, bulk=False):
        """Write a header + rows block; returns (first_data_row, last_data_row)."""
        formats = formats or {}
        r0 = self.row
        for j, h in enumerate(headers):
            c = self.ws.cell(r0, start_col + j, h)
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = fill(BLUE)
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            c.border = BORDER
            self._w(start_col + j, len(str(h)) + 2)
        self.ws.row_dimensions[r0].height = 32
        if bulk:
            # large detail tables: plain append (datetime cells get a date format automatically); widths from a sample
            while self.ws.max_row < r0:
                self.ws.append([])
            for i, vals in enumerate(rows, 1):
                self.ws.append(vals)
                if i <= 300:
                    for j, v in enumerate(vals):
                        self._w(start_col + j, 20 if isinstance(v, datetime) else len(str(v)) + 2)
            last = r0 + len(rows)
            if filt and rows:
                self.ws.auto_filter.ref = f"{get_column_letter(start_col)}{r0}:{get_column_letter(start_col + len(headers) - 1)}{last}"
            self.row = last + 2
            return r0 + 1, last
        for i, vals in enumerate(rows, 1):
            for j, v in enumerate(vals):
                c = self.ws.cell(r0 + i, start_col + j, v)
                c.border = BORDER
                fmt = formats.get(j)
                if fmt and not (isinstance(v, str)):
                    c.number_format = fmt
                if isinstance(v, str) and v == NA:
                    c.alignment = Alignment(horizontal="center")
                    c.font = Font(color="7F7F7F", italic=True)
                self._w(start_col + j, len(str(v)) + 2 if not isinstance(v, datetime) else 20)
        last = r0 + len(rows)
        if filt and rows:
            self.ws.auto_filter.ref = f"{get_column_letter(start_col)}{r0}:{get_column_letter(start_col + len(headers) - 1)}{last}"
        self.row = last + 2
        return r0 + 1, last

    def _w(self, col, n):
        self.widths[col] = max(self.widths.get(col, 8), min(n, 60))

    def finish(self, freeze=None):
        for col, w in self.widths.items():
            self.ws.column_dimensions[get_column_letter(col)].width = w
        if freeze:
            self.ws.freeze_panes = freeze


def _valid(rng):
    try:
        _, r0, _, r1 = range_boundaries(rng)
        return r1 >= r0
    except ValueError:
        return False


def cf_missing(ws, rng):
    """>0 red, =0 green (for missing / unrecovered / loss columns); N/A grey."""
    if not _valid(rng):
        return
    ws.conditional_formatting.add(rng, CellIsRule(operator="greaterThan", formula=["0"], fill=fill(RED), font=Font(bold=True, color="9C0006")))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=["0"], fill=fill(GREEN)))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"N/A"'], fill=fill(GREYF)))


def cf_dup(ws, rng):
    if not _valid(rng):
        return
    ws.conditional_formatting.add(rng, CellIsRule(operator="greaterThan", formula=["0"], fill=fill(AMBER), font=Font(bold=True, color="7F6000")))


def status_fill(text):
    if text.startswith("CONSISTENT"):
        return GREEN if "warning" not in text else AMBER
    return RED if text.startswith("LOSS") else GREYF


class ReportBuilder:
    def __init__(self, result, cfg):
        self.res, self.cfg = result, cfg
        self.ds = result["datasets"]
        self.meta = result["meta"]
        tzs = cfg["display_timezones"]
        self.utc, self.ist = tzs.get("UTC", 0), tzs.get("IST", 330)

    # ---- helpers
    def u(self, ts):
        return naive_in(ts, self.utc) if ts else NA

    def i(self, ts):
        return naive_in(ts, self.ist) if ts else NA

    def date_in_tz(self, ts):
        return naive_in(ts, self.meta["tz_minutes"]).date() if ts else NA

    def notes_sheet(self, wb):
        ws = wb.create_sheet("Notes")
        ws["A1"] = "NOTES"
        ws["A1"].font = Font(size=14, bold=True)
        for i, t in enumerate(getattr(self, "_notes", []), 3):
            ws.cell(i, 1, t)
        ws.column_dimensions["A"].width = 200

    def build(self, path, details=None):
        wb = Workbook()
        wb.remove(wb.active)
        self.summary(wb)
        if self.cfg.get("detail_sheets", False) if details is None else details:
            for fn in (self.notes_sheet, self.daily, self.live, self.history, self.alerts, self.intervals, self.loss, self.raw):
                fn(wb)
        wb.save(path)

    # ---- main sheet: same layout as the reference "Overall Summary"
    def _label(self, name):
        m = re.match(r"(?i)(ip)\s*(\d+)", name)
        return f"IP{m.group(2)}" if m else os.path.splitext(name)[0]

    def _range(self):
        tzm = self.meta["tz_minutes"]
        firsts = [d["overall"]["span"]["first"] for d in self.ds if d["overall"]["span"]["first"]]
        lasts = [d["overall"]["span"]["last"] for d in self.ds if d["overall"]["span"]["last"]]
        df, dt = self.meta.get("d_from"), self.meta.get("d_to")
        start = datetime(df.year, df.month, df.day, tzinfo=tz_obj(tzm)) if df else (min(firsts) if firsts else None)
        end = datetime(dt.year, dt.month, dt.day, 23, 59, 59, tzinfo=tz_obj(tzm)) if dt else (max(lasts) if lasts else None)
        return start, end

    def summary(self, wb):
        ws = wb.create_sheet("Overall Summary")
        ws.sheet_view.showGridLines = False
        n = len(self.ds)
        DTF = "dd-mm-yyyy hh:mm:ss"
        mid = Alignment(horizontal="center", vertical="center")
        ws["A1"] = self.cfg.get("report_heading", "DATA CONSISTENCY REPORT")
        ws["A1"].font = Font(size=14, bold=True)
        start, end = self._range()
        now = datetime.now(timezone.utc)
        for r, (lab, ts) in zip((3, 4, 6), (("Start", start), ("End", end), ("Generated", now))):
            ws.cell(r, 1, lab)
            for col, off, z in ((2, self.utc, "UTC"), (3, self.ist, "IST")):
                c = ws.cell(r, col, naive_in(ts, off) if ts else NA)
                c.number_format = f'{DTF} "{z}"'
                c.alignment = mid
        ws.cell(5, 1, "Duration")
        range_s = (end - start).total_seconds() if start and end else None
        ws.cell(5, 2, compact_dur(range_s) if range_s is not None else NA).alignment = mid
        all_imeis = sorted({i for d in self.ds for i in d["imeis"]})
        ws.cell(7, 1, "Device IMEI" if len(all_imeis) <= 1 else "Device IMEIs")
        ws.cell(7, 2, ", ".join(all_imeis) or NA).alignment = Alignment(horizontal="left")

        def hdr(row, heads):
            for j, h in enumerate(heads):
                c = ws.cell(row, 1 + j, h)
                c.font = Font(bold=True, color="FFFFFF")
                c.fill = fill(NAVY)
                c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        cls = self.meta["classification"]
        Ls, Hs = set(cls["live_values"]), set(cls["history_values"])
        uniq = [d["overall"]["unique_packets"] for d in self.ds]
        c_ = lambda d: d["overall"]["counts"]
        lo = lambda d: d["overall"]["loss"]
        sp = lambda d: d["overall"]["span"]
        known = lambda d: lo(d)["expected"] != NA
        stamp = lambda d, f, off: naive_in(sp(d)[f], off) if sp(d)[f] else NA
        L = lambda i: sum(1 for p in uniq[i] if p.live_history in Ls)
        H = lambda i: sum(1 for p in uniq[i] if p.live_history in Hs)
        pct = lambda x: round(x * 100, 2)

        ws.cell(9, 1, "1. PER IP SUMMARY").font = Font(bold=True)
        hdr(10, ["Measure"] + [d["name"] for d in self.ds])
        rows = [  # label, value(i, dataset), number format, bold
            ("Source file", lambda i, d: ", ".join(self.meta["files"]) if self.meta["merged"] else d["name"], None, False),
            ("IMEI", lambda i, d: ", ".join(d["imeis"]) or NA, None, True),
            ("First packet (UTC)", lambda i, d: stamp(d, "first", self.utc), DTF, False),
            ("Last packet (UTC)", lambda i, d: stamp(d, "last", self.utc), DTF, False),
            ("First packet (IST)", lambda i, d: stamp(d, "first", self.ist), DTF, False),
            ("Last packet (IST)", lambda i, d: stamp(d, "last", self.ist), DTF, False),
            ("Data span (first to last packet)", lambda i, d: compact_dur(sp(d)["duration_s"]) if sp(d)["duration_s"] is not None else NA, None, False),
            ("Total packets received", lambda i, d: c_(d)["unique"], INT, True),
            ("Live packets (L)", lambda i, d: L(i), INT, False),
            ("History packets (H)", lambda i, d: H(i), INT, False),
            ("History % of received", lambda i, d: pct(H(i) / c_(d)["unique"]) if c_(d)["unique"] else NA, "0.00", False),
            ("Alert packets (all)", lambda i, d: c_(d)["alert"], INT, False),
            ("Live alert packets", lambda i, d: c_(d)["alert_live"], INT, False),
            ("History alert packets", lambda i, d: c_(d)["alert_history"], INT, False),
            ("Expected packets", lambda i, d: lo(d)["expected"], INT, False),
            ("Received packets", lambda i, d: lo(d)["expected"] - lo(d)["unrecovered"] if known(d) else NA, INT, False),
            ("Missing packets", lambda i, d: lo(d)["unrecovered"] if known(d) else NA, INT, True),
            ("Packet loss %", lambda i, d: pct(lo(d)["net_loss"]) if known(d) else NA, "0.00", True),
            ("Data consistency % received", lambda i, d: pct(1 - lo(d)["net_loss"]) if known(d) else NA, "0.00", True),
        ]
        r = 11
        for lab, fn, fmt, bold in rows:
            ws.cell(r, 1, lab).font = Font(bold=bold)
            for i, d in enumerate(self.ds):
                v = fn(i, d)
                c = ws.cell(r, 2 + i, v)
                c.alignment = mid
                if fmt and not isinstance(v, str):
                    c.number_format = fmt
                if lab == "Missing packets" and isinstance(v, int) and v > 0:
                    c.fill = fill(RED)
            r += 1

        # ---- 2. by packet type and alert id
        r += 3
        ws.cell(r, 1, "2. LIVE, HISTORY AND ALERT PACKETS BY TYPE AND ALERT ID").font = Font(bold=True)
        r += 1
        labels = [self._label(d["name"]) for d in self.ds]
        heads = ["Packet type", "Alert ID", "Description", "Class"]
        for lb in labels:
            heads += [f"{lb} live", f"{lb} history"]
        hdr(r, heads)
        r += 1
        cnt = collections.defaultdict(lambda: [[0, 0] for _ in self.ds])
        info = {}
        idn = self.meta.get("packet_id_names", {})
        for i, ps in enumerate(uniq):
            for p in ps:
                key = (p.packet_type or NA, p.alert_id)
                kind = {"periodic": "periodic", "health": "health", "alert": "ALERT"}.get(p.kind, "other")
                desc = p.alert_name if p.kind == "alert" else idn.get(str(p.alert_id)) or NA
                info.setdefault(key, (kind, desc))
                if p.live_history in Ls:
                    cnt[key][i][0] += 1
                elif p.live_history in Hs:
                    cnt[key][i][1] += 1
        order = {"periodic": 0, "health": 1, "ALERT": 2, "other": 3}
        keys = sorted(info, key=lambda k: (order[info[k][0]], k[0] if info[k][0] == "ALERT" else "", k[1] if k[1] is not None else -1, k[0]))
        for k in keys:
            kind, desc = info[k]
            ws.cell(r, 1, k[0])
            ws.cell(r, 2, f"{k[1]:02d}" if k[1] is not None else NA).alignment = mid
            ws.cell(r, 3, desc).alignment = mid
            ws.cell(r, 4, kind).alignment = mid
            for i in range(n):
                for j in range(2):
                    c = ws.cell(r, 5 + 2 * i + j, cnt[k][i][j])
                    c.alignment = mid
                    c.number_format = INT
            r += 1
        for lab, pred in (("TOTAL alert packets", lambda kk: info[kk][0] == "ALERT"), ("TOTAL all packets", lambda kk: True)):
            ws.cell(r, 1, lab)
            for col in range(1, 5 + 2 * n):
                c = ws.cell(r, col)
                c.fill = fill("D9E1F2")
                c.font = Font(bold=True)
            for i in range(n):
                for j in range(2):
                    c = ws.cell(r, 5 + 2 * i + j, sum(cnt[kk][i][j] for kk in keys if pred(kk)))
                    c.alignment = mid
                    c.number_format = INT
            r += 1

        # ---- notes (kept for the optional 'Notes' sheet only - not written on the summary sheet)
        notes = ["Packet counts use each packet's own generation time (device time is UTC; IST = UTC + 05:30). Duplicate packets are not counted in 'Total packets received'.",
                 "Alert packets are included in Live (L) / History (H) according to their own flag. History packets are never counted as missing live packets.",
                 "Expected = live packets due from the report interval of each ignition mode. Missing = due slots with no live packet AND no history / alert / health packet covering them (see the per-IP lines below for the split). Received = Expected - Missing.",
                 "N/A = cannot be determined reliably from the data; no value is guessed."]
        for i, d in enumerate(self.ds):
            p, l, fr = d["processing"], lo(d), d["overall"]["frame"]
            parts = [f"{labels[i]}: status {d['status']}" + (f" ({'; '.join(d['status_reasons'])})" if d["status_reasons"] else "")]
            if known(d):
                parts.append(f"live slots with no live packet {l['missing']}: received with a wrong device clock {l['wrong_clock']}, recovered by history {l['recovered']}, covered by alert/health packets {l['covered']}, "
                             f"unrecovered {l['unrecovered']} (net loss {pct(l['net_loss'])}%)")
            else:
                parts.append(f"expected count N/A - {l['reason']}")
            if fr["missing"] != NA:
                parts.append(f"frame-counter check: {fr['missing']} frame number(s) missing ({pct(fr['loss'])}%)")
            parts.append(f"records found {p['total_records']}, parsed {p['parsed']}, invalid {p['invalid']}, skipped (settings / non-data) {p['skipped']}, "
                         f"duplicates {p['duplicates']}, unclassified {p['unclassified']}, removed by date filter {p['filtered_out']}")
            notes.append(" | ".join(parts))
            rs = d.get("clock_resets", [])
            if rs:
                fmt = lambda t: naive_in(t, self.utc).strftime("%d-%m-%Y %H:%M:%S")
                notes.append(f"{labels[i]}: DEVICE CLOCK RESET - {sum(b['count'] for b in rs)} packet(s) in {len(rs)} block(s) carry a wrong device time "
                             f"(e.g. {fmt(rs[0]['device_from'])} UTC) although they arrived between packets of {fmt(rs[0]['before'])} and {fmt(rs[0]['after'])} UTC. "
                             "They are counted as received packets but are NOT used for first / last packet, intervals or daily grouping (their real time is unknown).")
                for b in rs:
                    notes.append(f"      frames {b['frame_from']} to {b['frame_to']}: {b['count']} packet(s), device time {fmt(b['device_from'])} to {fmt(b['device_to'])} UTC, "
                                 f"between {fmt(b['before'])} and {fmt(b['after'])} UTC")
            notes.extend(f"{labels[i]}: {w}" for w in d["warnings"])
        if self.meta["unsupported"]:
            notes.append("Unsupported files ignored: " + ", ".join(self.meta["unsupported"]))
        self._notes = notes
        r = self.interval_sections(ws, r)

        ws.column_dimensions["A"].width = 34
        for col in range(2, 5 + 2 * n):
            ws.column_dimensions[get_column_letter(col)].width = 24 if col <= 4 + n else 14
        for col in range(1, 19):
            cd = ws.column_dimensions[get_column_letter(col)]
            cd.width = max(cd.width or 0, 16)

    # ---- operating-interval sections (written on the Overall Summary sheet)
    def interval_sections(self, ws, r):
        rows_src = [(d, o) for d in self.ds for o in d.get("operating", [])]
        if not rows_src:
            return r
        DTF = "dd-mm-yyyy hh:mm:ss"
        tol = rows_src[0][1]["tolerance_s"]
        hrs = lambda s: hours_minutes(s) if not isinstance(s, str) else s
        pct = lambda x: round(x * 100, 2) if not isinstance(x, str) else x
        t = lambda x: (naive_in(x, self.utc), naive_in(x, self.ist)) if x else (NA, NA)
        gap = lambda s: NA if isinstance(s, str) else (f"{int(s // 3600)}h {int(s % 3600 // 60):02d}m {int(s % 60):02d}s" if s >= 3600 else f"{int(s // 60)}m {int(s % 60):02d}s")
        num = lambda vals: sum(v for v in vals if isinstance(v, (int, float)))
        who = lambda o: o["ip"] or o["source"]

        def block(title, heads, data, fmts, red_cols=(), left_cols=()):
            nonlocal r
            ws.cell(r, 1, title).font = Font(bold=True)
            r += 1
            for j, h in enumerate(heads):
                c = ws.cell(r, 1 + j, h)
                c.font = Font(bold=True, color="FFFFFF")
                c.fill = fill(NAVY)
                c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.row_dimensions[r].height = 46
            for item in data:
                r += 1
                if item is None:                                    # blank row between two files
                    continue
                total = isinstance(item, tuple)
                vals = item[1] if total else item
                for j, v in enumerate(vals):
                    c = ws.cell(r, 1 + j, v)
                    c.alignment = Alignment(horizontal="left" if j in left_cols and isinstance(v, str) else "center", vertical="center")
                    if j in fmts and not isinstance(v, str):
                        c.number_format = fmts[j]
                    if total:
                        c.fill = fill("D9E1F2")
                        c.font = Font(bold=True)
                    elif j in red_cols and isinstance(v, (int, float)) and v > 0:
                        c.fill = fill(RED)
            r += 3

        def totals(o, rows):
            """Result of one file: totals over its Active / Normal / Standby intervals (rows = interval dicts)."""
            valid = [x for x in rows if x["start"] is not None and x["state"] in STATES]
            ok = [x for x in valid if not isinstance(x["expected"], str)]
            exp, rec, mis = (num(x[k] for x in ok) if ok else NA for k in ("expected", "received", "missing"))
            loss = round(mis / exp * 100, 2) if ok and exp else NA
            s_u, s_i = t(min((x["start"] for x in valid), default=None))
            e_u, e_i = t(max((x["end"] for x in valid), default=None))
            return {"label": f"RESULT - {who(o)} ({o['source']})", "s_u": s_u, "e_u": e_u, "s_i": s_i, "e_i": e_i,
                    "dur": hrs(num(x["duration_s"] for x in valid)) if valid else NA, "exp": exp, "rec": rec, "mis": mis, "loss": loss, "valid": valid,
                    "packets": num(x["packets"] for x in rows), "angle": num(x["angle"] for x in valid), "extra": num(x["extra"] for x in valid),
                    "alert": num(x["alert"] for x in valid), "health": num(x["health"] for x in valid),
                    "other": num(x["other"] + x["normal_skipped"] for x in valid)}

        r += 2
        # ---- 3. detailed records
        det = []
        for k, (d, o) in enumerate(rows_src):
            if k:
                det.append(None)
            for n, s in enumerate(o["segments"], 1):
                s_u, s_i = t(s["start"])
                e_u, e_i = t(s["end"])
                det.append([who(o), o["protocol"], s["state"], n, s["interval_s"] if s["interval_s"] else NA, s_u, e_u, s_i, e_i, hrs(s["duration_s"]), s["packets"],
                            s["expected"], s["received"], s["missing"], pct(s["loss"]), s["angle"], s["extra"], s["alert"], s["health"], s["other"] + s["normal_skipped"], gap(s["largest_gap_s"]),
                            s["outside_tol"]])
            tt = totals(o, o["segments"])
            det.append(("total", [tt["label"], o["protocol"], "All operating intervals", f"{len(tt['valid'])} intervals", "-", tt["s_u"], tt["e_u"], tt["s_i"], tt["e_i"],
                                  tt["dur"], tt["packets"], tt["exp"], tt["rec"], tt["mis"], tt["loss"], tt["angle"], tt["extra"], tt["alert"], tt["health"], tt["other"],
                                  gap(max((s["largest_gap_s"] for s in tt["valid"] if not isinstance(s["largest_gap_s"], str)), default=NA)),
                                  num(s["outside_tol"] for s in tt["valid"])]))
        dh = ["IP", "Protocol", "Operating Interval", "Interval No.", "Expected Interval (Seconds)", "Started (UTC)", "Ended (UTC)", "Started (IST)", "Ended (IST)",
              "Duration (Hours and Minutes)", "Total Packets in Interval (all types)", "Expected Packets", "Received Packets", "Missing Packets", "Packet Loss %",
              "Angle-Based Packets", "Extra Packets (short gap, no turn)", "Alert Packets", "Health Packets", "Other Packets", "Longest Gap Between Regular Packets",
              f"Regular Packets Outside +-{tol:g} s (late / early)"]
        block("3. DETAILED INTERVAL RECORDS (every continuous interval, in time order for each IP; interval number counts per IP)", dh, det,
              {3: INT, 4: INT, 5: DTF, 6: DTF, 7: DTF, 8: DTF, 10: INT, 11: INT, 12: INT, 13: INT, 14: "0.00", 15: INT, 16: INT, 17: INT, 18: INT, 19: INT, 21: INT}, red_cols=(13,))

        # ---- 4. packets received and read
        ph = ["IP", "Protocol", "Total Packets Received", "Total Packets Read", "Active Interval", "Angle-Based Packets",
              "Normal Interval", "Standby Interval", "Extra Packets(short gap, no turn)", "Alert Packets", "Health Packets",
              "Other Packets", "Normal Packets in Unclassified / Invalid State", "Normal Packets Not Counted (history excluded by setting)",
              "Wrong Device Clock (time not trusted)", "Received but Not Read"]
        pdata = []
        for d, o in rows_src:
            c = o["recon"]
            cats = [c.get("regular_Active", 0), c.get("angle", 0), c.get("regular_Normal", 0), c.get("regular_Standby", 0), c.get("extra", 0), c.get("alert", 0),
                    c.get("health", 0), c.get("other", 0), c.get("normal_odd_state", 0), c.get("normal_skipped", 0), o["wrong_clock"]]
            read = sum(cats)
            pdata.append([who(o), o["protocol"], o["received"], read] + cats + [o["received"] - read])
        block("4. PACKETS RECEIVED AND READ PER IP (every packet received is read and counted in exactly one category)", ph, pdata, {i: INT for i in range(2, 16)}, red_cols=(15,))

        # ---- 5. time covered by the interval analysis
        th = ["IP", "Protocol", "First Packet (UTC)", "Last Packet (UTC)", "First Packet (IST)", "Last Packet (IST)", "Total File Duration (Hours and Minutes)",
              "Intervals Found", "Time Inside Intervals (Hours and Minutes)", "Time Between Intervals (Hours and Minutes)"]
        tdata = []
        for d, o in rows_src:
            f_u, f_i = t(o["first"])
            l_u, l_i = t(o["last"])
            total = (o["last"] - o["first"]).total_seconds() if o["first"] else None
            inside = num(s["duration_s"] for s in o["segments"])
            tdata.append([who(o), o["protocol"], f_u, l_u, f_i, l_i, hrs(total) if total is not None else NA, sum(1 for s in o["segments"] if s["state"] in STATES),
                          hrs(inside) if total is not None else NA, hrs(max(total - inside, 0)) if total is not None else NA])
        block("5. TIME COVERED BY THE INTERVAL ANALYSIS (intervals start at the first packet of the file and end at the last packet)", th, tdata,
              {2: DTF, 3: DTF, 4: DTF, 5: DTF, 7: INT})

        # ---- 6. records in the file vs packets received
        rh = ["IP", "Protocol", "Records Found in File", "Not Data Packets (login / settings / other frames)", "Damaged / Truncated Records", "Duplicate Packets Removed",
              "Outside Date Filter", "Total Packets Received"]
        rdata, reasons = [], []
        for d, o in rows_src:
            p = o["processing"]
            rdata.append([who(o), o["protocol"], p["total_records"], p["skipped"], p["invalid"], p["duplicates"], p["filtered_out"], o["received"]])
            if p["settings"]:
                reasons.append([who(o), o["protocol"], "Settings / health report frames ($HEL): carry the interval settings, they are not data packets", p["settings"]])
            for why, n in p["reasons"].items():
                kind = "Damaged / truncated record (not read)" if why.startswith(("incomplete", "invalid", "wrong field", "too few")) else "Not a data packet (skipped)"
                reasons.append([who(o), o["protocol"], f"{kind}: {why}", n])
            if p["duplicates"]:
                reasons.append([who(o), o["protocol"], "Duplicate of an earlier packet (same IMEI, frame, time, type, alert, live/history)", p["duplicates"]])
            if p["filtered_out"]:
                reasons.append([who(o), o["protocol"], "Outside the selected date range", p["filtered_out"]])
        block("6. RECORDS IN THE FILE vs PACKETS RECEIVED (Records - not data packets - damaged - duplicates - date filter = Total Packets Received)", rh, rdata,
              {i: INT for i in range(2, 8)})
        block("Records that are not counted as received packets, and why", ["IP", "Protocol", "Reason", "Records"], reasons, {3: INT}, left_cols=(2,))

        # ---- 7. packets that could not be placed
        odd = [[who(o), o["protocol"], x["state"], x["kind"], x["reason"], x["packets"], ", ".join(str(n) for n in x["lines"])] for d, o in rows_src for x in o["odd"]]
        if odd:
            block("Packets that could not be placed in an operating interval (they end an interval and are not counted as received / missing)",
                  ["IP", "Protocol", "Result", "Packet Type", "Reason", "Packets", "Example line numbers in the file"], odd, {5: INT}, left_cols=(4,))
        return r

    # ---- sheet 2
    def daily(self, wb):
        s = Sheet(wb, "Daily Summary", "Daily Summary", f"Packets are grouped by their own timestamp, date taken in {self.meta['date_tz']}.")
        heads = ["Dataset", f"Date ({self.meta['date_tz']})", "First packet UTC", "First packet IST", "Last packet UTC", "Last packet IST", "Active duration",
                 "Live packets", "History packets", "Alert packets", "Total received (unique)", "Duplicates", "Expected live packets", "Missing live packets",
                 "Recovered by history", "Covered by alert/health", "Loss %", "Net loss %", "Missing frame numbers"]
        rows, blocks = [], []
        for d in self.ds:
            start = len(rows)
            for day, a in d["daily"].items():
                c, sp, lo = a["counts"], a["span"], a["loss"]
                rows.append([d["name"], day, self.u(sp["first"]), self.i(sp["first"]), self.u(sp["last"]), self.i(sp["last"]), fmt_dur(sp["duration_s"]),
                             c["live"], c["history"], c["alert"], c["unique"], c["duplicates"], lo["expected"],
                             lo["missing"] if lo["expected"] != NA else NA, lo["recovered"] if lo["expected"] != NA else NA,
                             lo["covered"] if lo["expected"] != NA else NA, lo["loss"], lo["net_loss"], a["frame"]["missing"]])
            blocks.append((d["name"], start, len(rows)))
        fm = {1: "yyyy-mm-dd", 2: DT, 3: DT, 4: DT, 5: DT, 7: INT, 8: INT, 9: INT, 10: INT, 11: INT, 12: INT, 13: INT, 14: INT, 15: INT, 16: PCT, 17: PCT, 18: INT}
        first, last = s.table(heads, rows, fm, filt=True)
        cf_missing(s.ws, f"N{first}:N{last}")
        cf_missing(s.ws, f"Q{first}:S{last}")
        cf_dup(s.ws, f"L{first}:L{last}")
        s.note("Expected / missing use the live periodic stream of that date only; history packets are never counted as missing live packets. N/A = not reliably determinable.")
        s.finish("C5")

    # ---- sheet 3
    def live(self, wb):
        s = Sheet(wb, "Live Packet Analysis", "Live Packet Analysis",
                  "Live = status flag L, alert packets excluded. Intervals judged against the expected interval of each operating mode.")
        for d in self.ds:
            a = d["overall"]
            lv, st, lo = a["live"], a["live"]["stats"], a["loss"]
            s.heading(f"Dataset: {d['name']}")
            rows = [["Total live packets received (unique)", lv["total"]], ["  periodic live position packets", lv["periodic"]], ["  live health packets", lv["health"]],
                    ["First live packet - UTC", self.u(lv["first"])], ["First live packet - IST", self.i(lv["first"])],
                    ["Last live packet - UTC", self.u(lv["last"])], ["Last live packet - IST", self.i(lv["last"])],
                    ["Average live interval (s)", st["avg"]], ["Minimum live interval (s)", st["min"]], ["Maximum live interval (s)", st["max"]],
                    ["Expected live packets", lo["expected"]],
                    ["Missing live packets", lo["missing"] if lo["expected"] != NA else NA],
                    ["Live packet loss %", lo["loss"]]]
            if lo["reason"]:
                rows.append(["Why N/A", lo["reason"]])
            f, l = s.table(["Metric", "Value"], rows, {1: DEC})
            for r in range(f, l + 1):
                v = s.ws.cell(r, 2)
                v.alignment = Alignment(horizontal="left")
                if s.ws.cell(r, 1).value == "Live packet loss %" and not isinstance(v.value, str):
                    v.number_format = PCT
                elif isinstance(v.value, int):
                    v.number_format = INT
                elif isinstance(v.value, datetime):
                    v.number_format = DT
            cf_missing(s.ws, f"B{l - (2 if lo['reason'] else 1)}:B{l - (1 if lo['reason'] else 0)}")
            s.heading("Interval groups (one per operating mode - the interval is not assumed fixed)")
            g = [[m, x["expected"], x["source"], x["packets"], x["avg"], x["min"], x["max"], x["on_time"], x["delayed"], x["gaps"], x["missing"], x["note"] or "-"]
                 for m, x in lv["groups"].items()]
            if not g:
                g = [[NA] * 12]
            f, l = s.table(["Mode value", "Expected interval (s)", "Expected source", "Packets", "Avg (s)", "Min (s)", "Max (s)", "On time", "Delayed", "Gaps",
                            "Missing slots", "Note"], g, {1: INT, 3: INT, 4: DEC, 5: DEC, 6: DEC, 7: INT, 8: INT, 9: INT, 10: INT})
            cf_missing(s.ws, f"K{f}:K{l}")
            s.note(f"Mode changes between consecutive packets (not judged): {st['mode_changes']};  intervals without an expected value: {st['not_judged']}")
            s.row += 1
        s.widths[1] = 44
        s.finish("A4")

    # ---- sheet 4
    def history(self, wb):
        s = Sheet(wb, "History Packet Analysis", "History Packet Analysis",
                  "History packets carry their ORIGINAL generation time but arrive later - analysed separately from live intervals.")
        for d in self.ds:
            h = d["overall"]["history"]
            st = h["stats"]
            s.heading(f"Dataset: {d['name']}")
            fa, la = h["first_arrival"], h["last_arrival"]
            rows = [["Total history packets received (unique)", h["total"]], ["  of which periodic (normal) packets replayed", h["periodic"]],
                    ["Duplicate history packets", h["duplicates"]],
                    ["First history packet (generation time) - UTC", self.u(h["first"])], ["First history packet - IST", self.i(h["first"])],
                    ["Last history packet (generation time) - UTC", self.u(h["last"])], ["Last history packet - IST", self.i(h["last"])],
                    ["First arrived history packet - frame no.", fa.frame_no if fa and fa.frame_no is not None else NA],
                    ["Last arrived history packet - frame no.", la.frame_no if la and la.frame_no is not None else NA],
                    ["Frame no. range of history packets", f"{h['frame_min']} .. {h['frame_max']}"],
                    ["Frame progression in arrival order: increasing / decreasing steps", f"{h['frame_up']} / {h['frame_down']}"],
                    ["Arrival order vs generation time: out-of-order steps", h["time_order_inversions"]],
                    ["History frames that fill gaps in the live frame sequence", h["filled_live_frames"]],
                    ["Avg interval between history packets, by generation time (s)", st["avg"]],
                    ["Min interval (s)", st["min"]], ["Max interval (s)", st["max"]],
                    ["Expected history packets", h["expected"]], ["Missing history packets", NA]]
            f, l = s.table(["Metric", "Value"], rows, {1: DEC})
            for r in range(f, l + 1):
                v = s.ws.cell(r, 2)
                v.alignment = Alignment(horizontal="left")
                if isinstance(v.value, datetime):
                    v.number_format = DT
                elif isinstance(v.value, int):
                    v.number_format = INT
            cf_dup(s.ws, f"B{f + 2}:B{f + 2}")
            s.note("Expected / missing history = N/A: " + h["expected_note"] + ". A history count is never used as a missing-live count.")
            s.row += 1
        s.widths[1] = 64
        s.widths[2] = 28
        s.finish("A4")

    # ---- sheet 5
    def alerts(self, wb):
        s = Sheet(wb, "Alert Analysis", "Alert Analysis",
                  "Alert = any packet whose type is neither periodic nor health (see parser_config.json). Names come from alert_map.json.")
        heads = ["Dataset", "Alert ID", "Alert Name", "Packet type(s)", "Live alerts", "History alerts", "Unknown L/H", "Total", "Duplicates",
                 "First occurrence UTC", "First occurrence IST", "Last occurrence UTC", "Last occurrence IST"]
        rows, blocks = [], []
        for d in self.ds:
            a0 = len(rows)
            for r in d["overall"]["alerts"]:
                rows.append([d["name"], r["alert_id"], r["name"], r["types"], r["live"], r["history"], r["other"], r["total"], r["duplicates"],
                             self.u(r["first"]), self.i(r["first"]), self.u(r["last"]), self.i(r["last"])])
            if len(rows) == a0:
                rows.append([d["name"], NA, "No alert packets", NA, 0, 0, 0, 0, 0, NA, NA, NA, NA])
            blocks.append((d["name"], a0, len(rows)))
        fm = {1: "0", 4: INT, 5: INT, 6: INT, 7: INT, 8: INT, 9: DT, 10: DT, 11: DT, 12: DT}
        first, last = s.table(heads, rows, fm, filt=True)
        cf_dup(s.ws, f"I{first}:I{last}")
        s.note("Unmapped alert ids are listed as 'Unmapped (add to alert_map.json)'; names are never guessed.")
        y = s.row
        # date-wise
        s.row = y + 1
        s.heading(f"Date-wise alert statistics (date in {self.meta['date_tz']})")
        dr = []
        for d in self.ds:
            for r in d["alerts_by_date"]:
                dr.append([d["name"], r["date"], r["alert_id"], r["name"], r["live"], r["history"], r["other"], r["total"], r["duplicates"],
                           self.u(r["first"]), self.i(r["first"]), self.u(r["last"]), self.i(r["last"])])
        if dr:
            f2, l2 = s.table(["Dataset", "Date", "Alert ID", "Alert Name", "Live alerts", "History alerts", "Unknown L/H", "Total", "Duplicates",
                              "First UTC", "First IST", "Last UTC", "Last IST"], dr, {1: "yyyy-mm-dd", 4: INT, 5: INT, 6: INT, 7: INT, 8: INT, 9: DT, 10: DT, 11: DT, 12: DT})
            cf_dup(s.ws, f"I{f2}:I{l2}")
        else:
            s.note("No alert packets in the selected data.")
        s.widths[3] = 30
        s.finish("A4")

    # ---- sheet 6
    def intervals(self, wb):
        s = Sheet(wb, "Packet Interval Analysis", "Packet Interval Analysis",
                  "Interval = generation-time difference between consecutive packets of the same class (live / history / alert / health).")
        s.heading("A. Interval statistics per packet class")
        rows = []
        for d in self.ds:
            a = d["overall"]
            for cls, rws in (("Live (periodic)", a["live"]["rows"]), ("History", a["history"]["rows"]),
                             ("Alert", a["other_series"]["Alert"]), ("Health (live + history)", a["other_series"]["Health (live + history)"])):
                st = stats(rws)
                judged = cls.startswith("Live")
                rows.append([d["name"], cls, st["packets"], st["intervals"], st["avg"], st["min"], st["max"],
                             "see Live sheet" if judged else NA, st["on_time"] if judged else NA, st["delayed"] if judged else NA,
                             st["gaps"] if judged else NA, st["missing"] if judged else NA])
        f, l = s.table(["Dataset", "Class", "Packets", "Intervals", "Avg (s)", "Min (s)", "Max (s)", "Expected interval", "On time", "Delayed",
                        "Gaps", "Missing packets"], rows, {2: INT, 3: INT, 4: DEC, 5: DEC, 6: DEC, 8: INT, 9: INT, 10: INT, 11: INT})
        cf_missing(s.ws, f"L{f}:L{l}")
        s.note("Expected interval is only judged for the live stream; history / alert / health intervals are informational (no expectation).")
        s.row += 1
        s.heading("B. Detected gaps in the live stream (gap > gap_factor x expected interval)")
        g = []
        for d in self.ds:
            for x in d["overall"]["loss"]["gaps"]:
                g.append([d["name"], self.u(x["from"]), self.i(x["from"]), self.u(x["to"]), self.i(x["to"]), x["gap_s"], x["expected"], x["missing"],
                          x["recovered"], x["covered"], x["unrecovered"], x["history_in_gap"], x["alert_or_health_in_gap"], x["frame_from"] or NA, x["frame_to"] or NA])
        if g:
            f, l = s.table(["Dataset", "Gap start UTC", "Gap start IST", "Gap end UTC", "Gap end IST", "Gap (s)", "Expected interval (s)", "Missing packets",
                            "Recovered by history", "Covered by alert/health", "Unrecovered", "History packets inside gap", "Alert/health packets inside gap", "Frame before", "Frame after"],
                           g, {1: DT, 2: DT, 3: DT, 4: DT, 5: INT, 6: INT, 7: INT, 8: INT, 9: INT, 10: INT, 11: INT, 12: INT})
            cf_missing(s.ws, f"H{f}:H{l}")
            cf_missing(s.ws, f"K{f}:K{l}")
            s.note("'Alert/health packets inside gap': alerts are not counted as live packets (per the rules), but a periodic slot may have been used by one - check before judging.")
        else:
            s.note("No gaps detected (or N/A - see Live Packet Analysis).", "375623")
        s.row += 1
        s.heading("C. Every consecutive interval (filter by Dataset / Class / Status)")
        dr = []
        for d in self.ds:
            a = d["overall"]
            for cls, rws in (("Live (periodic)", a["live"]["rows"]), ("History", a["history"]["rows"]),
                             ("Alert", a["other_series"]["Alert"]), ("Health (live + history)", a["other_series"]["Health (live + history)"])):
                for r in rws:
                    p = r["packet"]
                    dr.append([d["name"], cls, r["seq"], self.date_in_tz(p.ts_utc), self.u(p.ts_utc), self.i(p.ts_utc), p.frame_no if p.frame_no is not None else NA,
                               "Initial" if r["interval"] is None else r["interval"], r["expected"] or NA, r["status"], r["missing"] if r["status"] == "Gap" else NA])
        if len(dr) > DETAIL_LIMIT:
            total = len(dr)
            dr = [r for r in dr if r[9] not in ("On time", "Initial", "-")]
            s.note(f"{total:,} intervals in total - too many to list: only exceptions (Delayed / Gap / Mode change / Time jump / not judged) are listed below "
                   f"({len(dr):,}). All statistics above use every interval.", "C00000")
        dr = dr[:MAX_ROWS]
        f, l = s.table(["Dataset", "Class", "Packet #", f"Date ({self.meta['date_tz']})", "Timestamp UTC", "Timestamp IST", "Frame no.", "Interval (s)",
                        "Expected (s)", "Status", "Missing packets"], dr, {3: "yyyy-mm-dd", 4: DT, 5: DT, 7: INT, 8: INT, 10: INT}, filt=True, bulk=True)
        if _valid(f"J{f}:J{l}"):
            s.ws.conditional_formatting.add(f"J{f}:J{l}", CellIsRule(operator="equal", formula=['"Gap"'], fill=fill(RED), font=Font(bold=True, color="9C0006")))
            s.ws.conditional_formatting.add(f"J{f}:J{l}", CellIsRule(operator="equal", formula=['"Delayed"'], fill=fill(AMBER)))
        s.finish("A4")

    # ---- sheet 7
    def loss(self, wb):
        s = Sheet(wb, "Packet Loss Analysis", "Packet Loss Analysis",
                  "Loss % = Missing / Expected x 100.  Expected = unique received + missing (cross-checked against span / interval).  N/A = not reliably determinable.")
        s.heading("A. Count reconciliation (what each number means)")
        names = [d["name"] for d in self.ds]
        c = lambda d: d["overall"]["counts"]
        lo = lambda d: d["overall"]["loss"]
        rows = [
            ["Actual packet count (all valid data packets, incl. duplicates)"] + [c(d)["received"] for d in self.ds],
            ["Duplicate packet count"] + [c(d)["duplicates"] for d in self.ds],
            ["Unique packet count"] + [c(d)["unique"] for d in self.ds],
            ["Unique periodic live packets (basis of expectation)"] + [lo(d)["received"] for d in self.ds],
            ["Expected live packets"] + [lo(d)["expected"] for d in self.ds],
            ["Expected live packets - cross-check floor(span / interval) + 1"] + [lo(d)["span_expected"] for d in self.ds],
            ["Missing live packets"] + [lo(d)["missing"] if lo(d)["expected"] != NA else NA for d in self.ds],
            ["Recovered later by history packets"] + [lo(d)["recovered"] if lo(d)["expected"] != NA else NA for d in self.ds],
            ["Covered by alert / health packets generated inside the gaps"] + [lo(d)["covered"] if lo(d)["expected"] != NA else NA for d in self.ds],
            ["Unrecovered missing packets"] + [lo(d)["unrecovered"] if lo(d)["expected"] != NA else NA for d in self.ds],
            ["Packet loss % (live stream)"] + [lo(d)["loss"] for d in self.ds],
            ["Net packet loss % (after history recovery)"] + [lo(d)["net_loss"] for d in self.ds],
            ["Why N/A (if any)"] + [lo(d)["reason"] or "-" for d in self.ds]]
        f, l = s.table(["Item"] + names, rows)
        for k, r in enumerate(rows):
            for j in range(len(self.ds)):
                cell = s.ws.cell(f + k, 2 + j)
                cell.number_format = PCT if "loss %" in r[0] else INT
                cell.alignment = Alignment(horizontal="center", wrap_text=True)
        last_col = get_column_letter(1 + len(self.ds))
        cf_dup(s.ws, f"B{f + 1}:{last_col}{f + 1}")
        cf_missing(s.ws, f"B{f + 6}:{last_col}{f + 6}")
        cf_missing(s.ws, f"B{f + 9}:{last_col}{f + 11}")
        s.note("Alert, health and history packets are excluded from the live packet count. History is never counted as a missing live packet.")
        s.note("'Covered by alert/health': periodic slots inside a gap that are occupied by alert / health packets (device sends them instead of the periodic packet). "
               "Switch off with config.json -> interval_analysis -> alert_packets_cover_live_slots = false. Section B (frame counter) is the independent check.")
        s.row += 1
        s.heading("B. Frame-number (sequence) check - all packet types, live + history, unique frame numbers")
        fr = lambda d: d["overall"]["frame"]
        rows = [["Frame numbers: first"] + [fr(d)["first"] for d in self.ds], ["Frame numbers: last"] + [fr(d)["last"] for d in self.ds],
                ["Distinct frame numbers received"] + [fr(d)["unique_frames"] for d in self.ds], ["Counter step (most common delta)"] + [fr(d)["step"] for d in self.ds],
                ["Expected frame numbers in range"] + [fr(d)["expected"] for d in self.ds], ["Missing frame numbers"] + [fr(d)["missing"] for d in self.ds],
                ["Frame-counter loss %"] + [fr(d)["loss"] for d in self.ds], ["Out-of-step jumps (counter reset / restart?)"] + [fr(d)["out_of_step"] for d in self.ds],
                ["Why N/A (if any)"] + [fr(d)["reason"] or "-" for d in self.ds]]
        f, l = s.table(["Item"] + names, rows)
        for k, r in enumerate(rows):
            for j in range(len(self.ds)):
                cell = s.ws.cell(f + k, 2 + j)
                cell.number_format = PCT if "loss %" in r[0] else INT
                cell.alignment = Alignment(horizontal="center", wrap_text=True)
        cf_missing(s.ws, f"B{f + 5}:{last_col}{f + 6}")
        s.row += 1
        s.heading("C. Date-wise loss (live stream and frame counter)")
        dr = []
        for d in self.ds:
            for day, a in d["daily"].items():
                x, y = a["loss"], a["frame"]
                dr.append([d["name"], day, a["counts"]["received"], a["counts"]["duplicates"], a["counts"]["unique"], x["expected"],
                           x["missing"] if x["expected"] != NA else NA, x["recovered"] if x["expected"] != NA else NA,
                           x["covered"] if x["expected"] != NA else NA, x["unrecovered"] if x["expected"] != NA else NA, x["loss"], x["net_loss"], y["missing"], y["loss"]])
        f, l = s.table(["Dataset", "Date", "Actual packets", "Duplicates", "Unique packets", "Expected live", "Missing live", "Recovered by history",
                        "Covered by alert/health", "Unrecovered", "Loss %", "Net loss %", "Missing frames", "Frame loss %"], dr,
                       {1: "yyyy-mm-dd", 2: INT, 3: INT, 4: INT, 5: INT, 6: INT, 7: INT, 8: INT, 9: INT, 10: PCT, 11: PCT, 12: INT, 13: PCT}, filt=False)
        cf_missing(s.ws, f"G{f}:G{l}")
        cf_missing(s.ws, f"J{f}:N{l}")
        cf_dup(s.ws, f"D{f}:D{l}")
        s.heading("D. Frame-number gaps (largest first, max 500)")
        gl = []
        for d in self.ds:
            for a, b, m in sorted(d["overall"]["frame"]["gaps"], key=lambda g: -g[2])[:500]:
                gl.append([d["name"], a, b, m])
        if gl:
            f, l = s.table(["Dataset", "Frame before", "Frame after", "Missing frame numbers"], gl, {1: INT, 2: INT, 3: INT})
            cf_missing(s.ws, f"D{f}:D{l}")
        else:
            s.note("No frame-number gaps found (or N/A).")
        s.widths[1] = 58
        s.finish("A4")

    # ---- sheet 8
    def raw(self, wb):
        heads = ["Dataset", "Source file", "Line", "Arrival #", "Record status", "Reason", "Frame header", "Packet type", "Alert ID", "Alert name", "Category",
                 "Live/History flag", f"Date ({self.meta['date_tz']})", "Timestamp UTC", "Timestamp IST", "Platform time 1 (IST)", "Platform time 2 (IST)",
                 "Frame no.", "Mode value", "IMEI", "Duplicate", "Date filter", "Raw frame"]

        def rows():
            for d in self.ds:
                for p in sorted(d["packets"], key=lambda p: (p.source, p.line_no, p.order)):
                    ok = p.status == "valid" and p.role == "packet"
                    st = "settings" if p.role == "settings" and p.status == "valid" else p.status
                    yield [d["name"], p.source, p.line_no, p.order + 1, st, p.reason or "-", p.header, p.packet_type or NA,
                           p.alert_id if p.alert_id is not None else NA, p.alert_name or NA, p.category or NA, p.live_history or NA,
                           self.date_in_tz(p.ts_utc), self.u(p.ts_utc), self.i(p.ts_utc),
                           self.i(p.platform_time_1) if p.platform_time_1 else NA, self.i(p.platform_time_2) if p.platform_time_2 else NA,
                           p.frame_no if p.frame_no is not None else NA, p.mode or NA, p.imei or NA, "YES" if p.duplicate else "no",
                           "excluded" if p.filtered else "in range" if ok else "-", p.raw]

        allrows = list(rows())
        chunks = [allrows[i:i + MAX_ROWS] for i in range(0, max(len(allrows), 1), MAX_ROWS)]
        for k, chunk in enumerate(chunks):
            name = "Raw Data Details" if k == 0 else f"Raw Data Details ({k + 1})"
            sub = "Every record found in the input files, with extracted fields. Original frame text is kept for traceability."
            if len(chunks) > 1:
                sub += f"  Part {k + 1} of {len(chunks)} (Excel sheet row limit)."
            s = Sheet(wb, name, "Raw Data Details", sub)
            s.row = 3
            s.table(heads, chunk, filt=True, bulk=True)
            ws = s.ws
            n = len(chunk) + 3
            if chunk:
                ws.conditional_formatting.add(f"E4:E{n}", CellIsRule(operator="equal", formula=['"invalid"'], fill=fill(RED)))
                ws.conditional_formatting.add(f"U4:U{n}", CellIsRule(operator="equal", formula=['"YES"'], fill=fill(AMBER)))
            s.widths[23] = 70
            s.widths[6] = 36
            s.finish("C4")
