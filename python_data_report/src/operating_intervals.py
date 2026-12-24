"""Operating-interval data consistency (Active / Normal / Standby) over the WHOLE file, first packet to last packet.

1. Timeline.  Every readable packet of the file (normal, alert, health ... any type, duplicates and wrong-clock packets excluded) is put in device-time
   order.  The time between consecutive packets is measured over the complete file.
2. Operating state of EVERY packet comes from its own fields (never from neighbours or from the expected interval):

       Active   ignition = 1, main power = 1, external battery  > ext_battery_active_above_v (1.0 V)
       Normal   ignition = 0, main power = 1, external battery  > ext_battery_active_above_v (1.0 V)
       Standby  ignition = 0, main power = 0, external battery == standby_ext_battery_v        (0.0 V, internal battery)
       anything else          -> "Unclassified"   (valid fields, no matching combination)
       unreadable fields      -> "Invalid state"  (field missing / not a number / ignition or power not 0 or 1)

   An interval = a run of consecutive packets with the same state, from its first packet to its last packet.  Unclassified / invalid packets and
   time jumps (> time_jump_seconds) end an interval.  So the intervals cover the file from the first to the last packet; the only time not inside an
   interval is the time between the last packet of one interval and the first packet of the next.
3. Normal (periodic NR) packets inside an interval are sorted into
       regular      fills the next slot of the expected interval (10 / 120 / 600 s)
       angle-based  Active interval only: arrives <= max_seconds_after_previous (default 2 s) after the previous normal packet AND the heading changed
                    by >= min_heading_change_degrees (default 30, circular) - both conditions together.  A packet with the SAME timestamp
                    (e.g. the history copy of a live packet) is never an angle packet: the firmware sends at most one packet per second.  This mirrors the firmware: every second it
                    compares the heading with the previous second and sends an extra packet (and restarts the send timer) when the change >= threshold.
       extra        arrives less than half an interval after the last packet that restarted the timer but is NOT a confirmed turn (e.g. a 1 s packet
                    without heading change).  Never counted as received, never hides a loss.
   Slot logic (iv = expected interval, tol = tolerance): `ref` = last regular or angle-based packet; for the next packet g = t - ref, k = floor(g/iv + 0.5);
       k >= 1  fills slot +k and k-1 slots were skipped (lost).  |g - k*iv| <= k*tol is on time, otherwise only 'outside tolerance' (late/early) - never missing.
   Expected = 1 + sum(k), Received = regular packets, Missing = Expected - Received, Loss % = Missing / Expected.
   Expected interval unknown (e.g. Standby on a server with no configured value) -> Expected / Missing / Loss are 'N/A', never guessed.
4. Alert and health packets are not normal packets: they are counted per interval and in the packet reconciliation, but never as received / missing slots.
"""
import collections
import fnmatch
import re

NA = "N/A"
STATES = ("Active", "Normal", "Standby")
ODD = ("Unclassified", "Invalid state")
DEFAULT_ANGLE = {"enabled": True, "min_heading_change_degrees": 30, "max_seconds_after_previous": 2, "states": ["Active"]}


def ip_label(source, oi_cfg=None):
    """Server label of an input file: config 'ip_by_file' patterns first, otherwise 'ip<number>' found anywhere in the file name."""
    for pat, ip in ((oi_cfg or {}).get("ip_by_file") or {}).items():
        if fnmatch.fnmatch((source or "").lower(), pat.lower()):
            return ip
    m = re.search(r"(?i)(?<![a-z0-9])ip[\s_-]*0*(\d+)(?!\d)", source or "")
    return f"IP{m.group(1)}" if m else None


def protocol_for(source, records_headers, oi_cfg):
    """Protocol of one input file: explicit pattern in config -> '$NMP' header means NSOP -> default."""
    for pat, proto in (oi_cfg.get("protocol_by_file") or {}).items():
        if fnmatch.fnmatch(source.lower(), pat.lower()):
            return proto
    if "$NMP" in records_headers:
        return "NSOP"
    return oi_cfg.get("default_protocol", "AIS140")


