"""Exercise the local server with isolated input and output folders."""
import json
import shutil
import time
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest
from openpyxl import load_workbook

from conftest import BASE, at, frame
from src.web_analysis import generate_report
from web import Workspace, create_server


@pytest.fixture
def workspace(tmp_path):
    for name in ("config.json", "alert_map.json", "parser_config.json"):
        shutil.copy(Path(BASE) / name, tmp_path)
    (tmp_path / "input" / "raw_data").mkdir(parents=True)
    (tmp_path / "output").mkdir()
    return tmp_path


@contextmanager
def running_server(workspace):
    with create_server(workspace, port=0) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/api"
        finally:
            server.shutdown()
            thread.join()


def post(url, data):
    headers = {"X-PacketScope": "1", "Content-Type": "application/octet-stream"}
    if isinstance(data, dict):
        headers["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    with urlopen(Request(url, data=data, headers=headers), timeout=5) as response:
        return response.status


def get_json(url):
    with urlopen(url, timeout=5) as response:
        return json.load(response)


def test_remove_preserves_inputs_and_reports(workspace):
    saved = workspace / "output" / "saved.txt"
    saved.write_bytes(b"report")
    with running_server(workspace) as api:
        for raw in (b"first", b"second"):
            post(api + "/files?name=IP1.txt", raw)
            entry = get_json(api + "/library")["files"][0]
            for bad, status in [({"name": "../../output/saved.txt"}, 404),
                                ({**entry, "size": 0}, 409)]:
                with pytest.raises(HTTPError) as err:
                    post(api + "/files/remove", bad)
                assert err.value.code == status
            assert post(api + "/files/remove", entry) == 200
            assert get_json(api + "/library")["files"] == []
    assert saved.read_bytes() == b"report"
    archived = (workspace / "input" / "removed").glob("*/IP1.txt")
    assert sorted(p.read_bytes() for p in archived) == [b"first", b"second"]


def test_generate_download_and_reopen(workspace):
    raw = "\n".join(frame(at(i * 20), fno=i + 1) for i in range(3)).encode()
    with running_server(workspace) as api:
        assert post(api + "/files?name=IP1.txt", raw) == 201
        files = get_json(api + "/library")["files"]
        assert [(f["name"], f["size"]) for f in files] == [("IP1.txt", len(raw))]
        options = {
            "files": ["IP1.txt"], "date_from": "2026-11-03", "date_to": "2026-11-03",
            "timezone": "IST", "merge": False, "details": False,
        }
        assert post(api + "/reports", options) == 202
        deadline = time.monotonic() + 10
        job = get_json(api + "/job")
        while job["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            job = get_json(api + "/job")
        assert job["state"] == "done", job
        query = "?" + urlencode({"name": job["filename"]})
        report = get_json(api + "/report" + query)
        assert report["datasets"][0]["counts"]["unique"] == 3
        with urlopen(api + "/download" + query, timeout=5) as response:
            workbook = load_workbook(BytesIO(response.read()), read_only=True)
            assert workbook.sheetnames == ["Overall Summary"]
            workbook.close()

    # A new process must be able to read the workbook without the generation cache.
    with running_server(workspace) as api:
        assert get_json(api + "/library")["reports"][0]["name"] == job["filename"]
        archived = get_json(api + "/report" + query)
        assert archived["filename"] == job["filename"]
        assert archived["datasets"][0]["counts"]["unique"] == 3


def test_reject_unsafe_upload_overwrite_and_empty_selection(workspace):
    with running_server(workspace) as api:
        assert post(api + "/files?name=IP1.txt", b"original") == 201
        with pytest.raises(HTTPError) as error:
            post(api + "/files?name=IP1.txt", b"replacement")
        assert error.value.code == 409
        assert (workspace / "input" / "raw_data" / "IP1.txt").read_bytes() == b"original"
        with pytest.raises(HTTPError) as error:
            post(api + "/files?name=..%2Foutside.txt", b"invalid")
        assert error.value.code == 400
        assert not (workspace / "input" / "outside.txt").exists()
        with pytest.raises(HTTPError) as error:
            post(api + "/reports", {"files": []})
        assert error.value.code == 400
        assert get_json(api + "/library")["reports"] == []


@pytest.mark.parametrize("network,other", [("2G", "4G"), ("4G", "2G")])
def test_network_download_uses_workbook_imei_after_rename(workspace, network, other):
    imei = "353000000000001"
    local = Workspace(workspace)
    files = local.inputs
    (files / "IP1.txt").write_text("\n".join(
        frame(at(i * 20), fno=i+1, imei=imei) for i in range(3)
    ), encoding="utf-8")
    report = generate_report(local.base, files, local.outputs, network=network)
    book = local.outputs / report["filename"]
    renamed = book.with_name("renamed.xlsx")
    book.rename(renamed)
    with running_server(workspace) as api:
        entry, = get_json(api + "/library")["reports"]
        assert entry["device"] == imei
        assert entry["network"] == network
        query = "?name=renamed.xlsx&network="
        with urlopen(api + "/pdf" + query + network, timeout=5) as response:
            assert response.read(4) == b"%PDF"
            assert network + "-" + imei in response.headers["Content-Disposition"]
        with urlopen(api + "/pdf" + query + other, timeout=5) as response:
            assert other + "-" + imei in response.headers["Content-Disposition"]
            assert response.read(4) == b"%PDF"
