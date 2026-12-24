from conftest import CFG, analyze, at, frame, hel
from src.packet_loss_analyzer import frame_loss, overall_status


def stream(times, **kw):
    return [frame(at(t), fno=4 * (t // 20 + 1), **kw) for t in times]


def test_no_loss():
    a, _ = analyze([hel()] + stream(range(0, 200, 20)))
    lo = a["loss"]
    assert (lo["expected"], lo["missing"], lo["loss"]) == (10, 0, 0)
    assert a["frame"]["missing"] == 0
    assert overall_status(lo, a["frame"], 0, 0)[0] == "CONSISTENT"


def test_loss_formula_missing_over_expected():
    times = [t for t in range(0, 400, 20) if t not in (100, 120, 140)]            # 3 slots lost, 17 received
    a, _ = analyze([hel()] + stream(times))
    lo = a["loss"]
    assert lo["received"] == 17 and lo["missing"] == 3 and lo["expected"] == 20
    assert abs(lo["loss"] - 0.15) < 1e-9 and lo["span_expected"] == 20
    assert a["frame"]["missing"] == 3
    assert overall_status(lo, a["frame"], 0, 0)[0] == "LOSS DETECTED"


def test_history_recovers_slots_but_is_not_a_live_packet():
    live = [t for t in range(0, 400, 20) if t not in (100, 120)]
    frames = [hel()] + [frame(at(t), fno=4 * (t // 20 + 1)) for t in live]
    frames += [frame(at(100), "NR", 2, "H", fno=4 * 6), frame(at(120), "NR", 2, "H", fno=4 * 7)]
    a, _ = analyze(frames)
    lo = a["loss"]
    assert lo["missing"] == 2 and lo["recovered"] == 2 and lo["unrecovered"] == 0 and lo["loss"] == 2 / 20 and lo["net_loss"] == 0
    assert a["counts"]["live"] == 18 and a["counts"]["history"] == 2


def test_alerts_inside_gap_are_reported_as_covered_not_live():
    live = [t for t in range(0, 400, 20) if not 100 <= t <= 140]
    frames = [hel()] + [frame(at(t), fno=4 * (t // 20 + 1)) for t in live]
    frames += [frame(at(100), "OS", 17, "L", fno=200), frame(at(120), "OS", 17, "L", fno=204)]
    a, _ = analyze(frames)
    lo = a["loss"]
    assert lo["missing"] == 3 and lo["covered"] == 2 and lo["unrecovered"] == 1
    assert a["counts"]["live"] == len(live)                                    # alerts never counted as live


def test_duplicates_do_not_add_to_received_or_hide_loss():
    a, _ = analyze([hel()] + stream(range(0, 100, 20)) + stream([40]))
    assert a["loss"]["received"] == 5 and a["counts"]["duplicates"] == 1


def test_expected_is_na_when_interval_unknown():
    a, _ = analyze([frame(at(0), fno=4), frame(at(35), fno=8)])
    lo = a["loss"]
    assert lo["expected"] == "N/A" and lo["loss"] == "N/A" and lo["reason"]
    assert overall_status(lo, a["frame"], 0, 0)[0] == "UNDETERMINED"


def test_expected_per_mode_not_single_interval():
    ign_on = [frame(at(t), fno=4 * (i + 1), ign="1") for i, t in enumerate(range(0, 100, 20))]
    ign_off = [frame(at(t), fno=4 * (i + 6), ign="0") for i, t in enumerate(range(160, 400, 60))]
    a, _ = analyze([hel(20, 60)] + ign_on + ign_off)
    lo = a["loss"]
    assert lo["missing"] == 0 and lo["expected"] == 9 and lo["mode_changes"] == 1


def test_frame_loss_step_and_out_of_step():
    class P:
        def __init__(self, f): self.frame_no = f
    r = frame_loss([P(f) for f in (4, 8, 12, 24, 28, 32)])
    assert r["step"] == 4 and r["missing"] == 2 and r["expected"] == 8 and r["loss"] == 0.25
    assert frame_loss([P(1), P(2)])["loss"] == "N/A"


def test_time_jump_does_not_inflate_expected_or_missing():
    a, _ = analyze([hel()] + stream(range(0, 100, 20)) + [frame(at(90 * 86400), fno=5000)])
    lo = a["loss"]
    assert lo["missing"] == 0 and lo["expected"] == 6 and lo["span_expected"] == 6


def test_clock_reset_block_is_counted_but_not_used_for_time():
    from datetime import datetime, timedelta, timezone
    good = [frame(at(t), fno=4 * (t // 20 + 1)) for t in range(0, 400, 20) if not 100 <= t <= 140]
    rtc = datetime(2026, 1, 1, tzinfo=timezone.utc)
    bad = [frame(rtc + timedelta(seconds=20 * k), fno=4 * (t // 20 + 1)) for k, t in enumerate((100, 120, 140))]
    a, _ = analyze([hel()] + good + bad)
    assert a["counts"]["wrong_clock"] == 3 and a["counts"]["live"] == len(good) + 3          # still received packets
    assert a["span"]["first"].replace(tzinfo=None) == at(0) and a["span"]["last"].replace(tzinfo=None) == at(380)                      # first / last ignore the wrong clock
    assert a["loss"]["missing"] == 3 and a["loss"]["wrong_clock"] == 3 and a["loss"]["unrecovered"] == 0
    assert a["frame"]["missing"] == 0
