"""Report file name: <prefix><report_title>_<period>_<timestamp>.xlsx

Prefix rules (config.json "report_name_prefix"):
  "auto"      1 distinct device IMEI in the raw data (one file, or many files of the same device) -> "<IMEI>-"
              several distinct IMEIs (many files, different devices)                               -> "multiple_device_prefix"
              no IMEI found                                                                         -> "unknown_imei_prefix"
  any other   used exactly as written (e.g. "MyProject-"); "" = no prefix
"""
import re


def distinct_imeis(datasets):
    return sorted({i for d in datasets for i in d["imeis"]})


def scenario(datasets):
    """-> 'single_device' (1 file, or many files with the same IMEI) | 'multiple_devices' | 'no_imei'"""
    n = len(distinct_imeis(datasets))
    return "no_imei" if n == 0 else ("single_device" if n == 1 else "multiple_devices")


def prefix_for(cfg, datasets):
    configured = cfg.get("report_name_prefix", "auto")
    if configured != "auto":
        return configured
    sc = scenario(datasets)
    if sc == "single_device":
        return distinct_imeis(datasets)[0] + "-"
    if sc == "multiple_devices":
        return cfg.get("multiple_device_prefix", "Multiple-device-")
    return cfg.get("unknown_imei_prefix", "Unknown-device-")


def file_name(cfg, datasets, tag, stamp):
    name = f"{prefix_for(cfg, datasets)}{cfg.get('report_title', 'Data-consistency-report')}_{tag}_{stamp}.xlsx"
    return re.sub(r'[<>:"/\|?*\s]+', "-", name)
