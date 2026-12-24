"""Discover raw files and turn them into RawRecord frames.  No packet interpretation here."""
import bisect
import os
import re

from .models import RawRecord

SUPPORTED = {".txt", ".log", ".csv", ".tsv", ".xlsx", ".xlsm"}


def discover(input_dir):
    """-> (supported files, unsupported files). Raises FileNotFoundError if the folder is missing."""
    if not os.path.isdir(input_dir):
        raise FileNotFoundError(f"input folder not found: {input_dir}")
    ok, bad = [], []
    for name in sorted(os.listdir(input_dir)):
        p = os.path.join(input_dir, name)
        if not os.path.isfile(p) or name.startswith(("~$", ".")):
            continue
        (ok if os.path.splitext(name)[1].lower() in SUPPORTED else bad).append(p)
    return ok, bad


def _read_lines(path):
    if path.lower().endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        lines = []
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                cells = ["" if c is None else str(c) for c in row]
                while cells and not cells[-1]:
                    cells.pop()
                lines.append("\t".join(cells))
        wb.close()
        return lines
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().splitlines()


def _clean(s):
    return s.replace("_x000d_", "").replace('"', "").replace("\r", "")


def load_file(path, tsv_columns):
    """-> list[RawRecord].

    Two layouts are handled automatically:
      * platform export: one frame per row, frame in a cell starting with '$', metadata columns before it
      * plain text / single column: frames may be wrapped over several lines; everything is re-joined and cut at '$'
    """
    name = os.path.basename(path)
    lines = _read_lines(path)
    tsv = any("\t" in l and "$" in l for l in lines)
    out = []
    if tsv:
        for n, line in enumerate(lines, 1):
            if "$" not in line:
                continue
            cols = line.split("\t")
            k = next(i for i, c in enumerate(cols) if "$" in c)
            payload = _clean(cols[k][cols[k].index("$"):]).strip()
            meta = {key: (cols[idx].strip() if idx < k else "") for key, idx in tsv_columns.items()}
            out.append(RawRecord(name, n, payload, meta, len(out)))
        return out
    text, starts = "", []
    for l in lines:
        starts.append(len(text))
        text += _clean(l)
    pos = [m.start() for m in re.finditer(r"\$", text)]
    for i, p in enumerate(pos):
        end = pos[i + 1] if i + 1 < len(pos) else len(text)
        line_no = bisect.bisect_right(starts, p)
        out.append(RawRecord(name, line_no, text[p:end].strip(), {}, len(out)))
    return out
