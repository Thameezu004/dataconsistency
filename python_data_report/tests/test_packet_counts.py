from conftest import analyze, at, frame, hel, parse


def test_live_history_alert_are_exclusive_and_alert_name_from_map():
    a, pk = analyze([hel(),
                     frame(at(0), "NR", 1, "L", fno=1), frame(at(20), "NR", 1, "L", fno=2),
                     frame(at(5), "NR", 2, "H", fno=3), frame(at(25), "NR", 2, "H", fno=4),
                     frame(at(30), "IN", 7, "L", fno=5), frame(at(31), "OS", 17, "H", fno=6),
                     frame(at(40), "HP", 1, "L", fno=7)])
    c = a["counts"]
    assert (c["live"], c["history"], c["alert"], c["health"]) == (3, 2, 2, 1)          # health HP counts as live, not alert
    assert c["live"] + c["history"] + c["alert"] == c["unique"] == 7
    names = {r["alert_id"]: (r["name"], r["live"], r["history"]) for r in a["alerts"]}
    assert names[7] == ("Ignition ON", 1, 0) and names[17] == ("Overspeed", 0, 1)


def test_duplicates_counted_once_and_reported():
    a, pk = analyze([frame(at(0), fno=1), frame(at(0), fno=1), frame(at(20), fno=2)])
    assert a["counts"]["received"] == 3 and a["counts"]["unique"] == 2 and a["counts"]["duplicates"] == 1
    assert sum(p.duplicate for p in pk) == 1


def test_unmapped_alert_is_labelled_not_guessed():
    a, _ = analyze([frame(at(0), "ZZ", 99, "L", fno=1)])
    assert a["alerts"][0]["name"].startswith("Unmapped")


def test_unidentifiable_live_history_flag_is_unclassified():
    a, pk = analyze([frame(at(0), "NR", 1, "X", fno=1)])
    assert a["counts"]["unclassified"] == 1 and a["counts"]["live"] == 0


def test_history_arrival_order_vs_generation_time():
    a, _ = analyze([frame(at(100), "NR", 2, "H", fno=10), frame(at(60), "NR", 2, "H", fno=9), frame(at(80), "NR", 2, "H", fno=8)])
    h = a["history"]
    assert h["total"] == 3 and h["first"] < h["last"] and h["time_order_inversions"] == 1 and h["frame_down"] == 2
    assert h["expected"] == "N/A"
