"""Angle-based packets (time gap AND heading change together), packet reconciliation - synthetic data with known counts."""
import copy
from datetime import timedelta

import pytest
from openpyxl import load_workbook

from conftest import BASE, CFG, T0
from src.excel_report_generator import ReportBuilder
from src.operating_intervals import heading_change
from test_operating_intervals import ACTIVE, NORMAL, STANDBY, pvt, run, summary


def seq(proto, state, items):
    """items: (seconds, heading) -> frames"""
    return [pvt(proto, T0 + timedelta(seconds=s), state, heading=h, fno=100 + i) for i, (s, h) in enumerate(items)]


def seg(res, state="Active"):
    return summary(res)[0][state]


# the exact example of the requirement: P1..P7
SCENARIO = [(0, "45"), (10, "46"), (11, "78"), (12, "112"), (13, "145"), (23, "146"), (33, "147")]


@pytest.mark.parametrize("proto", ["AIS140", "NIC", "VAHAN", "NSOP"])
def test_requirement_example_all_protocols(tmp_path, proto):
    res, _ = run(tmp_path, {"ip1_data.txt": seq(proto, ACTIVE, SCENARIO)}, lambda oi: oi["protocol_by_file"].update({"ip1_*": proto}))
    a = seg(res)
    assert (a["regular"], a["angle"], a["extra"]) == (4, 3, 0)                       # P1 P2 P6 P7 regular, P3 P4 P5 angle-based
    assert (a["expected"], a["received"], a["missing"], a["outside_tol"]) == (4, 4, 0, 0)    # the timer restarts after the turn: P6 is exactly 10 s after P5
    assert a["packets"] == 7


def test_heading_field_is_read_for_every_protocol(tmp_path):
    from test_operating_intervals import ACTIVE as A
    for proto in ("AIS140", "NIC", "VAHAN", "NSOP"):
        res, _ = run(tmp_path, {"ip1_data.txt": [pvt(proto, T0, A, heading="271.50")]}, lambda oi, p=proto: oi["protocol_by_file"].update({"ip1_*": p}))
        pk = [p for p in res["datasets"][0]["packets"] if p.packet_type == "NR"]
        assert pk[0].heading == "271.50" and pk[0].protocol == proto


def test_one_second_packets_without_heading_change_are_not_angle_based(tmp_path):
    items = [(0, "45"), (10, "46"), (11, "46"), (12, "47"), (13, "47"), (23, "47")]
    a = seg(run(tmp_path, {"ip1_data.txt": seq("AIS140", ACTIVE, items)})[0])
    assert (a["angle"], a["extra"], a["regular"]) == (0, 3, 3)                       # 1 s alone is NOT enough


def test_heading_change_without_a_one_second_gap_is_a_regular_packet(tmp_path):
    items = [(0, "45"), (10, "90"), (20, "180"), (30, "270")]                        # big turn but the normal 10 s rhythm
    a = seg(run(tmp_path, {"ip1_data.txt": seq("AIS140", ACTIVE, items)})[0])
    assert (a["angle"], a["extra"], a["regular"], a["missing"]) == (0, 0, 4, 0)


def test_heading_change_is_circular_and_threshold_is_inclusive(tmp_path):
    assert heading_change("355", "5") == 10 and heading_change("350", "20") == 30 and heading_change("10", "190") == 180
    assert heading_change("", "5") is None and heading_change("x", "5") is None
    wrap_small = [(0, "355"), (10, "355"), (11, "5")]                                # 10 degrees across north: not a turn
    wrap_turn = [(0, "350"), (10, "350"), (11, "20")]                                # exactly 30 degrees: turn (firmware compares with >=)
    assert seg(run(tmp_path, {"ip1_data.txt": seq("AIS140", ACTIVE, wrap_small)})[0])["angle"] == 0
    assert seg(run(tmp_path, {"ip1_data.txt": seq("AIS140", ACTIVE, wrap_turn)})[0])["angle"] == 1


def test_u_turn_burst_then_normal_rhythm(tmp_path):
    items = [(0, "10"), (10, "10"), (11, "50"), (12, "95"), (13, "140"), (14, "185"), (15, "190"), (25, "190"), (35, "190")]
    a = seg(run(tmp_path, {"ip1_data.txt": seq("AIS140", ACTIVE, items)})[0])
    assert (a["angle"], a["extra"], a["regular"], a["missing"], a["expected"]) == (4, 1, 4, 0, 4)    # 15 s packet: 1 s, only 5 deg -> extra


