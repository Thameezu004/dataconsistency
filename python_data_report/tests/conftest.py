import json
import os
import sys
from datetime import datetime, timedelta

import pytest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from src.analysis import analyze_period  # noqa: E402
from src.interval_analyzer import resolve_expected  # noqa: E402
from src.models import RawRecord  # noqa: E402
from src.packet_classifier import classify, mark_duplicates  # noqa: E402
from src.packet_parser import FrameParser  # noqa: E402

CFG = json.load(open(os.path.join(BASE, "config.json"), encoding="utf-8"))
PCFG = json.load(open(os.path.join(BASE, "parser_config.json"), encoding="utf-8"))
ALERTS = {int(k): v for k, v in json.load(open(os.path.join(BASE, "alert_map.json"), encoding="utf-8"))["alerts"].items()}
T0 = datetime(2026, 11, 3, 10, 0, 0)          # device time (UTC)


def frame(ts, typ="NR", alert=1, lh="L", ign="1", fno=1, imei="861329085729854"):
    """Build a 49-field $PVT frame (device time = UTC, layout from parser_config.json)."""
    f = ["$PVT", "APM", "2201FE", typ, f"{alert:02d}", lh, imei, "REG", "1", ts.strftime("%d%m%Y"), ts.strftime("%H%M%S")]
    f += ["0"] * 11                                  # fields 11..21
    f += [ign]                                       # 22 mode / ignition
    f += ["0"] * 24                                  # 23..46
    f += [f"{fno:06d}", "ab*"]                       # 47 frame no, 48 checksum
    assert len(f) == 49
    return ",".join(f)


def hel(on=20, off=60):
    return f"$HEL,APM,2201FE,861329085729854,100,20,0,{on},{off},0000,01*"


def parse(frames):
    parser = FrameParser(PCFG, CFG["display_timezones"])
    pk = [parser.parse(RawRecord("t.txt", i + 1, t, {}, i)) for i, t in enumerate(frames)]
    classify(pk, PCFG["classification"], ALERTS)
    mark_duplicates(pk)
    return pk


def analyze(frames, override=None):
    pk = parse(frames)
    from src.time_sanity import find_clock_resets
    find_clock_resets(pk)
    usable = [p for p in pk if p.usable]
    live_p = [p for p in usable if not p.duplicate and p.category == "live" and p.kind == "periodic"]
    exp, _ = resolve_expected(pk, live_p, PCFG, override)
    return analyze_period(usable, exp, CFG), pk


def at(sec):
    return T0 + timedelta(seconds=sec)


@pytest.fixture
def cfg():
    return CFG
