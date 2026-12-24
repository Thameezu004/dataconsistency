"""Expected / received / missing / duplicate / loss calculations.

Definitions (all on UNIQUE packets; duplicates are counted separately and never add to 'received'):
  live stream     periodic live packets (alerts, health and history excluded), judged per operating mode.
                  missing  = sum over time gaps larger than gap_factor x expected interval of  round(gap / interval) - 1
                  expected = unique received + missing           (cross-check: floor(span / interval) + 1 per mode run)
                  loss %   = missing / expected
  recovered       slots of a live gap that are filled by a history packet whose original timestamp lies inside the gap
  covered         (config alert_packets_cover_live_slots) remaining slots of a gap that are occupied by alert / health packets
                  generated inside the gap - the device sends those instead of the periodic packet.  Shown separately, never
                  counted as live packets.  The frame counter (shared by all packet types) is the independent check of this.
  unrecovered     missing - recovered - covered ; net loss % = unrecovered / expected
  frame counter   unique frame numbers of all packets; step = configured or most common delta;
                  missing = delta / step - 1 for every forward jump that is a multiple of the step
Anything that cannot be determined reliably is 'N/A' - never a made-up percentage.
"""
import bisect
import collections

NA = "N/A"


def live_gap_loss(live_rows, history_periodic, other_unique, cover_with_alerts=True, wrong_clock=()):
    rows = live_rows
    gaps = []
    hist_ts = sorted(p.ts_utc for p in history_periodic)
    oth_ts = sorted(p.ts_utc for p in other_unique if p.category == "alert" or p.kind == "health")
    wc_frames = sorted(p.frame_no for p in wrong_clock if p.frame_no is not None and p.kind == "periodic" and p.live_history == "L")
    for i, r in enumerate(rows):
        if r["status"] != "Gap":
            continue
        a, b = rows[i - 1]["packet"], r["packet"]
        inside_h = bisect.bisect_left(hist_ts, b.ts_utc) - bisect.bisect_right(hist_ts, a.ts_utc)
        inside_o = bisect.bisect_left(oth_ts, b.ts_utc) - bisect.bisect_right(oth_ts, a.ts_utc)
        wc = 0
        if a.frame_no is not None and b.frame_no is not None:
            wc = min(r["missing"], bisect.bisect_left(wc_frames, b.frame_no) - bisect.bisect_right(wc_frames, a.frame_no))
        rec = min(r["missing"] - wc, inside_h)
        cov = min(r["missing"] - wc - rec, inside_o) if cover_with_alerts else 0
        gaps.append({"from": a.ts_utc, "to": b.ts_utc, "gap_s": r["interval"], "expected": r["expected"], "missing": r["missing"],
                     "wrong_clock": wc, "recovered": rec, "covered": cov, "unrecovered": r["missing"] - wc - rec - cov, "history_in_gap": inside_h, "alert_or_health_in_gap": inside_o,
                     "mode": a.mode, "frame_from": a.frame_no, "frame_to": b.frame_no})
    received = len(rows)
    undetermined = sum(1 for r in rows if r["status"] == "No expected interval")
    missing = sum(g["missing"] for g in gaps)
    recovered = sum(g["recovered"] for g in gaps)
    covered = sum(g["covered"] for g in gaps)
    wrong = sum(g["wrong_clock"] for g in gaps)
    res = {"received": received, "missing": missing, "wrong_clock": wrong, "recovered": recovered, "covered": covered, "unrecovered": missing - wrong - recovered - covered,
           "gaps": gaps, "undetermined_intervals": undetermined, "mode_changes": sum(1 for r in rows if r["status"] == "Mode change")}
    if received < 2:
        res.update(expected=NA, loss=NA, net_loss=NA, span_expected=NA, reason="fewer than 2 live periodic packets - no interval to judge")
    elif undetermined:
        res.update(expected=NA, loss=NA, net_loss=NA, span_expected=NA,
                   reason=f"{undetermined} interval(s) have no expected interval (mode setting unknown) - configure expected_interval_override")
    else:
        exp = received + missing
        res.update(expected=exp, loss=missing / exp, net_loss=(missing - wrong - recovered - covered) / exp, reason="")
        res["span_expected"] = _span_expected(rows)
    return res


def _span_expected(rows):
    """floor(run span / interval) + 1 summed over runs of constant mode (independent cross-check of 'expected')."""
    def run(start, end, e):
        if start is end:
            return 1
        return int((end.ts_utc - start.ts_utc).total_seconds() // e) + 1 if e else 0

    total, start, prev, e = 0, rows[0]["packet"], rows[0]["packet"], None
    for r in rows[1:]:
        p = r["packet"]
        if r["status"] in ("Mode change", "Time jump"):
            total += run(start, prev, e)
            start, e = p, None
        else:
            e = e or r["expected"]
        prev = p
    return total + run(start, prev, e)


def frame_loss(unique, step_override=None):
    frames = sorted({p.frame_no for p in unique if p.frame_no is not None})
    res = {"unique_frames": len(frames), "first": frames[0] if frames else NA, "last": frames[-1] if frames else NA,
           "step": NA, "missing": NA, "expected": NA, "loss": NA, "gaps": [], "out_of_step": 0, "reason": ""}
    if len(frames) < 3:
        res["reason"] = "fewer than 3 distinct frame numbers"
        return res
    deltas = collections.Counter(b - a for a, b in zip(frames, frames[1:]))
    step, n = deltas.most_common(1)[0]
    if step_override:
        step = int(step_override)
    elif n < 0.5 * (len(frames) - 1):
        res["reason"] = f"no dominant frame-number step (most common step {step} covers only {n} of {len(frames) - 1} deltas)"
        return res
    gaps = [(a, b, (b - a) // step - 1) for a, b in zip(frames, frames[1:]) if b - a > step and (b - a) % step == 0]
    missing = sum(g[2] for g in gaps)
    res.update(step=step, missing=missing, expected=len(frames) + missing, loss=missing / (len(frames) + missing),
               gaps=gaps, out_of_step=sum(1 for a, b in zip(frames, frames[1:]) if (b - a) % step))
    return res


def overall_status(live, frame, duplicates, invalid):
    """-> (status text, reasons list)"""
    reasons = []
    known = [x for x in (live["unrecovered"] if live["expected"] != NA else None, frame["missing"] if frame["missing"] != NA else None) if x is not None]
    if not known:
        return "UNDETERMINED", ["expected packet count could not be determined reliably"]
    if live["expected"] != NA and live["unrecovered"]:
        reasons.append(f"{live['unrecovered']} live packet(s) missing and not recovered by history")
    if frame["missing"] != NA and frame["missing"]:
        reasons.append(f"{frame['missing']} frame number(s) missing")
    if reasons:
        return "LOSS DETECTED", reasons
    if duplicates:
        reasons.append(f"{duplicates} duplicate packet(s)")
    if invalid:
        reasons.append(f"{invalid} invalid / incomplete record(s)")
    return ("CONSISTENT" + (" (with warnings)" if reasons else "")), reasons