def test_missing_packets_after_an_angle_burst_are_counted(tmp_path):
    items = [(0, "45"), (10, "46"), (11, "80"), (12, "115"), (42, "116"), (52, "117")]     # next regular packet 30 s after the last angle packet
    a = seg(run(tmp_path, {"ip1_data.txt": seq("AIS140", ACTIVE, items)})[0])
    assert (a["angle"], a["regular"], a["expected"], a["missing"]) == (2, 4, 6, 2)


def test_angle_based_only_in_active_interval(tmp_path):
    items = [(0, "45"), (120, "46"), (121, "80"), (122, "115"), (242, "116")]
    a = seg(run(tmp_path, {"ip1_data.txt": seq("AIS140", NORMAL, items)})[0], "Normal")
    assert a["angle"] == 0 and a["extra"] == 2


def test_missing_heading_cannot_confirm_a_turn(tmp_path):
    items = [(0, "45"), (10, ""), (11, ""), (21, "")]
    a = seg(run(tmp_path, {"ip1_data.txt": seq("AIS140", ACTIVE, items)})[0])
    assert (a["angle"], a["extra"]) == (0, 1)


def test_threshold_is_configurable(tmp_path):
    res, _ = run(tmp_path, {"ip1_data.txt": seq("AIS140", ACTIVE, SCENARIO)}, lambda oi: oi["angle_based"].update(min_heading_change_degrees=45))
    a = seg(res)
    assert (a["angle"], a["extra"]) == (0, 3)                                         # 32-34 degree steps no longer count as a turn


def test_mixed_stream_with_losses_and_transition_to_normal(tmp_path):
    active = [(0, "45"), (10, "45"), (11, "80"), (12, "115"), (22, "116"), (52, "116")]          # 2 lost between 22 and 52
    normal = [(100, "116"), (220, "116"), (340, "116")]
    fr = seq("AIS140", ACTIVE, active) + seq("AIS140", NORMAL, normal)
    res, _ = run(tmp_path, {"ip1_data.txt": fr})
    sm = summary(res)[0]
    assert (sm["Active"]["expected"], sm["Active"]["received"], sm["Active"]["angle"], sm["Active"]["missing"]) == (6, 4, 2, 2)
    assert (sm["Normal"]["expected"], sm["Normal"]["received"], sm["Normal"]["missing"]) == (3, 3, 0)


def test_records_vs_received_reconciliation_and_unread_reasons(tmp_path):
    good = seq("AIS140", ACTIVE, [(0, "45"), (10, "45"), (20, "45"), (30, "45")])
    fr = ["$LGN,APM,2201FE,861329085729854,1*", "$HEL,APM,2201FE,861329085729854,100,20,0,20,60,0000,01*"] + good + [good[1], good[2][:60]]     # login, settings, duplicate, damaged
    res, cfg = run(tmp_path, {"ip1_data.txt": fr})
    o = summary(res)[1]
    p = o["processing"]
    assert (p["total_records"], p["skipped"], p["invalid"], p["duplicates"], p["filtered_out"]) == (8, 2, 1, 1, 0)
    assert o["received"] == 4 == p["total_records"] - p["skipped"] - p["invalid"] - p["duplicates"] - p["filtered_out"]
    out = tmp_path / "r.xlsx"
    ReportBuilder(res, cfg).build(str(out))
    ws = load_workbook(out)["Overall Summary"]
    rec = [r for r in ws.iter_rows() if r[0].value == "IP" and r[2].value == "Records Found in File"][0]
    vals = [c.value for c in ws[rec[0].row + 1]]
    assert vals[2:8] == [8, 2, 1, 1, 0, 4]
    text = " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value)
    assert "Settings / health report frames" in text and "Damaged / truncated record" in text and "Duplicate of an earlier packet" in text


