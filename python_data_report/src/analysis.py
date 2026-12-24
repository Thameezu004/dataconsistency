"""Orchestration: raw files -> parsed packets -> per-dataset / per-date analysis results."""
import collections
import os

from . import data_loader, date_filter
from .alert_analyzer import alerts_by_date, analyze_alerts, load_alert_names
from .history_analyzer import analyze_history
from .interval_analyzer import analyze_series, resolve_expected, stats
from .live_analyzer import analyze_live
from .operating_intervals import analyze_source, protocol_for
from .packet_classifier import apply_file_order, classify, mark_duplicates
from .packet_loss_analyzer import frame_loss, live_gap_loss, overall_status
from .packet_parser import FrameParser, tz_of
from .time_sanity import find_clock_resets
from .timestamp_analyzer import date_of, span


def analyze_period(pk, exp_map, cfg):
    """pk: usable packets of one period (duplicates included, flagged)."""
    unique = [p for p in pk if not p.duplicate]
    dups = [p for p in pk if p.duplicate]
    bad = [p for p in unique if p.bad_time]                       # wrong device clock: counted, but not used for any time-based figure
    timed = [p for p in unique if not p.bad_time]
    fl = frame_loss(unique, cfg.get("frame_step_override"))
    step = fl["step"] if fl["step"] != "N/A" else None
    live = analyze_live(timed, exp_map, cfg["interval_analysis"])
    hist = analyze_history(timed, [p for p in dups if not p.bad_time], exp_map, cfg["interval_analysis"], step)
    hist_periodic = [p for p in timed if p.category == "history" and p.kind == "periodic"]
    loss = live_gap_loss(live["rows"], hist_periodic, timed, cfg["interval_analysis"].get("alert_packets_cover_live_slots", True), wrong_clock=bad)
    alerts_u = [p for p in unique if p.category == "alert"]
    other_series = {
        "Alert": analyze_series([p for p in alerts_u if not p.bad_time], exp_map, cfg["interval_analysis"], judge=False),
        "Health (live + history)": analyze_series([p for p in timed if p.kind == "health"], exp_map, cfg["interval_analysis"], judge=False),
    }
    sp = span([p for p in pk if not p.bad_time])
    counts = {
        "received": len(pk), "unique": len(unique), "duplicates": len(dups),
        "live": sum(1 for p in unique if p.category == "live"),
        "history": sum(1 for p in unique if p.category == "history"),
        "alert": len(alerts_u),
        "alert_live": sum(1 for p in alerts_u if p.live_history == "L"),
        "alert_history": sum(1 for p in alerts_u if p.live_history == "H"),
        "unclassified": sum(1 for p in unique if p.category == "unclassified"),
        "wrong_clock": len(bad),
        "periodic": sum(1 for p in unique if p.kind == "periodic"),
        "health": sum(1 for p in unique if p.kind == "health"),
    }
    return {"span": sp, "counts": counts, "live": live, "history": hist, "alerts": analyze_alerts(pk), "frame": fl, "loss": loss,
            "other_series": other_series, "unique_packets": unique}


def build_dataset(name, packets, exp_info, cfg, tz_minutes, processing, protocols=None):
    usable = [p for p in packets if p.usable]
    unique0 = [p for p in usable if not p.duplicate]
    live_periodic = [p for p in unique0 if p.category == "live" and p.kind == "periodic"]
    exp_map, warnings = exp_info
    overall = analyze_period(usable, exp_map, cfg)
    by_date = collections.defaultdict(list)
    for p in (q for q in usable if not q.bad_time):
        by_date[date_of(p.ts_utc, tz_minutes)].append(p)
    daily = {d: analyze_period(ps, exp_map, cfg) for d, ps in sorted(by_date.items())}
    tj = overall["live"]["stats"]["time_jumps"] + overall["history"]["stats"]["time_jumps"]
    if tj:
        warnings = warnings + [f"{tj} interval(s) longer than {cfg['interval_analysis']['time_jump_seconds']}s treated as time jumps (e.g. RTC default date) - not judged, excluded from averages"]
    st, reasons = overall_status(overall["loss"], overall["frame"], overall["counts"]["duplicates"],
                                 processing["invalid"] + processing["unclassified"])
    imeis = sorted({p.imei for p in packets if p.status == "valid" and p.role == "packet" and p.imei})
    oi = cfg.get("operating_intervals") or {}
    operating = []
    if oi.get("enabled", True):
        by_src, all_src = collections.defaultdict(list), collections.defaultdict(list)
        for p in packets:
            all_src[p.source].append(p)
        for p in usable:
            if not p.duplicate and not p.bad_time:
                by_src[p.source].append(p)
        for src in sorted(all_src):
            op = analyze_source(by_src.get(src, []), src, (protocols or {}).get(src, oi.get("default_protocol", "AIS140")), oi,
                                cfg["interval_analysis"].get("time_jump_seconds", 86400))
            allp = all_src[src]
            op["processing"] = processing_summary(allp, sum(1 for p in allp if p.filtered))
            op["received"] = sum(1 for p in allp if p.usable and not p.duplicate)          # valid, unique data packets = 'Total packets received'
            op["wrong_clock"] = sum(1 for p in allp if p.usable and not p.duplicate and p.bad_time)
            operating.append(op)
    return {"name": name, "imeis": imeis, "operating": operating, "packets": packets, "usable": usable, "expected_map": exp_map, "warnings": warnings,
            "overall": overall, "daily": daily, "alerts_by_date": alerts_by_date(usable, tz_minutes),
            "status": st, "status_reasons": reasons, "processing": processing}


