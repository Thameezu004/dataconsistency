"""Operating-interval (Active / Normal / Standby) analysis on synthetic data with known counts and known losses."""
import copy
from datetime import timedelta

import pytest
from openpyxl import load_workbook

from conftest import BASE, CFG, T0
from src.analysis import run_analysis
from src.excel_report_generator import ReportBuilder

ACTIVE, NORMAL, STANDBY = ("1", "1", "12.3"), ("0", "1", "12.3"), ("0", "0", "0.0")


def pvt(proto, ts, state, typ="NR", alert=1, lh="L", fno=1, imei="861329085729854", heading="145"):
    """One normal packet laid out like the firmware packet builders (fields 22 ignition, 23 main power, 24 external battery V)."""
    ign, pwr, volt = state
    f = ["$NMP" if proto == "NSOP" else "$PVT", "APM", "2201FE", typ, f"{alert:02d}", lh, imei, "REG", "1", ts.strftime("%d%m%Y"), ts.strftime("%H%M%S"),
         "12.708885", "N", "79.977337", "E", "0.0", heading, "12", "9.8", "0.7", "0.4", "AIRTEL", ign, pwr, volt, "4.1", "0"]
    if proto == "AIS140":                                   # deployed 49-field layout
        f += ["0"] * (47 - len(f)) + [f"{fno:06d}", "ab*"]
    elif proto == "NIC":
        f += ["C", "25", "404", "40", "3714", "FBCD", "2816", "3714", "26", "0000", "00", f"{fno:06d}", "ab*"]
    elif proto == "VAHAN":
        f += ["C", "25", "404", "40", "3714", "FBCD", "2816", "3714", "26", "0000", "00", f"{fno:06d}", "00AB*"]
    else:                                                   # NSOP: ... frame, an1, an2, odometer, (0,0,0)
        f += ["C", "25", "404", "40", "3714", "FBCD", "2816", "3714", "26", "0000", "00", f"{fno:06d}", "0.0", "0.0", "0", "(0", "0", "0)*"]
    return ",".join(f)


def stream(proto, state, start_s, gaps, **kw):
    """Packets of one state: first at start_s, then one per gap (seconds).  Returns (frames, next_start)."""
    t, out = start_s, []
    for g in [0] + list(gaps):
        t += g
        out.append(pvt(proto, T0 + timedelta(seconds=t), state, fno=int(start_s) + len(out) + 1, **kw))
    return out, t


def run(tmp_path, files, mutate=None):
    d = tmp_path / "in"
    d.mkdir(exist_ok=True)
    for name, frames in files.items():
        (d / name).write_text("\n".join(frames), encoding="utf-8")
    cfg = copy.deepcopy(CFG)
    if mutate:
        mutate(cfg["operating_intervals"])
    return run_analysis(cfg, BASE, input_dir=str(d)), cfg


def summary(res, ip=None):
    o = next(o for ds in res["datasets"] for o in ds["operating"] if ip is None or o["ip"] == ip)
    return {r["state"]: r for r in o["summary"]}, o


@pytest.mark.parametrize("proto", ["AIS140", "NIC", "VAHAN", "NSOP"])
def test_all_protocols_state_fields_and_perfect_stream(tmp_path, proto):
    a, t = stream(proto, ACTIVE, 0, [10] * 19)                          # 20 packets, 190 s
    n, t = stream(proto, NORMAL, t + 120, [120] * 9)                    # 10 packets
    s, _ = stream(proto, STANDBY, t + 600, [600] * 4)                   # 5 packets, IP1 standby = 600 s
    res, _ = run(tmp_path, {"ip1_data.txt": a + n + s}, lambda oi: oi["protocol_by_file"].update({"ip1_*": proto}))
    sm, o = summary(res)
    assert o["protocol"] == proto
    assert (sm["Active"]["expected"], sm["Active"]["received"], sm["Active"]["missing"], sm["Active"]["loss"]) == (20, 20, 0, 0)
    assert (sm["Normal"]["expected"], sm["Normal"]["received"], sm["Normal"]["missing"]) == (10, 10, 0)
    assert (sm["Standby"]["expected"], sm["Standby"]["received"], sm["Standby"]["missing"]) == (5, 5, 0)
    assert [x["state"] for x in o["segments"]] == ["Active", "Normal", "Standby"]       # transitions, in time order
    assert sm["Active"]["duration_s"] == 190 and sm["Standby"]["interval_s"] == 600 and not o["odd"]


