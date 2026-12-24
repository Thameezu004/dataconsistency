"""Configurable frame parser.  Layouts live in parser_config.json; nothing protocol specific is hard-coded here."""
from datetime import datetime, timedelta, timezone

from .models import Packet


def tz_of(name, table):
    if name not in table:
        raise ValueError(f"unknown timezone '{name}' (define it in config.json -> display_timezones)")
    return timezone(timedelta(minutes=table[name]))


def _field(fields, idx):
    try:
        v = fields[idx].strip()
    except IndexError:
        return None
    return v or None


class FrameParser:
    def __init__(self, parser_cfg, tz_table):
        self.cfg = parser_cfg
        self.tz = tz_table
        self.formats = {}
        for f in parser_cfg["formats"]:
            self.formats.setdefault(f["header"], []).append(f)
        self.tsv_tz = tz_of(parser_cfg.get("tsv_timezone", "UTC"), tz_table)
        self.tsv_fmt = parser_cfg.get("tsv_time_format", "%Y-%m-%d %H:%M:%S")

    def _platform_time(self, s):
        try:
            return datetime.strptime(s, self.tsv_fmt).replace(tzinfo=self.tsv_tz).astimezone(timezone.utc)
        except (ValueError, TypeError):
            return None

    def _format(self, header, protocol):
        cands = self.formats.get(header)
        if not cands:
            return None
        return next((f for f in cands if f.get("protocol") == protocol), None) or next((f for f in cands if "protocol" not in f), cands[0])

    def parse(self, rec, protocol=None):
        p = Packet(source=rec.source, line_no=rec.line_no, order=rec.order, raw=rec.text)
        p.platform_time_1 = self._platform_time(rec.meta.get("platform_time_1"))
        p.platform_time_2 = self._platform_time(rec.meta.get("platform_time_2"))
        text = rec.text
        p.header = text.split(",", 1)[0]
        fmt = self._format(p.header, protocol)
        if fmt is None:
            p.role, p.status, p.reason = "unknown", "invalid", f"unrecognised frame header '{p.header[:12]}'"
            return p
        p.fmt, p.role = fmt["name"], fmt["role"]
        p.protocol = fmt.get("protocol", protocol or "")
        if "*" not in text:
            p.status, p.reason = "invalid", "incomplete frame (no closing '*', truncated or wrapped)"
            return p
        body = text[: text.index("*") + 1]          # anything after the first '*' is not part of the frame
        p.fields = body[:-1].split(",")
        if p.role == "other":
            p.status, p.reason = "skipped", f"{fmt['name']}: not a data packet"
            return p
        fc = fmt.get("field_count")
        if fc and len(p.fields) != fc:
            p.status, p.reason = "invalid", f"wrong field count {len(p.fields)} (expected {fc})"
            return p
        mf = fmt.get("min_fields")
        if mf and len(p.fields) < mf:
            p.status, p.reason = "invalid", f"too few fields {len(p.fields)} (at least {mf} expected)"
            return p
        f = fmt.get("fields", {})
        p.imei = _field(p.fields, f["imei"]) if "imei" in f else None
        if p.role == "settings":
            return p
        p.packet_type = _field(p.fields, f["packet_type"]) if "packet_type" in f else None
        a = _field(p.fields, f["alert_id"]) if "alert_id" in f else None
        p.alert_id = int(a) if a and a.isdigit() else None
        lh = _field(p.fields, f["live_history"]) if "live_history" in f else None
        p.live_history = lh.upper() if lh else None
        p.mode = _field(p.fields, f["mode"]) if "mode" in f else None
        p.main_power = _field(p.fields, f["main_power"]) if "main_power" in f else None
        p.ext_battery_v = _field(p.fields, f["ext_battery_v"]) if "ext_battery_v" in f else None
        p.heading = _field(p.fields, f["heading"]) if "heading" in f else None
        fr = _field(p.fields, f["frame_no"]) if "frame_no" in f else None
        p.frame_no = int(fr) if fr and fr.isdigit() else None
        d, t = _field(p.fields, f.get("date", 0)), _field(p.fields, f.get("time", 0))
        try:
            tzinfo = tz_of(fmt.get("timestamp_timezone", "UTC"), self.tz)
            p.ts_utc = datetime.strptime(d + t, fmt["date_format"] + fmt["time_format"]).replace(tzinfo=tzinfo).astimezone(timezone.utc)
        except (ValueError, TypeError):
            p.status, p.reason = "invalid", f"invalid timestamp date='{d}' time='{t}'"
        return p
