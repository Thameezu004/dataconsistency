"""Plain data containers shared by all modules."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass
class RawRecord:
    """One frame as found in a file, before any interpretation."""
    source: str
    line_no: int
    text: str
    meta: dict = field(default_factory=dict)   # platform columns (IMEI, platform times) when the file has them
    order: int = 0                              # position inside the file


@dataclass
class Packet:
    source: str
    line_no: int
    order: int                                  # arrival order inside its file (after file-order correction)
    raw: str
    header: str = ""
    fmt: str = ""
    role: str = ""                              # packet | settings | other | unknown
    status: str = "valid"                       # valid | invalid | skipped
    reason: str = ""                            # why invalid / skipped
    fields: list = field(default_factory=list)
    packet_type: Optional[str] = None
    alert_id: Optional[int] = None
    live_history: Optional[str] = None          # 'L' | 'H' | None
    imei: Optional[str] = None
    ts_utc: Optional[datetime] = None           # generation (device) timestamp, tz-aware UTC
    mode: Optional[str] = None                  # ignition field
    main_power: Optional[str] = None
    ext_battery_v: Optional[str] = None
    heading: Optional[str] = None               # head degree
    protocol: str = ""
    frame_no: Optional[int] = None
    platform_time_1: Optional[datetime] = None  # tz-aware UTC
    platform_time_2: Optional[datetime] = None
    # filled by the classifier
    category: str = ""                          # live | history | alert | unclassified
    kind: str = ""                              # periodic | health | alert | other
    alert_name: str = ""
    duplicate: bool = False
    bad_time: bool = False                      # device clock reset (time not trusted) - see time_sanity.py
    filtered: bool = False                      # removed by the date filter
    notes: list = field(default_factory=list)

    @property
    def usable(self):
        return self.status == "valid" and self.role == "packet" and self.ts_utc is not None and not self.filtered