def test_nsop_detected_from_header_without_config(tmp_path):
    a, _ = stream("NSOP", ACTIVE, 0, [10] * 5)
    res, _ = run(tmp_path, {"ip3_data.txt": a})
    sm, o = summary(res)
    assert o["protocol"] == "NSOP" and sm["Active"]["received"] == 6


def test_missing_packets_in_every_interval(tmp_path):
    # Active: 23 slots, 3 consecutive lost; Normal: 10 slots, 2 separate losses; Standby(IP1 600 s): 6 slots, 1 lost
    a, _ = stream("AIS140", ACTIVE, 0, [10] * 5 + [40] + [10] * 13)                 
    n, _ = stream("AIS140", NORMAL, 5000, [120, 240, 120, 240, 120, 120, 120])      # 8 packets, 2 single losses => expected 10
    s, _ = stream("AIS140", STANDBY, 20000, [600, 1200, 600, 600, 600])             # 6 packets, 1 loss => expected 7
    res, _ = run(tmp_path, {"ip1_data.txt": a + n + s})
    sm, _ = summary(res)
    assert (sm["Active"]["expected"], sm["Active"]["received"], sm["Active"]["missing"]) == (23, 20, 3)
    assert abs(sm["Active"]["loss"] - 3 / 23) < 1e-12
    assert (sm["Normal"]["expected"], sm["Normal"]["received"], sm["Normal"]["missing"]) == (10, 8, 2)
    assert (sm["Standby"]["expected"], sm["Standby"]["received"], sm["Standby"]["missing"]) == (7, 6, 1)


@pytest.mark.parametrize("gap", [8, 9, 10, 11, 12])
def test_timestamp_tolerance_minus2_to_plus2_is_never_missing(tmp_path, gap):
    f, _ = stream("AIS140", ACTIVE, 0, [gap] * 30)
    sm, _ = summary(run(tmp_path, {"ip1_data.txt": f})[0])
    a = sm["Active"]
    assert (a["missing"], a["outside_tol"], a["extra"], a["expected"]) == (0, 0, 0, 31)


def test_mixed_jitter_has_no_false_loss_or_drift(tmp_path):
    gaps = [8, 12, 9, 11, 10, 12, 8, 10] * 25
    f, _ = stream("AIS140", ACTIVE, 0, gaps)
    a = summary(run(tmp_path, {"ip1_data.txt": f})[0])[0]["Active"]
    assert (a["expected"], a["received"], a["missing"], a["outside_tol"]) == (201, 201, 0, 0)


def test_outside_tolerance_is_flagged_but_not_missing_and_early_packet_is_extra(tmp_path):
    f, _ = stream("AIS140", ACTIVE, 0, [10, 10, 13, 10, 6, 10, 3, 7, 10])       # 13 and 6 outside +-2; the packet 3 s after 6-gap packet is extra
    a = summary(run(tmp_path, {"ip1_data.txt": f})[0])[0]["Active"]
    assert a["missing"] == 0 and a["outside_tol"] == 2 and a["extra"] == 1


def test_standby_expected_differs_for_ip1_and_ip3(tmp_path):
    s, _ = stream("AIS140", STANDBY, 0, [600, 600, 600, 600])                    # same data in both files
    res, _ = run(tmp_path, {"ip1_data.txt": s, "ip3_data.txt": s})
    a = summary(res, "IP1")[0]["Standby"]
    b = summary(res, "IP3")[0]["Standby"]
    assert (a["interval_s"], a["expected"], a["missing"]) == (600, 5, 0)
    assert (b["interval_s"], b["expected"], b["missing"]) == (120, 21, 16)       # 600 s gaps against a 120 s expectation: 4 x (5-1)


