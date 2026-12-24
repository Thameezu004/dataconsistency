from conftest import CFG, PCFG, at, frame, hel, parse
from src.interval_analyzer import analyze_series, resolve_expected, stats

IC = CFG["interval_analysis"]


def live(times, **kw):
    return [p for p in parse([frame(at(t), fno=i + 1, **kw) for i, t in enumerate(times)]) if p.usable]


def test_expected_interval_comes_from_settings_frames():
    pk = parse([hel(20, 60), frame(at(0)), frame(at(20), fno=2)])
    exp, warn = resolve_expected(pk, [p for p in pk if p.usable], PCFG, None)
    assert exp["1"]["seconds"] == 20 and exp["1"]["source"].startswith("$HEL")
    assert not warn


def test_override_beats_settings_and_inference_is_flagged():
    pk = parse([hel(20, 60)] + [frame(at(t), fno=i + 1, ign="0") for i, t in enumerate(range(0, 700, 100))])
    exp, _ = resolve_expected(pk, [p for p in pk if p.usable], PCFG, {"1": 30})
    assert exp["1"]["seconds"] == 30 and exp["1"]["source"] == "config.json override"
    pk2 = parse([frame(at(t), fno=i + 1) for i, t in enumerate(range(0, 200, 20))])       # no HEL
    exp2, warn = resolve_expected(pk2, [p for p in pk2 if p.usable], PCFG, None)
    assert exp2["1"]["seconds"] == 20 and exp2["1"]["source"] == "inferred from data" and warn


def test_unknown_interval_is_none_not_invented():
    pk = parse([frame(at(0)), frame(at(30), fno=2)])
    exp, _ = resolve_expected(pk, [p for p in pk if p.usable], PCFG, None)
    assert exp["1"]["seconds"] is None


def test_interval_classification_and_missing_slots():
    pk = live([0, 20, 40, 62, 90, 200, 220])                  # 20,20,22,28,110,20
    rows = analyze_series(pk, {"1": {"seconds": 20}}, IC, judge=True)
    assert [r["status"] for r in rows] == ["Initial", "On time", "On time", "On time", "Delayed", "Gap", "On time"]
    assert rows[5]["missing"] == 5                              # 110 s / 20 s = 5.5 -> 6 slots -> 5 missing
    st = stats(rows)
    assert st["min"] == 20 and st["max"] == 110 and st["gaps"] == 1 and st["missing"] == 5
    assert abs(st["avg"] - 200 / 6) < 1e-9 or abs(st["avg"] - (20 + 20 + 22 + 28 + 110 + 20) / 6) < 1e-9


def test_mode_change_is_not_judged_and_modes_have_own_intervals():
    pk = live([0, 20], ign="1") + live([100, 160, 220], ign="0")
    rows = analyze_series(pk, {"1": {"seconds": 20}, "0": {"seconds": 60}}, IC, judge=True)
    assert [r["status"] for r in rows] == ["Initial", "On time", "Mode change", "On time", "On time"]


def test_time_jump_excluded_from_statistics():
    pk = live([0, 20, 40]) + parse([frame(at(40 + 90 * 86400), fno=9)])
    pk = [p for p in pk if p.usable]
    rows = analyze_series(pk, {"1": {"seconds": 20}}, IC, judge=True)
    assert rows[-1]["status"] == "Time jump" and rows[-1]["missing"] == 0
    assert stats(rows)["max"] == 20


def test_no_expected_interval_gives_not_judged():
    rows = analyze_series(live([0, 50]), {}, IC, judge=True)
    assert rows[1]["status"] == "No expected interval"
