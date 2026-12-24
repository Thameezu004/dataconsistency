"""Local PacketScope web application. Start with python web.py --open."""
import argparse
import json
import os
import re
import shutil
import threading
import traceback
import webbrowser
from datetime import date, datetime
from functools import lru_cache
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from urllib.parse import parse_qs, quote, urlsplit
from zipfile import BadZipFile
import fitz

from src.data_loader import SUPPORTED
from src.network_report import report_pdf
from src.web_analysis import generate_report
from src.web_history import read_report, read_totals, report_identity


BASE = Path(__file__).resolve().parent
ASSETS = BASE / "web"
STATIC = {
    "index.html": "text/html; charset=utf-8",
    "style.css": "text/css",
    "app.js": "text/javascript",
    "charts.js": "text/javascript",
    "icons.svg": "image/svg+xml",
    "logo.svg": "image/svg+xml",
    "kingsTrack.png": "image/png",
    "inter.woff2": "font/woff2",
}
EXCEL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PERIOD = re.compile(r"_(AllDates|\d{4}-\d{2}-\d{2}|(?:start|[\d-]+)_to_(?:end|[\d-]+))_(\d{8}_\d{6})(?:_\d+)?$")


def file_info(path):
    info = path.stat()
    return {"name": path.name, "size": info.st_size,
            "modified": datetime.fromtimestamp(info.st_mtime).astimezone().isoformat()}


def report_info(path):
    info = file_info(path)
    match = PERIOD.search(path.stem)
    device, network = report_identity(path, path.stat().st_mtime_ns)
    info.update(device=device, network=network, period=match[1] if match else "")
    return info


def available_files(folder, extensions):
    if not folder.is_dir():
        return []
    return [path for path in folder.iterdir() if path.suffix.lower() in extensions
            and not path.name.startswith(("~$", ".")) and path.is_file() and not path.is_symlink()]


@lru_cache(maxsize=256)
def daily_counts(path, modified):
    # The modification timestamp invalidates the cache when a workbook is replaced.
    return read_totals(path)