def test_ip_without_configured_standby_interval_is_na(tmp_path):
    s, _ = stream("AIS140", STANDBY, 0, [600] * 3)
    r = summary(run(tmp_path, {"ip2_data.txt": s})[0])[0]["Standby"]
    assert r["interval_s"] is None and r["expected"] == "N/A" and r["loss"] == "N/A" and r["received"] == 4


def test_state_needs_all_three_fields_and_odd_packets_are_listed(tmp_path):
    fr = [pvt("AIS140", T0 + timedelta(seconds=10 * i), st, fno=100 + i) for i, st in enumerate([
        ACTIVE, ACTIVE,
        ("1", "1", "0.5"),        # external battery not above 1.0 V -> not Active -> Unclassified
        ("0", "0", "5.0"),        # not 0.0 V -> never Standby
        ("1", "0", "0.0"),        # ignition on with main power off -> Unclassified
        ("1", "1", "abc"),        # unreadable voltage -> Invalid state
        ("2", "1", "12.0"),       # ignition not 0/1 -> Invalid state
        ACTIVE, ACTIVE])]
    res, _ = run(tmp_path, {"ip1_data.txt": fr})
    sm, o = summary(res)
    assert sm["Active"]["segments"] == 2 and sm["Active"]["received"] == 4 and sm["Active"]["missing"] == 0      # odd packets never bridge slots
    assert sm["Standby"]["packets"] == 0
    assert sum(x["packets"] for x in o["odd"] if x["state"] == "Unclassified") == 3
    assert sum(x["packets"] for x in o["odd"] if x["state"] == "Invalid state") == 2


def test_history_packets_counted_by_default_and_switchable(tmp_path):
    live, t = stream("AIS140", ACTIVE, 0, [10, 10, 10])
    hist = [pvt("AIS140", T0 + timedelta(seconds=40), ACTIVE, "NR", 2, "H", fno=900), pvt("AIS140", T0 + timedelta(seconds=50), ACTIVE, "NR", 2, "H", fno=901)]
    r1 = summary(run(tmp_path, {"ip1_data.txt": live + hist})[0])[0]["Active"]
    assert (r1["expected"], r1["received"], r1["missing"], r1["history"], r1["live"]) == (6, 6, 0, 2, 4)
    r2 = summary(run(tmp_path, {"ip1_data.txt": live + hist}, lambda oi: oi.update(count_history_packets=False))[0])[0]["Active"]
    assert (r2["expected"], r2["received"], r2["history"]) == (4, 4, 0)


def test_duplicates_and_out_of_order_packets_are_safe(tmp_path):
    f, _ = stream("AIS140", ACTIVE, 0, [10] * 9)
    shuffled = [f[5], f[0], f[9], f[1], f[2], f[2], f[3], f[4], f[6], f[7], f[8]]        # out of order + one exact duplicate
    a = summary(run(tmp_path, {"ip1_data.txt": shuffled})[0])[0]["Active"]
    assert (a["expected"], a["received"], a["missing"], a["extra"]) == (10, 10, 0, 0)



def test_alert_and_health_packets_are_not_normal_packets(tmp_path):
    f, _ = stream("AIS140", ACTIVE, 0, [10] * 4)
    extra = [pvt("AIS140", T0 + timedelta(seconds=25), ACTIVE, "OS", 17, "L", fno=700), pvt("AIS140", T0 + timedelta(seconds=26), ACTIVE, "HP", 1, "L", fno=701)]
    a = summary(run(tmp_path, {"ip1_data.txt": f + extra})[0])[0]["Active"]
    assert (a["packets"], a["regular"], a["alert"], a["health"], a["extra"], a["missing"], a["expected"]) == (7, 5, 1, 1, 0, 0, 5)     # never slots