def classify_state(p, oi_cfg):
    """-> (state, reason).  state in STATES / 'Unclassified' / 'Invalid state'."""
    ign, pwr, v = p.mode, p.main_power, p.ext_battery_v
    if ign not in ("0", "1") or pwr not in ("0", "1"):
        return "Invalid state", f"ignition='{ign}' main power='{pwr}' (expected 0 or 1)"
    try:
        volt = float(v)
    except (TypeError, ValueError):
        return "Invalid state", f"external battery voltage='{v}' is not a number"
    hi, lo = float(oi_cfg.get("ext_battery_active_above_v", 1.0)), float(oi_cfg.get("standby_ext_battery_v", 0.0))
    if ign == "1" and pwr == "1" and volt > hi:
        return "Active", ""
    if ign == "0" and pwr == "1" and volt > hi:
        return "Normal", ""
    if ign == "0" and pwr == "0" and abs(volt - lo) < 0.05:
        return "Standby", ""
    return "Unclassified", f"ignition={ign}, main power={pwr}, external battery={volt:g} V matches no operating interval"


def expected_seconds(state, ip, oi_cfg):
    e = (oi_cfg.get("expected_seconds") or {}).get(state)
    if isinstance(e, dict):
        e = e.get(ip) if ip else None
    return e if isinstance(e, (int, float)) and e > 0 else None


def heading_change(a, b):
    """Smallest angle between two headings in degrees (359 -> 1 is 2), None when either heading is missing / not a number."""
    try:
        d = abs(float(a) - float(b)) % 360
    except (TypeError, ValueError):
        return None
    return min(d, 360 - d)


def role_of(p, wanted):
    if p.kind == "alert":
        return "alert"
    if p.kind == "health":
        return "health"
    if p.kind == "periodic":
        return "normal" if p.live_history in wanted else "normal_skipped"
    return "other"


def _segment_stats(pks, state, iv, tol, wanted, angle):
    """pks: all packets of one interval in time order (any packet type)."""
    first, last = pks[0], pks[-1]
    roles = [role_of(p, wanted) for p in pks]
    normals = [p for p, r in zip(pks, roles) if r == "normal"]
    seg = {"start": first.ts_utc, "end": last.ts_utc, "duration_s": (last.ts_utc - first.ts_utc).total_seconds(), "packets": len(pks),
           "alert": roles.count("alert"), "health": roles.count("health"), "other": roles.count("other"), "normal_skipped": roles.count("normal_skipped"),
           "live": sum(1 for p in normals if p.live_history == "L"), "history": sum(1 for p in normals if p.live_history == "H"),
           "frame_from": first.frame_no, "frame_to": last.frame_no,
           "regular": 0, "angle": 0, "extra": 0, "expected": NA, "received": NA, "missing": NA, "loss": NA, "outside_tol": NA, "largest_gap_s": NA}
    if not normals:
        if iv:
            seg.update(expected=0, received=0, missing=0, outside_tol=0, largest_gap_s=0)
        return seg
    use_angle = angle.get("enabled", True) and state in angle.get("states", ["Active"])
    a_min, a_max = float(angle.get("min_heading_change_degrees", 30)), float(angle.get("max_seconds_after_previous", 2))
    ref = prev = normals[0]
    regular, n_angle, extra, outside, slots, largest = 1, 0, 0, 0, 0, 0.0
    for p in normals[1:]:
        dt_prev = (p.ts_utc - prev.ts_utc).total_seconds()
        turn = heading_change(prev.heading, p.heading) if use_angle and 0 < dt_prev <= a_max else None
        if turn is not None and turn >= a_min:
            n_angle += 1                                       # confirmed by time AND heading; the device restarts its send timer here
            ref = prev = p
            continue
        g = (p.ts_utc - ref.ts_utc).total_seconds()
        if iv:
            k = int(g / iv + 0.5)
            if k == 0:
                extra += 1                                     # too close to the previous packet and not a confirmed turn
                prev = p
                continue
            slots += k
            largest = max(largest, g)
            if abs(g - k * iv) > k * tol + 1e-9:
                outside += 1
        regular += 1
        ref = prev = p
    seg.update(regular=regular, angle=n_angle, extra=extra)
    if iv:
        expected = 1 + slots
        seg.update(expected=expected, received=regular, missing=expected - regular, loss=(expected - regular) / expected, outside_tol=outside,
                   largest_gap_s=largest if regular > 1 else 0)
    return seg


