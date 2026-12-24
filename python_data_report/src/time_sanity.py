"""Detect packets whose device time is wrong because the device clock was reset (e.g. RTC default date 01-01-2026 before GPS time is valid).

The frame counter is shared by all packet types and always increases, so in frame order the device time must increase too.  A block of
consecutive frames whose time is far BELOW the frames before and after it (a 'dip') carries a wrong clock.  Such packets are real, received
packets: they stay in the counts and in the frame-counter check, but are left out of every time-based figure (first / last packet, intervals,
daily grouping) and are listed in the report notes.  Nothing is guessed about their real time.
"""


def find_clock_resets(packets, jump_s=86400, max_fraction=0.2):
    """Flag Packet.bad_time on the packets of every dip block; returns a list of block descriptions."""
    cand = sorted((p for p in packets if p.status == "valid" and p.role == "packet" and p.ts_utc and p.frame_no is not None and not p.duplicate),
                  key=lambda p: (p.frame_no, p.ts_utc))
    if len(cand) < 3:
        return []
    runs = [[cand[0]]]
    for a, b in zip(cand, cand[1:]):
        if abs((b.ts_utc - a.ts_utc).total_seconds()) > jump_s:
            runs.append([b])
        else:
            runs[-1].append(b)
    blocks, dip_total = [], 0
    for k in range(1, len(runs) - 1):
        run = runs[k]
        hi = max(p.ts_utc for p in run)
        before, after = runs[k - 1][-1].ts_utc, runs[k + 1][0].ts_utc
        if (before - hi).total_seconds() > jump_s and (after - hi).total_seconds() > jump_s:
            dip_total += len(run)
            blocks.append({"frame_from": run[0].frame_no, "frame_to": run[-1].frame_no, "device_from": min(p.ts_utc for p in run), "device_to": hi,
                           "before": before, "after": after, "count": 0})
    if not blocks or dip_total > max_fraction * len(cand):
        return []          # nothing found, or so much that it looks like frame-counter restarts rather than clock resets
    for p in packets:
        if p.status == "valid" and p.role == "packet" and p.ts_utc and p.frame_no is not None:
            for b in blocks:
                if b["frame_from"] <= p.frame_no <= b["frame_to"] and b["device_from"] <= p.ts_utc <= b["device_to"]:
                    p.bad_time = True
                    p.notes.append("device clock reset: time not trusted")
                    if not p.duplicate:
                        b["count"] += 1
                    break
    return blocks
