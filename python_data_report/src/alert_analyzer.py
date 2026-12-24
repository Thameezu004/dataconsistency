"""Alert statistics by alert id + alert name (names come from alert_map.json, never from assumptions)."""
import collections

from .timestamp_analyzer import date_of


def load_alert_names(alert_map):
    return {int(k): v for k, v in alert_map.get("alerts", {}).items() if str(k).isdigit()}


def analyze_alerts(pk):
    """pk: usable packets (duplicates included, flagged).  -> list of rows sorted by alert id."""
    groups = collections.defaultdict(list)
    for p in pk:
        if p.category == "alert":
            groups[(p.alert_id, p.alert_name)].append(p)
    rows = []
    for (aid, name), ps in groups.items():
        uniq = [p for p in ps if not p.duplicate]
        ts = sorted(p.ts_utc for p in uniq if not p.bad_time)
        rows.append({
            "alert_id": aid if aid is not None else "N/A", "name": name,
            "types": ", ".join(sorted({p.packet_type for p in ps if p.packet_type})),
            "live": sum(1 for p in uniq if p.live_history == "L"),
            "history": sum(1 for p in uniq if p.live_history == "H"),
            "other": sum(1 for p in uniq if p.live_history not in ("L", "H")),
            "total": len(uniq), "duplicates": len(ps) - len(uniq),
            "first": ts[0] if ts else None, "last": ts[-1] if ts else None,
        })
    return sorted(rows, key=lambda r: (r["alert_id"] == "N/A", r["alert_id"] if r["alert_id"] != "N/A" else 0, r["name"]))


def alerts_by_date(pk, tz_minutes):
    by = collections.defaultdict(list)
    for p in pk:
        if p.category == "alert" and p.ts_utc and not p.bad_time:
            by[date_of(p.ts_utc, tz_minutes)].append(p)
    out = []
    for d in sorted(by):
        for r in analyze_alerts(by[d]):
            out.append({"date": d, **r})
    return out