class Workspace:
    def __init__(self, base_dir):
        self.base = Path(base_dir).resolve()
        # The IMEI, period and timestamp can push the full filename past MAX_PATH.
        if os.name == "nt" and not str(self.base).startswith("\\\\"):
            self.base = Path("\\\\?\\" + str(self.base))
        self.config = json.loads((self.base / "config.json").read_text(encoding="utf-8"))
        self.inputs = self.base / self.config["input_dir"]
        self.outputs = self.base / self.config["output_dir"]
        self.lock = threading.Lock()
        self.job = {"state": "idle"}
        self.latest = None
        self.cancel_requested = False

    def reports(self):
        books = []
        for path in available_files(self.outputs, {".xlsx"}):
            try:
                books.append(report_info(path))
            except (OSError, KeyError, ValueError, BadZipFile):
                continue
        books.sort(key=lambda info: info["modified"], reverse=True)
        return books

    def library(self):
        files = sorted(available_files(self.inputs, SUPPORTED))
        return {
            "files": [file_info(p) for p in files], "reports": self.reports(), "job": self.job,
            "config": {"timezone": self.config["date_timezone"],
                       "merge": self.config.get("dataset_mode") == "merged",
                       "details": self.config.get("detail_sheets", False),
                       "input": self.config["input_dir"], "output": self.config["output_dir"],
                       "intervals": self.config.get("operating_intervals", {}).get("expected_seconds", {})},
        }

    def workbook(self, name):
        for path in available_files(self.outputs, {".xlsx"}):
            if path.name == name:
                return path
        raise FileNotFoundError("Report not found. Refresh the report list.")

    def summary(self, path):
        latest = self.latest
        result = latest if latest and latest["filename"] == path.name else read_report(path)
        _, network = report_identity(path, path.stat().st_mtime_ns)
        return {**result, "network": network}

    def trend(self, path):
        """One point per report date for the selected device, ending at this report."""
        selected = report_info(path)
        end = selected["period"]
        if not selected["device"].isdigit() or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", end):
            return []
        by_day = {end: path}
        for entry in self.reports():
            day = entry["period"]
            if entry["device"] == selected["device"] and len(day) == 10 and day < end:
                by_day.setdefault(day, self.outputs / entry["name"])
        points = []
        for day in sorted(by_day)[-30:]:
            book = by_day[day]
            try:
                counts = daily_counts(book, book.stat().st_mtime_ns)
                points.append({"date": day, "name": book.name, **counts})
            except (OSError, ValueError, KeyError, BadZipFile):
                continue
        return points

    def upload(self, name, stream, length):
        if (not name or name.startswith(("~$", ".", " ")) or len(name) > 220
                or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
                or Path(name).suffix.lower() not in SUPPORTED
                or re.match(r"^(?:CON|AUX|PRN|NUL|COM\d|LPT\d)\.", name, re.I)):
            raise ValueError("Choose a valid TXT, LOG, CSV, TSV, XLSX or XLSM file.")
        if length < 1:
            raise ValueError("The file is empty.")
        self.inputs.mkdir(parents=True, exist_ok=True)
        target = self.inputs / name
        if target.exists():
            raise FileExistsError(f"{name} already exists. Rename the new file to keep both.")
        with TemporaryDirectory(dir=self.inputs) as staging:
            temp = Path(staging) / "upload"
            with temp.open("wb") as out:
                while length:
                    block = stream.read(min(length, 1024 * 1024))
                    if not block:
                        raise ValueError("Upload interrupted.")
                    out.write(block)
                    length -= len(block)
            # Publish only complete files. Both operations refuse existing destinations.
            publish = os.rename if os.name == "nt" else os.link
            publish(temp, target)
        return file_info(target)

    def remove_input(self, entry):
        with self.lock:
            if self.job["state"] == "running":
                raise FileExistsError("Wait for the report to finish before removing files.")
            if not isinstance(entry, dict):
                raise ValueError("Select an input file.")
            source = next((p for p in available_files(self.inputs, SUPPORTED)
                           if p.name == entry.get("name")), None)
            if source is None:
                raise FileNotFoundError("Input file no longer available. Refresh the list.")
            if file_info(source) != entry:
                raise FileExistsError("This file has changed. Refresh the list and try again.")
            archive = self.inputs.parent / "removed"
            archive.mkdir(exist_ok=True)
            folder = Path(mkdtemp(dir=archive, prefix=datetime.now().strftime("%Y%m%d-%H%M%S-")))
            try:
                source.rename(folder / source.name)
            except OSError:
                folder.rmdir()
                raise ValueError("Could not move this file. Close it in Excel and try again.")
            return {"folder": folder.name}

    def start(self, request):
        if not isinstance(request, dict):
            raise ValueError("Expected report options.")
        names = request.get("files")
        files = {p.name: p for p in available_files(self.inputs, SUPPORTED)}
        if (not isinstance(names, list) or not names
                or any(not isinstance(n, str) or n not in files for n in names)
                or len(set(names)) != len(names)):
            raise ValueError("Select one or more available files.")
        opts = {k: request.get(k) or None for k in ("date_from", "date_to")}
        network = request.get("network")
        if network is not None:
            if network not in ("2G", "4G"):
                raise ValueError("Choose 2G or 4G.")
            opts["network"] = network
            ports = request.get("ports", {})
            if not isinstance(ports, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in ports.items()):
                raise ValueError("Enter valid IP and port values.")
            opts["ports"] = {k: v.strip() for k, v in ports.items() if k.strip() and v.strip()}
            emg_ip = request.get("emg_ip")
            if emg_ip is not None and (not isinstance(emg_ip, str) or emg_ip not in ("", "IP1", "IP2", "IP3", "IP4", "IP5", "IP6")):
                raise ValueError("Choose a valid EMG server IP.")
            opts["emg_ip"] = emg_ip or None
        for value in (opts["date_from"], opts["date_to"]):
            if value and (not isinstance(value, str) or date.fromisoformat(value).isoformat() != value):
                raise ValueError("Use YYYY-MM-DD for dates.")
        if opts["date_from"] and opts["date_to"] and opts["date_from"] > opts["date_to"]:
            raise ValueError("Choose an end date on or after the start date.")
        opts["timezone"] = request.get("timezone", self.config["date_timezone"])
        if opts["timezone"] not in ("IST", "UTC"):
            raise ValueError("Choose IST or UTC.")
        for key in ("merge", "details"):
            if not isinstance(request.get(key, False), bool):
                raise ValueError("Invalid report options.")
            opts[key] = request.get(key, False)
        # Network PDFs need one row per uploaded IP so ports and packet totals stay separate.
        if network is not None:
            opts["merge"] = False
        with self.lock:
            if self.job["state"] == "running":
                raise FileExistsError("A report is already running.")
            if any(not files[n].is_file() or files[n].is_symlink() for n in names):
                raise ValueError("An input file was removed. Refresh the list.")
            self.progress("Preparing files")
            worker = threading.Thread(target=self.run, args=([files[n] for n in names], opts))
            worker.start()
            return self.job

    def progress(self, message):
        self.job = {"state": "running", "message": message}

    def stop(self):
        with self.lock:
            if self.job["state"] != "running":
                raise ValueError("No report is currently running.")
            self.cancel_requested = True
            self.job = {"state": "stopping", "message": "Stopping report generation…"}

    def run(self, files, options):
        try:
            with TemporaryDirectory() as folder:
                for file in files:
                    shutil.copyfile(file, Path(folder) / file.name)
                result = generate_report(self.base, folder, self.outputs, progress=self.progress, **options)
            if self.cancel_requested:
                self.cancel_requested = False
                self.job = {"state": "idle"}
                return
            self.latest = result
            self.job = {"state": "done", "filename": result["filename"]}
        except Exception as exc:
            traceback.print_exc()
            message = "Could not read the Excel file. Check its format." if isinstance(exc, BadZipFile) else str(exc)
            self.job = {"state": "error", "message": message or "Report generation failed."}


