# python_data_report

Standalone tool: drop raw device data files in `input/raw_data/`, run one command, get a professional Excel
**Data Consistency Report**. Independent of the `pytest_vscode` / AIS140 framework (nothing there is imported or modified).

## PacketScope dashboard

On Windows, double-click **Start PacketScope.cmd** in the parent folder. From this folder, you can also run `python web.py --open` after installing the requirements. Open [PacketScope](http://127.0.0.1:8765/) on this computer. Leave the server running while reports are processing. Press Ctrl+C in its terminal to stop it.

Open **Reports** to browse saved workbooks. Use **New report** to select files, upload logs and choose a period. Uploads are saved to `input/raw_data` and the generated workbooks go to `output`. Existing filenames are protected against replacement. The dashboard uses the same Python analyzer and interval settings as the command line.

Select **2G** or **4G** in **New report**. The app uses that network and the IMEI in the selected files. A device can have reports for either network. Choose files from one device per network report. **All** supports multi-device analysis. On Overview the network buttons change the PDF format for the open workbook. The Excel button downloads the original workbook.

Select an IP to inspect the recorded checks. The live, history and alert cards count each packet in one category. The workbook's L/H rows include the flags carried by alerts. Summary-only workbooks retain timing results. Select **Include detailed Excel sheets** to keep the frame counter and recovery breakdown when reopening the workbook.

## Use

```
pip install -r requirements.txt          # openpyxl (+ pytest for the tests)
python main.py run                       # all dates, every file in input/raw_data
python main.py start                     # identical to run
python main.py run --date 2026-11-03     # one date
python main.py run --from 2026-11-01 --to 2026-11-03
python main.py run --tz UTC              # assign packets to dates in UTC instead of IST
python main.py run --merge               # treat all files as ONE dataset (default: one dataset per file)
python main.py run --input D:\other\folder --output D:\reports
```

The report is written to `output/Data_Consistency_Report_<period>_<timestamp>.xlsx` and its path is printed.
No script editing is needed when files are added. Supported inputs: `.txt .log .csv .tsv .xlsx .xlsm`.

## Input formats found (and handled automatically)
1. **Plain text** – `$PVT,...*` frames, one per line or wrapped over lines (re-joined and cut at `$`); a leading word such as `rawdata` is ignored.
2. **Platform export (TSV)** – `IMEI <tab> time <tab> time <tab> $PVT...*`; newest-first order is detected automatically.
3. **Excel** – frames in a column, or the TSV layout in columns.

Device timestamps inside `$PVT` are **UTC**. The two platform columns match device time + 05:30 (IST), shown in *Raw Data Details* as "Platform time 1/2".

## Configuration (no Python edits)
| File | Purpose |
|---|---|
| `config.json` | folders, `date_timezone` (IST/UTC), `dataset_mode` (`per_file`/`merged`), tolerances, `expected_interval_override`, `frame_step_override`, `alert_packets_cover_live_slots` |
| `parser_config.json` | packet layouts: header, field count, 0-based field indexes (negative = from the end), timestamp format/timezone, live/history values, periodic and health packet types, which frames carry interval settings. **Add a new entry to `formats` for a new protocol or firmware.** |
| `alert_map.json` | alert id → name. Names are *not* in the packets, so they come from here (seeded from the AIS140 firmware alert table). Unmapped ids are shown as "Unmapped", never guessed. |

## How the numbers are defined
* **Categories (exclusive):** *Alert* = packet type is neither periodic nor health; *Live* = flag `L`; *History* = flag `H` (health packets count as live/history). Anything unidentifiable is *Unclassified* and reported.
* **Duplicate** = same IMEI + frame no. + timestamp + type + alert id + L/H. First is kept; later ones are counted as duplicates and never add to "received".
* **Expected interval** per operating mode (here: ignition ON/OFF, field 22): config override → `$HEL` settings frames → inferred from data (flagged "inferred") → otherwise `N/A`.
* **Live stream loss:** periodic live packets sorted by their own timestamp. A gap larger than 1.5 × interval loses `round(gap/interval) − 1` packets. `Expected = unique received + missing`; cross-checked against `floor(span/interval)+1`. `Loss % = Missing / Expected`.
* **History** keeps its original timestamp, so it is analysed separately (sequence, arrival order, frame progression) and is **never** counted as missing live. A history packet whose timestamp lies in a live gap is shown as *recovered*. Expected history count is `N/A` (depends on what the device stored).
* **Alert/health packets inside a gap** are not live packets, but the device sends them *instead of* the periodic packet (e.g. continuous overspeed alerts). They are shown as a separate tier, *Covered by alert/health*; set `alert_packets_cover_live_slots` to `false` for the strict view.
* **Frame-number check** (independent of timing): unique frame numbers of all packets; step = most common delta; missing = `delta/step − 1` per forward jump. `N/A` if no dominant step.
* **Time jumps** (> 24 h between consecutive packets, e.g. RTC default date `01-01-2026`) are not intervals: not judged, excluded from averages, and noted in the report.
* **Status:** `CONSISTENT` (no unrecovered loss, no missing frames), `CONSISTENT (with warnings)` (duplicates / invalid records), `LOSS DETECTED`, `UNDETERMINED` (expected count not reliably determinable – no percentage is invented).

## Known limits (stated, not hidden)
* Slots before the first / after the last packet of the selected period cannot be known (the device may have been off) and are not counted.
* If the `$HEL` interval changes during a capture the most common value is used and a note is added (HEL frames carry no device time).
* Frame counter resets/restarts show up as "out-of-step jumps".
* A gap can be a real loss, a packet missing from the capture, or a device that was off – the report does not decide which.

## Operating-interval analysis (sections 3-9 of the Overall Summary sheet)
The whole file is analysed from its first to its last packet. Every readable packet (any type) is placed in device-time order and its operating state is taken from its OWN fields -
ignition (field 22), main power (23), external battery V (24) - the same positions in the AIS140, NIC, VAHAN and NSOP firmware builders (heading = field 16):
**Active** = 1/1/>1.0 V, **Normal** = 0/1/>1.0 V, **Standby** = 0/0/0.0 V; anything else is *Unclassified* / *Invalid state* (listed, never used). An interval is a run of packets with
the same state, first packet to last packet; only the time between two intervals is outside an interval (section 5 shows inside / between).
Normal (NR) packets in an interval are sorted into **regular** (fill an expected slot), **angle-based** (Active interval only: <= 2 s after the previous normal packet AND heading change
>= 30 degrees, circular - both together; the firmware sends an extra packet and restarts its send timer when the heading changes by >= the angle threshold between two seconds) and
**extra** (too close to the previous packet but no confirmed turn - a 1 s gap alone is never enough). Alert and health packets are counted but are never slots.
Expected = 1 + slots between the first and last regular packet, +-2 s per slot is on time, a late/early packet is still received, Missing = Expected - Received.
Settings in `config.json -> operating_intervals`: `expected_seconds` (Active 10, Normal 120, Standby per IP), `tolerance_seconds`, `angle_based` (threshold, max seconds, states),
`count_history_packets`, voltage limits, `protocol_by_file` / `default_protocol` (AIS140, NIC and VAHAN share `$PVT`; `$NMP` = NSOP is detected), `ip_by_file`.
Sections: 3 every interval (+ a RESULT row and a blank row per file), 4 packets received vs read per category (every packet counted once), 5 time covered,
6 records in the file vs packets received (login / settings frames, damaged records, duplicates, date filter), 7 packets that could not be placed.

### How the three numbers of the detailed interval records are calculated
* **Total Packets in Interval (all types)** = every unique packet whose own timestamp lies between the first and last packet of the interval and whose own state (ignition / main power / external battery) is the interval's state: regular + angle-based + extra + alert + health + other. History packets count with their original device time. Columns Received + Angle + Extra + Alert + Health + Other always add up to this total.
* **Expected Packets** = 1 + the number of slots between the first and last regular packet, using the expected interval of the interval's own state (Active / Normal / Standby per IP), never one fixed value. An angle-based packet restarts the slot counting (as the firmware restarts its timer), alert / health / extra packets do not move it. No configured interval -> N/A.
* **Received Packets** = regular normal packets that filled a slot. Angle-based, extra, alert and health packets are shown in their own columns and are not received slots, so nothing is counted twice. Missing = Expected - Received.

## Report name and IMEI
The IMEI is read from the raw packets (not from the file name) and shown as `Device IMEI` in the header and as an `IMEI` row per input file.
File name = `<prefix><report_title>_<period>_<timestamp>.xlsx`, with `report_name_prefix: "auto"` in `config.json`:
| Input | Prefix |
|---|---|
| one file | `<IMEI>-` |
| many files, all the same IMEI | `<IMEI>-` |
| many files, different IMEIs | `multiple_device_prefix` (default `Multiple-device-`); each file's IMEI is listed in the `IMEI` row |
| no IMEI found | `unknown_imei_prefix` |
Set `report_name_prefix` to any text (or `""`) to override. `report_title` is the file-name text, `report_heading` the heading inside the sheet.

## Workbook
Default output = ONE sheet, **Overall Summary**: header block, *1. PER IP SUMMARY*, *2. LIVE, HISTORY AND ALERT PACKETS BY TYPE AND ALERT ID*, then the operating-interval sections 3-5. No notes block; the notes (loss split, clock resets, record counts) go to a `Notes` sheet only with `--details`.
No charts or images anywhere. `Missing packets` = expected live slots not covered by a live, history, alert or health packet; `Packet loss %` = Missing / Expected.

Add the optional detail sheets (Daily Summary, Live / History / Alert / Interval / Loss analysis, Raw Data Details with every record) with
`python main.py run --details` or `"detail_sheets": true` in `config.json`. The title comes from `report_title` in `config.json`.

## Tests
```
python -m pytest -q
```