def test_total_packets_read_equals_received_and_names_every_category(tmp_path):
    fr = (seq("AIS140", ACTIVE, SCENARIO)
          + [pvt("AIS140", T0 + timedelta(seconds=5), ACTIVE, "OS", 17, "L", fno=700), pvt("AIS140", T0 + timedelta(seconds=6), ACTIVE, "HP", 1, "L", fno=701),
             pvt("AIS140", T0 + timedelta(seconds=300), ("1", "1", "0.5"), fno=702)])
    res, cfg = run(tmp_path, {"ip1_data.txt": fr})
    out = tmp_path / "r.xlsx"
    ReportBuilder(res, cfg).build(str(out))
    ws = load_workbook(out)["Overall Summary"]
    hdr = [r for r in ws.iter_rows() if r[0].value == "IP" and r[2].value == "Total Packets Received"][0]
    names = [c.value for c in hdr]
    row = {n: c.value for n, c in zip(names, ws[hdr[0].row + 1])}
    assert row["Total Packets Received"] == row["Total Packets Read"] == 10 and row["Received but Not Read"] == 0
    assert (row["Active Interval"], row["Angle-Based Packets"], row["Alert Packets"], row["Health Packets"],
            row["Normal Packets in Unclassified / Invalid State"]) == (4, 3, 1, 1, 1)


def _identity(o):
    """every packet of an interval sits in exactly one column: Total = Received + Angle + Extra + Alert + Health + Other"""
    for s in o["segments"]:
        assert s["packets"] == s["regular"] + s["angle"] + s["extra"] + s["alert"] + s["health"] + s["other"] + s["normal_skipped"], s


@pytest.mark.parametrize("proto", ["AIS140", "NIC", "VAHAN", "NSOP"])
def test_detailed_columns_add_up_for_mixed_missing_and_transitions(tmp_path, proto):
    active = [(0, "45"), (10, "45"), (11, "80"), (12, "115"), (22, "116"), (52, "116")]          # angle burst, then 2 lost
    fr = seq(proto, ACTIVE, active)
    fr += [pvt(proto, T0 + timedelta(seconds=15), ACTIVE, "OS", 17, "L", fno=900), pvt(proto, T0 + timedelta(seconds=16), ACTIVE, "HP", 1, "L", fno=901),
           pvt(proto, T0 + timedelta(seconds=30), ACTIVE, "NR", 2, "H", fno=902)]                # history packet of a lost slot
    fr += [pvt(proto, T0 + timedelta(seconds=s), NORMAL, heading="116", fno=950 + i) for i, s in enumerate((100, 220, 460))]          # 1 lost
    fr += [pvt(proto, T0 + timedelta(seconds=s), STANDBY, heading="116", fno=960 + i) for i, s in enumerate((700, 1300))]
    res, _ = run(tmp_path, {"ip1_data.txt": fr}, lambda oi: oi["protocol_by_file"].update({"ip1_*": proto}))
    o = summary(res)[1]
    _identity(o)
    a, n, sb = (seg(res, k) for k in ("Active", "Normal", "Standby"))
    assert (a["packets"], a["alert"], a["health"], a["angle"]) == (9, 1, 1, 2)
    assert (a["expected"], a["received"], a["missing"]) == (6, 5, 1)       # 30 s history packet fills one lost slot; alert / health never slot
    assert (n["expected"], n["received"], n["missing"]) == (4, 3, 1)
    assert (sb["expected"], sb["received"]) == (2, 2)                       # Standby on IP1 = 600 s


def test_live_and_history_copy_of_the_same_time_is_not_counted_twice(tmp_path):
    fr = seq("AIS140", ACTIVE, [(0, "45"), (10, "45"), (20, "45")]) + [pvt("AIS140", T0 + timedelta(seconds=10), ACTIVE, "NR", 2, "H", fno=500)]
    res, _ = run(tmp_path, {"ip1_data.txt": fr})
    a = seg(res)
    assert (a["packets"], a["received"], a["extra"], a["expected"], a["missing"]) == (4, 3, 1, 3, 0)
    _identity(summary(res)[1])


def test_detail_sheet_has_other_packets_column_and_matches_engine(tmp_path):
    res, cfg = run(tmp_path, {"ip1_data.txt": seq("AIS140", ACTIVE, SCENARIO)})
    out = tmp_path / "r.xlsx"
    ReportBuilder(res, cfg).build(str(out))
    ws = load_workbook(out)["Overall Summary"]
    hdr = next(r for r in ws.iter_rows() if r[0].value == "IP" and r[3].value == "Interval No.")
    names = [c.value for c in hdr]
    row = {n: c.value for n, c in zip(names, ws[hdr[0].row + 1])}
    assert row["Total Packets in Interval (all types)"] == 7
    assert sum(row[k] for k in ("Received Packets", "Angle-Based Packets", "Extra Packets (short gap, no turn)", "Alert Packets", "Health Packets", "Other Packets")) == 7