class Handler(BaseHTTPRequestHandler):
    def headers_for(self, status, mime, size, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'")
        if filename:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(filename))
        self.end_headers()

    def json(self, data, status=200):
        body = json.dumps(data, allow_nan=False).encode()
        self.headers_for(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def serve_file(self, path, mime, download=False):
        with path.open("rb") as stream:
            self.headers_for(200, mime, os.fstat(stream.fileno()).st_size, path.name if download else None)
            shutil.copyfileobj(stream, self.wfile)

    def route(self):
        host = self.headers.get("Host", "")
        if host.split(":")[0] not in ("localhost", "127.0.0.1"):
            return self.json({"error": "Local access only."}, 403)
        url = urlsplit(self.path)
        name = parse_qs(url.query).get("name", [""])[0]
        workspace = self.server.workspace
        if self.command == "POST":
            if self.headers.get("X-PacketScope") != "1":
                return self.json({"error": "Open the local dashboard to continue."}, 403)
            size = int(self.headers.get("Content-Length", "0"))
            if url.path == "/api/files":
                return self.json(workspace.upload(name, self.rfile, size), 201)
            if url.path == "/api/files/remove" and 0 < size <= 8192:
                return self.json(workspace.remove_input(json.loads(self.rfile.read(size))))
            if url.path == "/api/job/stop":
                workspace.stop()
                return self.json(workspace.job)
            if url.path == "/api/reports" and 0 < size <= 1024 * 1024:
                return self.json(workspace.start(json.loads(self.rfile.read(size))), 202)
            raise ValueError("Invalid request.")
        if url.path == "/api/library":
            return self.json(workspace.library())
        if url.path == "/api/job":
            return self.json(workspace.job)
        if url.path in ("/api/download", "/api/report", "/api/trend", "/api/pdf", "/api/png"):
            path = workspace.workbook(name)
            if url.path == "/api/pdf":
                report = workspace.summary(path)
                network = parse_qs(url.query).get("network", [None])[0]
                if network not in ("2G", "4G"):
                    raise ValueError("Select a report for the requested network.")
                pdf = report_pdf({**report, "network": network}, workspace.config)
                filename = f"TATA-MOTORS-{network}-{report['imeis'][0]}-{report['date_from'] or 'AllDates'}.pdf"
                self.headers_for(200, "application/pdf", len(pdf), filename)
                self.wfile.write(pdf)
                return
            if url.path == "/api/png":
                report = workspace.summary(path)
                network = parse_qs(url.query).get("network", [None])[0]
                if network not in ("2G", "4G"):
                    raise ValueError("Select a report for the requested network.")
                pdf = report_pdf({**report, "network": network}, workspace.config)
                document = fitz.open(stream=pdf, filetype="pdf")
                image = document[0].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).tobytes("png")
                document.close()
                self.headers_for(200, "image/png", len(image), f"TATA-MOTORS-{network}-{report['imeis'][0]}.png")
                self.wfile.write(image)
                return
            if url.path == "/api/download":
                return self.serve_file(path, EXCEL, True)
            if url.path == "/api/trend":
                return self.json(workspace.trend(path))
            return self.json(workspace.summary(path))
        asset = url.path.removeprefix("/") or "index.html"
        if asset in STATIC:
            return self.serve_file(ASSETS / asset, STATIC[asset])
        self.json({"error": "Page not found."}, 404)

    def do_GET(self):
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except FileNotFoundError as exc:
            self.json({"error": str(exc)}, 404)
        except FileExistsError as exc:
            self.json({"error": str(exc)}, 409)
        except (ValueError, BadZipFile) as exc:
            self.json({"error": str(exc)}, 400)
        except Exception:
            traceback.print_exc()
            self.json({"error": "Could not process this file. Check the local server for details."}, 500)

    do_POST = do_GET


def create_server(base_dir=BASE, port=0):
    workspace = Workspace(base_dir)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.workspace = workspace
    return server


def already_running(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/")
        response = connection.getresponse()
        return response.status == 200 and b"<title>PacketScope" in response.read(1024)
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Start the PacketScope dashboard")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    parser.add_argument("--open", action="store_true", help="Open the dashboard in your default browser")
    args = parser.parse_args()
    if args.open and already_running(args.port):
        webbrowser.open(f"http://127.0.0.1:{args.port}/")
        raise SystemExit(0)
    with create_server(BASE, args.port) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"PacketScope is running at {url} (Ctrl+C to stop)", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
