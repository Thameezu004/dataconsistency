from conftest import CFG, PCFG, at, frame, hel, parse
from src import data_loader


def test_valid_frame_fields():
    p = parse([frame(at(0), "IN", 7, "L", "1", 42)])[0]
    assert (p.status, p.packet_type, p.alert_id, p.live_history, p.frame_no, p.mode) == ("valid", "IN", 7, "L", 42, "1")
    assert p.imei == "861329085729854"
    assert p.ts_utc.isoformat() == "2026-11-03T10:00:00+00:00"


def test_truncated_and_wrong_field_count_are_invalid_not_dropped():
    good = frame(at(0))
    pk = parse([good[:80], good.replace(",ab*", "*"), good])
    assert [p.status for p in pk] == ["invalid", "invalid", "valid"]
    assert "incomplete" in pk[0].reason and "field count" in pk[1].reason


def test_invalid_timestamp_and_unknown_header():
    bad = frame(at(0)).replace("03112026", "99992026")
    pk = parse([bad, "$XYZ,1,2*"])
    assert pk[0].status == "invalid" and "timestamp" in pk[0].reason
    assert pk[1].status == "invalid" and "unrecognised" in pk[1].reason


def test_non_data_frames_are_skipped_and_settings_recognised():
    pk = parse(["$LGN,UNKNOWN,861329085729854,2201FE,AIS140,1,2*", hel()])
    assert pk[0].status == "skipped"
    assert pk[1].role == "settings" and pk[1].status == "valid"


def test_text_loader_rejoins_wrapped_frames(tmp_path):
    a, b = frame(at(0)), frame(at(20), fno=5)
    f = tmp_path / "wrapped.txt"
    f.write_text("rawdata\n" + a[:60] + "\n" + a[60:] + "\n" + b + "\n", encoding="utf-8")
    recs = data_loader.load_file(str(f), PCFG["tsv_columns"])
    assert [r.text for r in recs] == [a, b]


def test_tsv_platform_export_keeps_metadata(tmp_path):
    a = frame(at(0))
    f = tmp_path / "plat.txt"
    f.write_text("\t\t\t\n861329085729854\t2026-11-03 15:30:00\t2026-11-03 15:30:30\t" + a + "\t\t\n", encoding="utf-8")
    recs = data_loader.load_file(str(f), PCFG["tsv_columns"])
    assert len(recs) == 1 and recs[0].text == a
    assert recs[0].meta["platform_time_2"] == "2026-11-03 15:30:30"


def test_discover_ignores_unsupported(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    (tmp_path / "b.bin").write_text("x")
    ok, bad = data_loader.discover(str(tmp_path))
    assert len(ok) == 1 and len(bad) == 1
