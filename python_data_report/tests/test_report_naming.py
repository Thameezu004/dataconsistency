import os
import subprocess
import sys

from openpyxl import load_workbook

from conftest import BASE, at, frame, hel


def make(tmp_path, files):
    d = tmp_path / "in"
    d.mkdir()
    for name, imei in files.items():
        (d / name).write_text("\n".join([hel()] + [frame(at(t), fno=4 * (t // 20 + 1), imei=imei) for t in range(0, 100, 20)]), encoding="utf-8")
    return str(d)


def run(tmp_path, files):
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, os.path.join(BASE, "main.py"), "run", "--input", make(tmp_path, files), "--output", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
    name = os.listdir(out)[0]
    return name, load_workbook(out / name)["Overall Summary"]


def test_one_file_uses_its_imei(tmp_path):
    name, ws = run(tmp_path, {"a.txt": "861329085729854"})
    assert name.startswith("861329085729854-Data-consistency-report_")
    assert ws["A7"].value == "Device IMEI" and ws["B7"].value == "861329085729854"


def test_many_files_different_imei(tmp_path):
    name, ws = run(tmp_path, {"a.txt": "861329085729854", "b.txt": "866709876523456"})
    assert name.startswith("Multiple-device-Data-consistency-report_")
    imei_row = next(r for r in ws.iter_rows(min_row=10, max_row=14) if r[0].value == "IMEI")
    assert [c.value for c in imei_row[1:3]] == ["861329085729854", "866709876523456"]     # which file used which IMEI


def test_many_files_same_imei(tmp_path):
    name, _ = run(tmp_path, {"a.txt": "861329085729854", "b.txt": "861329085729854"})
    assert name.startswith("861329085729854-Data-consistency-report_")


def test_explicit_prefix_overrides_auto():
    from src.report_naming import file_name
    ds = [{"imeis": ["1"]}]
    assert file_name({"report_name_prefix": "Proj-", "report_title": "R"}, ds, "t", "s") == "Proj-R_t_s.xlsx"
    assert file_name({"report_name_prefix": "", "report_title": "R"}, ds, "t", "s") == "R_t_s.xlsx"
    assert file_name({"report_title": "R"}, [{"imeis": []}], "t", "s").startswith("Unknown-device-R")
