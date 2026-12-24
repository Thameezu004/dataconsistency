"""History packet statistics.

History packets keep their ORIGINAL generation timestamp but arrive later, so they are analysed on their own:
never against the live interval, and a history count is never used as a missing-live count.  How many history
packets exist depends on what the device stored while offline, so 'expected history packets' is N/A.
"""
from .interval_analyzer import analyze_series, stats
from .timestamp_analyzer import span

NA = "N/A"


def frames_filled_by_history(history, other_unique, step):
    """History frame numbers that fall into gaps of the non-history frame sequence (= live data that was recovered later)."""
    if not step:
        return NA
    other = sorted({p.frame_no for p in other_unique if p.frame_no is not None})
    hist = {p.frame_no for p in history if p.frame_no is not None}
    filled = 0
    for a, b in zip(other, other[1:]):
        if b - a > step and (b - a) % step == 0:
            filled += sum(1 for f in range(a + step, b, step) if f in hist)
    return filled


def analyze_history(unique, duplicates, exp_map, icfg, frame_step):
    hist = [p for p in unique if p.category == "history"]
    arrival = sorted(hist, key=lambda p: p.order)
    sp = span(hist)
    frames = [p.frame_no for p in arrival if p.frame_no is not None]
    inc = sum(1 for a, b in zip(frames, frames[1:]) if b > a)
    dec = sum(1 for a, b in zip(frames, frames[1:]) if b < a)
    inversions = sum(1 for a, b in zip(arrival, arrival[1:]) if b.ts_utc < a.ts_utc)
    periodic = [p for p in hist if p.kind == "periodic"]
    rows = analyze_series(hist, exp_map, icfg, judge=False)
    others = [p for p in unique if p.category != "history"]
    return {
        "total": len(hist), "periodic": len(periodic),
        "duplicates": sum(1 for p in duplicates if p.category == "history"),
        "first": sp["first"], "last": sp["last"],
        "first_arrival": arrival[0] if arrival else None, "last_arrival": arrival[-1] if arrival else None,
        "frame_first": frames[0] if frames else NA, "frame_last": frames[-1] if frames else NA,
        "frame_min": min(frames) if frames else NA, "frame_max": max(frames) if frames else NA,
        "frame_up": inc, "frame_down": dec,
        "time_order_inversions": inversions,
        "filled_live_frames": frames_filled_by_history(hist, others, frame_step),
        "expected": NA, "expected_note": "depends on how much data the device stored offline - not derivable from intervals",
        "rows": rows, "stats": stats(rows),
    }
