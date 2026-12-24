"""The chosen network and the uploaded device identity are independent."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from openpyxl import Workbook, load_workbook

from conftest import BASE, CFG, at, frame
from src.analysis import run_analysis
from src.web_analysis import generate_report


@pytest.mark.parametrize("imei", ["868221079910603", "333333333333333"])
def test_same_uploaded_excel_supports_either_network(tmp_path, imei):
    book = Workbook()
    book.active.append([frame(at(0), imei=imei)])
    book.active.append([int(imei), "", "", frame(at(20), imei="", fno=2)])
    book.save(tmp_path / "IP1-4G.xlsx")
    book.close()
    with TemporaryDirectory() as output:
        for network in ("2G", "4G"):
            report = generate_report(BASE, tmp_path, output, network=network)
            assert report["imeis"] == [imei]
            assert report["datasets"][0]["counts"]["unique"] == 2
            assert report["filename"].startswith(f"{imei}-{network}-")
            with closing(load_workbook(Path(output) / report["filename"], read_only=True)) as saved:
                sheet = saved["Overall Summary"]
                assert sheet["A1"].value == f"{network} DATA CONSISTENCY REPORT"
                assert sheet["B7"].value == imei


def test_no_silent_selection_between_devices(tmp_path):
    for i in (1, 3):
        (tmp_path / f"IP{i}.txt").write_text(frame(at(0), imei=str(i)*15), encoding="utf-8")
    with pytest.raises(ValueError, match="multiple IMEIs"):
        run_analysis(CFG, BASE, input_dir=tmp_path, network="2G")
    assert len(run_analysis(CFG, BASE, input_dir=tmp_path)["datasets"]) == 2
