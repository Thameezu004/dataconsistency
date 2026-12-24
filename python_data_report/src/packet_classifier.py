"""Assign live / history / alert categories, alert names, arrival order and duplicate flags."""


def apply_file_order(packets, mode="auto"):
    """Set Packet.order = arrival order.  Platform exports are often newest-first; 'auto' detects that from the timestamps."""
    if not packets:
        return
    mode = (mode or "auto").lower()
    newest_first = mode == "newest_first"
    if mode == "auto":
        stamps = [p.platform_time_2 or p.ts_utc for p in packets if (p.platform_time_2 or p.ts_utc)]
        if len(stamps) > 1:
            newest_first = stamps[0] > stamps[-1]
    seq = list(reversed(packets)) if newest_first else packets
    for i, p in enumerate(seq):
        p.order = i


def classify(packets, cls_cfg, alert_names):
    live, hist = set(cls_cfg["live_values"]), set(cls_cfg["history_values"])
    periodic, health = set(cls_cfg["periodic_types"]), set(cls_cfg["health_types"])
    for p in packets:
        if p.status != "valid" or p.role != "packet":
            continue
        if p.packet_type in periodic:
            p.kind = "periodic"
        elif p.packet_type in health:
            p.kind = "health"
        elif p.packet_type:
            p.kind = "alert"
        else:
            p.kind = "other"
        if p.kind == "alert":
            p.category = "alert"
            p.alert_name = alert_names.get(p.alert_id) or "Unmapped (add to alert_map.json)"
        elif p.live_history in live:
            p.category = "live"
        elif p.live_history in hist:
            p.category = "history"
        else:
            p.category = "unclassified"
            p.notes.append("type / live-history flag not identifiable")


def mark_duplicates(packets):
    """First occurrence is kept; later identical packets (same imei, frame, time, type, alert, L/H) are flagged."""
    seen = set()
    for p in sorted((p for p in packets if p.status == "valid" and p.role == "packet" and p.ts_utc), key=lambda p: (p.source, p.order)):
        key = (p.imei, p.frame_no, p.ts_utc, p.packet_type, p.alert_id, p.live_history)
        if p.frame_no is None:
            key += (p.raw,)
        if key in seen:
            p.duplicate = True
        else:
            seen.add(key)