def processing_summary(packets, filtered_out, unsupported=0):
    c = collections.Counter()
    reasons = collections.Counter()
    for p in packets:
        if p.status == "invalid":
            c["invalid"] += 1
            reasons[p.reason.split(" (")[0] if p.reason.startswith("wrong field") else p.reason] += 1
        elif p.status == "skipped":
            c["skipped"] += 1
            reasons[p.reason] += 1
        elif p.role == "settings":
            c["settings"] += 1
        elif p.duplicate:
            c["duplicates"] += 1
        if p.status == "valid" and p.role == "packet":
            c["parsed"] += 1
            if p.category == "unclassified":
                c["unclassified"] += 1
    return {"total_records": len(packets), "parsed": c["parsed"], "invalid": c["invalid"], "skipped": c["skipped"] + c["settings"],
            "skipped_other": c["skipped"], "settings": c["settings"], "duplicates": c["duplicates"],
            "unclassified": c["unclassified"], "filtered_out": filtered_out, "reasons": dict(reasons)}


def run_analysis(cfg, base_dir, d_from=None, d_to=None, merge=None, tz_name=None, input_dir=None, network=None):
    """-> dict with datasets, meta.  Raises FileNotFoundError / ValueError for unusable setups."""
    import json
    if network is not None and network not in ("2G", "4G"):
        raise ValueError("Choose 2G or 4G.")
    parser_cfg = json.load(open(os.path.join(base_dir, cfg["parser_config"]), encoding="utf-8"))
    alert_names = load_alert_names(json.load(open(os.path.join(base_dir, cfg["alert_map"]), encoding="utf-8")))
    tz_table = cfg["display_timezones"]
    tz_name = tz_name or cfg["date_timezone"]
    tz_minutes = int(tz_of(tz_name, tz_table).utcoffset(None).total_seconds() // 60)
    files, unsupported = data_loader.discover(input_dir or os.path.join(base_dir, cfg["input_dir"]))
    if not files:
        raise FileNotFoundError("no supported raw data files in the input folder (supported: .txt .log .csv .tsv .xlsx .xlsm)"
                                + (f"; ignored unsupported: {[os.path.basename(u) for u in unsupported]}" if unsupported else ""))
    parser = FrameParser(parser_cfg, tz_table)
    merge = (cfg.get("dataset_mode") == "merged") if merge is None else merge
    per_file, protocols = [], {}
    for f in files:
        recs = data_loader.load_file(f, parser_cfg["tsv_columns"])
        src = os.path.basename(f)
        protocols[src] = protocol_for(src, {r.text.split(",", 1)[0] for r in recs}, cfg.get("operating_intervals") or {})
        pk = [parser.parse(r, protocols[src]) for r in recs]
        if network is not None:
            for packet, record in zip(pk, recs):
                platform_imei = record.meta.get("imei", "")
                if not packet.imei and platform_imei.isdigit() and len(platform_imei) == 15:
                    packet.imei = platform_imei
        per_file.append((src, pk))
    if network is not None:
        devices = {p.imei for _, packets in per_file for p in packets if p.usable and p.imei}
        if not devices:
            raise ValueError("No device IMEI found in the selected data. Check the packet or IMEI column.")
        if len(devices) > 1:
            raise ValueError("The selected files contain multiple IMEIs. Select one device per network report.")
    for _, pk in per_file:
        usable = [p for p in pk if p.status == "valid" and p.role == "packet"]
        apply_file_order(usable, cfg.get("file_order", "auto"))
    groups = [("All files (merged)", [p for _, pk in per_file for p in pk])] if merge else per_file
    datasets = []
    for name, pk in groups:
        classify(pk, parser_cfg["classification"], alert_names)
        mark_duplicates(pk)
        resets = find_clock_resets(pk, cfg["interval_analysis"].get("time_jump_seconds", 86400)) if cfg.get("clock_reset_detection", True) else []
        removed = date_filter.apply_filter(pk, tz_minutes, d_from, d_to)
        proc = processing_summary(pk, removed)
        live_periodic = [p for p in pk if p.usable and not p.bad_time and not p.duplicate and p.category == "live" and p.kind == "periodic"]
        exp_info = resolve_expected(pk, live_periodic, parser_cfg, cfg.get("expected_interval_override"))
        ds = build_dataset(name, pk, exp_info, cfg, tz_minutes, proc, protocols)
        ds["clock_resets"] = resets
        datasets.append(ds)
    meta = {"files": [name for name, _ in per_file], "unsupported": [os.path.basename(u) for u in unsupported],
            "date_range": date_filter.describe(d_from, d_to), "date_tz": tz_name, "tz_minutes": tz_minutes,
            "merged": merge, "classification": parser_cfg["classification"], "d_from": d_from, "d_to": d_to,
            "packet_id_names": json.load(open(os.path.join(base_dir, cfg["alert_map"]), encoding="utf-8")).get("non_alert_ids", {})}
    if network is not None:
        meta["network"] = network
    return {"datasets": datasets, "meta": meta}