def analyze_source(packets, source, protocol, oi_cfg, time_jump_s=86400):
    """packets: unique, usable, trusted-time packets of ONE input file (every packet type).  -> dict with intervals, summary and reconciliation."""
    ip = ip_label(source, oi_cfg)
    tol = float(oi_cfg.get("tolerance_seconds", 2))
    use_hist = oi_cfg.get("count_history_packets", True)
    wanted = {"L", "H"} if use_hist else {"L"}
    angle = {**DEFAULT_ANGLE, **(oi_cfg.get("angle_based") or {})}
    pk = sorted(packets, key=lambda p: (p.ts_utc, p.frame_no if p.frame_no is not None else -1, p.order))
    segments, odd = [], collections.Counter()
    examples = collections.defaultdict(list)
    recon = collections.Counter()
    cur, cur_state = [], None

    def flush():
        if cur:
            iv = expected_seconds(cur_state, ip, oi_cfg)
            segments.append({"state": cur_state, "ip": ip, "interval_s": iv, **_segment_stats(cur, cur_state, iv, tol, wanted, angle)})

    for p in pk:
        state, why = classify_state(p, oi_cfg)
        if state in ODD:
            odd[(state, why, role_of(p, wanted))] += 1
            if len(examples[(state, why, role_of(p, wanted))]) < 5:
                examples[(state, why, role_of(p, wanted))].append(p.line_no)
        if cur and (state != cur_state or (p.ts_utc - cur[-1].ts_utc).total_seconds() > time_jump_s):
            flush()
            cur = []
        if not cur:
            cur_state = state
        cur.append(p)
        if state in ODD:                                       # an odd packet stands alone: slots are never bridged across it
            flush()
            cur = []
    flush()

    # ---- reconciliation of every packet read (each packet lands in exactly one category)
    for p in pk:
        r = role_of(p, wanted)
        if r == "normal" and classify_state(p, oi_cfg)[0] in ODD:
            r = "normal_odd_state"
        if r in ("alert", "health", "other", "normal_skipped", "normal_odd_state"):
            recon[r] += 1
    for s in segments:
        if s["state"] in STATES:
            recon[f"regular_{s['state']}"] += s["regular"]
            recon["angle"] += s["angle"]
            recon["extra"] += s["extra"]
    recon["read"] = len(pk)

    summary = []
    for st in STATES:
        ss = [s for s in segments if s["state"] == st]
        iv = expected_seconds(st, ip, oi_cfg)
        row = {"ip": ip, "state": st, "interval_s": iv, "segments": len(ss), "start": min((s["start"] for s in ss), default=None),
               "end": max((s["end"] for s in ss), default=None), "duration_s": sum(s["duration_s"] for s in ss), "packets": sum(s["packets"] for s in ss),
               "regular": sum(s["regular"] for s in ss), "angle": sum(s["angle"] for s in ss), "extra": sum(s["extra"] for s in ss),
               "alert": sum(s["alert"] for s in ss), "health": sum(s["health"] for s in ss),
               "live": sum(s["live"] for s in ss), "history": sum(s["history"] for s in ss)}
        if iv and ss:
            exp, rec = sum(s["expected"] for s in ss), sum(s["received"] for s in ss)
            row.update(expected=exp, received=rec, missing=exp - rec, loss=(exp - rec) / exp if exp else NA, outside_tol=sum(s["outside_tol"] for s in ss))
        elif iv:
            row.update(expected=0, received=0, missing=0, loss=NA, outside_tol=0)
        else:
            row.update(expected=NA, received=row["regular"] if ss else NA, missing=NA, loss=NA, outside_tol=NA)
        summary.append(row)

    return {"source": source, "ip": ip, "protocol": protocol, "tolerance_s": tol, "segments": segments, "summary": summary, "recon": dict(recon),
            "history_counted": use_hist, "angle_cfg": angle,
            "odd": [{"state": k[0], "reason": k[1], "kind": k[2], "packets": n, "lines": examples[k]} for k, n in sorted(odd.items())],
            "first": pk[0].ts_utc if pk else None, "last": pk[-1].ts_utc if pk else None}