def test_time_jump_starts_new_interval_instead_of_huge_loss(tmp_path):
    f, _ = stream("AIS140", ACTIVE, 0, [10] * 4)
    g, _ = stream("AIS140", ACTIVE, 5 * 86400, [10] * 4)
    a = summary(run(tmp_path, {"ip1_data.txt": f + g})[0])[0]["Active"]
    assert a["segments"] == 2 and a["missing"] == 0 and a["expected"] == 10



def test_excel_summary_sheet_holds_interval_report_in_hours_and_no_notes(tmp_path):
    a, t = stream("AIS140", ACTIVE, 0, [10] * 5 + [30] + [10] * 4)             # 11 received, 2 missing => expected 13
    n, _ = stream("AIS140", NORMAL, 7200, [120] * 30)                          # 31 packets, 3600 s = 1 hour
    res, cfg = run(tmp_path, {"ip1_data.txt": a + n})
    out = tmp_path / "r.xlsx"
    ReportBuilder(res, cfg).build(str(out))
    wb = load_workbook(out)
    assert wb.sheetnames == ["Overall Summary"]                                  # one sheet only
    ws = wb["Overall Summary"]
    col_a = [r[0].value for r in ws.iter_rows() if r[0].value]
    assert not any(str(v).startswith(("3. NOTES", "DEVICE CLOCK", "5. HOW THE INTERVAL")) for v in col_a)
    for title in ("3. DETAILED", "4. PACKETS RECEIVED AND READ", "5. TIME COVERED", "6. RECORDS IN THE FILE"):
        assert any(str(v).startswith(title) for v in col_a), title
    det = [r for r in ws.iter_rows() if r[0].value == "IP" and r[3].value == "Interval No."][0]
    names = [c.value for c in det if c.value]
    for col in ("Protocol", "Expected Interval (Seconds)", "Started (UTC)", "Ended (UTC)", "Started (IST)", "Ended (IST)", "Duration (Hours and Minutes)",
                "Expected Packets", "Received Packets", "Missing Packets", "Packet Loss %", "Angle-Based Packets", "Other Packets"):
        assert col in names
    assert names.index("Started (UTC)") < names.index("Ended (UTC)") < names.index("Started (IST)") < names.index("Ended (IST)")
    assert "Timestamp Tolerance" not in names
    rows = []
    for r in ws.iter_rows(min_row=det[0].row + 1, max_row=det[0].row + 2):
        rows.append({nm: c.value for nm, c in zip(names, r)})
    act, nor = rows
    assert (act["IP"], act["Protocol"], act["Operating Interval"], act["Expected Interval (Seconds)"], act["Expected Packets"], act["Received Packets"], act["Missing Packets"]) == ("IP1", "AIS140", "Active", 10, 13, 11, 2)
    assert act["Packet Loss %"] == round(2 / 13 * 100, 2)
    assert nor["Duration (Hours and Minutes)"] == "1 hour 0 minutes" and nor["Missing Packets"] == 0
    pk = [r for r in ws.iter_rows() if r[0].value == "IP" and r[2].value == "Total Packets Received"][0]
    assert [c.value for c in pk][3] == "Total Packets Read" and "Normal Packets Read" not in [c.value for c in pk]
    assert all(not w._charts for w in wb)
    out2 = tmp_path / "d.xlsx"
    ReportBuilder(res, cfg).build(str(out2), details=True)
    assert "Notes" in load_workbook(out2).sheetnames                              # notes still available on request


def test_every_packet_lands_in_exactly_one_interval_and_category(tmp_path):
    a, t = stream("AIS140", ACTIVE, 0, [10] * 5 + [40] + [10] * 3)
    n, t = stream("AIS140", NORMAL, t + 120, [120, 240, 120])
    odd = [pvt("AIS140", T0 + timedelta(seconds=t + 500), ("1", "1", "0.5"), fno=9001)]
    al = [pvt("AIS140", T0 + timedelta(seconds=15), ACTIVE, "OS", 17, "L", fno=9002), pvt("AIS140", T0 + timedelta(seconds=16), ACTIVE, "HP", 1, "L", fno=9003)]
    s, _ = stream("AIS140", STANDBY, t + 1000, [600, 600])
    res, _ = run(tmp_path, {"ip1_data.txt": a + n + odd + al + s})
    o = summary(res)[1]
    total = len(a) + len(n) + 1 + 2 + len(s)
    assert sum(x["packets"] for x in o["segments"]) == o["recon"]["read"] == total                  # nothing dropped, nothing counted twice
    cats = ["regular_Active", "regular_Normal", "regular_Standby", "angle", "extra", "alert", "health", "other", "normal_odd_state", "normal_skipped"]
    assert sum(o["recon"].get(c, 0) for c in cats) == total
    ts = [x["start"] for x in o["segments"]]
    assert ts == sorted(ts)                                                                       # intervals follow device time, not file order


