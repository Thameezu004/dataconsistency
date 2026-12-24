"""Live packet statistics (periodic live position stream, alerts excluded)."""
from .interval_analyzer import analyze_series, group_stats, stats
from .timestamp_analyzer import span


def analyze_live(unique, exp_map, icfg):
    live = [p for p in unique if p.category == "live"]
    periodic = [p for p in live if p.kind == "periodic"]
    health = [p for p in live if p.kind == "health"]
    rows = analyze_series(periodic, exp_map, icfg, judge=True)
    sp = span(live)
    return {
        "total": len(live), "periodic": len(periodic), "health": len(health),
        "first": sp["first"], "last": sp["last"],
        "rows": rows, "stats": stats(rows), "groups": group_stats(rows, exp_map),
        "periodic_packets": periodic,
    }
