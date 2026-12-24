"""Consecutive-packet interval analysis and expected-interval resolution.

Expected interval per operating mode (e.g. ignition ON / OFF) is taken, in this order, from
  1. config.json -> expected_interval_override
  2. settings frames in the data (parser_config 'interval_by_mode', e.g. $HEL ignition ON / OFF interval)
  3. inference: the most common interval between consecutive live packets of that mode (flagged 'inferred')
If none is available the interval is reported as N/A - nothing is invented.
"""
import collections
import statistics

NA = "N/A"


def resolve_expected(packets, live_periodic, parser_cfg, override):
    """-> ({mode: {'seconds': int|None, 'source': str, 'note': str}}, [warnings])"""
    exp, warnings = {}, []
    for fmt in parser_cfg["formats"]:
        if "interval_by_mode" not in fmt:
            continue
        for mode, idx in fmt["interval_by_mode"].items():
            vals = collections.Counter()
            for p in packets:
                if p.header == fmt["header"] and p.status == "valid" and len(p.fields) > idx and p.fields[idx].strip().isdigit():
                    vals[int(p.fields[idx])] += 1
            if vals:
                sec = vals.most_common(1)[0][0]
                note = ""
                if len(vals) > 1:
                    note = "interval value changed during the capture: " + ", ".join(f"{v}s x{n}" for v, n in sorted(vals.items()))
                    warnings.append(f"mode {mode}: {note}; most common value {sec}s used")
                exp[mode] = {"seconds": sec, "source": f"{fmt['header']} settings frames", "note": note}
    for mode, sec in (override or {}).items():
        exp[str(mode)] = {"seconds": int(sec), "source": "config.json override", "note": ""}
    by_mode = collections.defaultdict(list)
    pk = sorted(live_periodic, key=lambda p: p.ts_utc)
    for a, b in zip(pk, pk[1:]):
        if a.mode == b.mode and a.mode is not None:
            by_mode[a.mode].append(round((b.ts_utc - a.ts_utc).total_seconds()))
    for mode, ds in by_mode.items():
        if mode not in exp and len(ds) >= 5:
            sec, n = collections.Counter(ds).most_common(1)[0]
            if n >= 0.5 * len(ds):
                exp[mode] = {"seconds": sec, "source": "inferred from data", "note": f"most common interval ({n} of {len(ds)})"}
                warnings.append(f"mode {mode}: no interval setting found - {sec}s inferred from the data")
    for mode in {p.mode for p in live_periodic if p.mode is not None} - set(exp):
        exp[mode] = {"seconds": None, "source": "unavailable", "note": "no setting and no reliable pattern"}
    return exp, warnings


def analyze_series(packets, exp_map, icfg, judge):
    """Rows of consecutive intervals for packets sorted by generation time.

    judge=True (live stream) classifies each interval against the expected interval of its mode.
    """
    pk = sorted(packets, key=lambda p: (p.ts_utc, p.order))
    rows = []
    for i, p in enumerate(pk):
        r = {"seq": i + 1, "packet": p, "interval": None, "expected": None, "status": "Initial", "missing": 0}
        if i:
            q = pk[i - 1]
            iv = (p.ts_utc - q.ts_utc).total_seconds()
            r["interval"] = iv
            if iv > icfg.get("time_jump_seconds", 86400):
                r["status"] = "Time jump"          # e.g. RTC not synchronised / default date: not a packet interval
            elif not judge:
                r["status"] = "-"
            elif q.mode != p.mode:
                r["status"] = "Mode change"
            else:
                e = (exp_map.get(q.mode) or {}).get("seconds")
                if not e:
                    r["status"] = "No expected interval"
                else:
                    r["expected"] = e
                    if iv <= e * icfg["on_time_factor"]:
                        r["status"] = "On time"
                    elif iv <= e * icfg["gap_factor"]:
                        r["status"] = "Delayed"
                    else:
                        r["status"] = "Gap"
                        r["missing"] = max(1, int(iv / e + 0.5) - 1)
        rows.append(r)
    return rows


def stats(rows):
    ivs = [r["interval"] for r in rows if r["interval"] is not None and r["status"] != "Time jump"]
    st = collections.Counter(r["status"] for r in rows)
    return {
        "packets": len(rows), "intervals": len(ivs),
        "avg": statistics.fmean(ivs) if ivs else NA, "min": min(ivs) if ivs else NA, "max": max(ivs) if ivs else NA,
        "on_time": st["On time"], "delayed": st["Delayed"], "gaps": st["Gap"], "mode_changes": st["Mode change"], "time_jumps": st["Time jump"],
        "not_judged": st["No expected interval"], "missing": sum(r["missing"] for r in rows),
    }


def group_stats(rows, exp_map):
    """Interval statistics per operating mode (only intervals between two packets of the same mode)."""
    out = {}
    for mode in sorted({r["packet"].mode for r in rows if r["packet"].mode is not None}):
        sub = [r for r in rows if r["interval"] is not None and r["packet"].mode == mode and r["status"] != "Mode change"]
        s = stats(sub)
        e = exp_map.get(mode, {})
        out[mode] = {**s, "expected": e.get("seconds") or NA, "source": e.get("source", "unavailable"), "note": e.get("note", ""),
                     "packets": sum(1 for r in rows if r["packet"].mode == mode)}
    return out