def test_ip_is_found_in_file_name_or_config_mapping(tmp_path):
    from src.operating_intervals import ip_label
    assert ip_label("network-rawdata-export-ip3.xlsx") == "IP3" and ip_label("ip1_data_report.txt") == "IP1"
    assert ip_label("RawData_mvt.xlsx") is None
    assert ip_label("RawData_mvt.xlsx", {"ip_by_file": {"rawdata_mvt*": "IP1"}}) == "IP1"



def test_excel_has_blank_row_and_result_row_per_file(tmp_path):
    s1, _ = stream("AIS140", ACTIVE, 0, [10] * 4)
    s2, _ = stream("AIS140", NORMAL, 0, [120] * 3)
    res, cfg = run(tmp_path, {"ip1_a.txt": s1, "ip3_b.txt": s2})
    out = tmp_path / "r.xlsx"
    ReportBuilder(res, cfg).build(str(out))
    ws = load_workbook(out)["Overall Summary"]
    col_a = [(r[0].row, r[0].value) for r in ws.iter_rows()]
    results = [(n, v) for n, v in col_a if v and str(v).startswith("RESULT - ")]
    assert len(results) == 2                                                              # one RESULT row per file in the detailed table
    det_start = next(n for n, v in col_a if v and str(v).startswith("3. DETAILED"))
    first, second = [(n, v) for n, v in results if n > det_start]
    assert not any(str(v).startswith(("3. OPERATING", "8. PACKET INTERVAL")) for _, v in col_a)
    assert "ip1_a.txt" in first[1] and "ip3_b.txt" in second[1]
    assert ws.cell(first[0] + 1, 1).value is None                                         # blank spacer row between the two files
    names = [c.value for c in next(r for r in ws.iter_rows() if r[0].value == "IP" and r[3].value == "Interval No.")]
    row = {nm: c.value for nm, c in zip(names, ws[first[0]])}
    assert row["Expected Packets"] == 5 and row["Received Packets"] == 5 and row["Missing Packets"] == 0 and row["Total Packets in Interval (all types)"] == 5



def test_intervals_cover_the_file_from_first_to_last_packet(tmp_path):
    al0 = [pvt("AIS140", T0 - timedelta(seconds=7), ACTIVE, "OS", 17, "L", fno=800)]                 # an ALERT is the very first packet of the file
    a, _ = stream("AIS140", ACTIVE, 0, [10] * 5)                                                      # 0..50 s
    n, _ = stream("AIS140", NORMAL, 50 + 200, [120] * 3)                                              # 250..610 s : 200 s between the two intervals
    hp = [pvt("AIS140", T0 + timedelta(seconds=640), NORMAL, "HP", 1, "L", fno=801)]                  # a HEALTH packet is the very last packet
    res, _ = run(tmp_path, {"ip1_data.txt": al0 + a + n + hp})
    o = summary(res)[1]
    span = res["datasets"][0]["overall"]["span"]
    assert o["first"] == span["first"] == o["segments"][0]["start"]                                   # first interval starts at the first packet (any type)
    assert o["last"] == span["last"] == o["segments"][-1]["end"]                                      # last interval ends at the last packet
    inside = sum(s["duration_s"] for s in o["segments"])
    assert (o["last"] - o["first"]).total_seconds() == 647 and inside == 647 - 200                   # only the gap between the two intervals is outside


