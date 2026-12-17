"""Defensive Excel parsing helpers (WPS dimensions, Excel serial dates, merged cells, numeric cleaning)."""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any

_EXCEL_EPOCH = dt.date(1899, 12, 30)


def clean_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and math.isnan(val):
        return ""
    s = str(val).strip()
    if s.lower() in ("none", "nan", "nat"):
        return ""
    return s


def clean_id(val: Any, zfill: int = 0) -> str:
    """Normalize numeric IDs like PO Nbr or Item Number without trailing '.0'."""
    if val is None:
        return ""
    if isinstance(val, bool):
        return ""
    if isinstance(val, int):
        s = str(val)
    elif isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return ""
        s = str(int(round(val))) if abs(val - round(val)) < 1e-6 else str(val)
    else:
        s = str(val).strip()
        s = re.sub(r"\.0+$", "", s)
    if s.lower() in ("none", "nan"):
        return ""
    if zfill and s.isdigit() and len(s) < zfill:
        s = s.zfill(zfill)
    return s


def to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    s = (
        str(val)
        .strip()
        .replace(",", "")
        .replace("$", "")
        .replace("￥", "")
        .replace("¥", "")
    )
    if not s:
        return None
    if s.endswith("%"):
        try:
            return float(s[:-1]) / 100.0
        except ValueError:
            return None
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        f = float(m.group(0))
        return None if (math.isnan(f) or math.isinf(f)) else f
    except ValueError:
        return None


def to_int(val: Any, default: int | None = None) -> int | None:
    f = to_float(val)
    if f is None:
        return default
    return int(round(f))


def to_date(val: Any) -> dt.date | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    if isinstance(val, (int, float)):
        if math.isnan(val) or val < 20000 or val > 80000:
            return None
        return _EXCEL_EPOCH + dt.timedelta(days=int(round(val)))
    s = str(val).strip()
    if not s or s.lower() in ("none", "nan", "tbd", "na", "n/a"):
        return None
    # numeric string Excel serial
    if re.fullmatch(r"\d{5}(?:\.0+)?", s):
        n = int(float(s))
        if 20000 <= n <= 80000:
            return _EXCEL_EPOCH + dt.timedelta(days=n)
    s_norm = s.split(" ")[0].replace(".", "-")
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%d-%b-%Y"):
        try:
            return dt.datetime.strptime(s_norm, fmt).date()
        except ValueError:
            continue
    return None


def fmt_date(d: dt.date | dt.datetime | None) -> str | None:
    if d is None:
        return None
    if isinstance(d, dt.datetime):
        return d.date().isoformat()
    return d.isoformat()


def build_merged_lookup(ws) -> dict[tuple[int, int], tuple[str, Any]]:
    """Map every (row, col) inside a merged range to (range_coord, top_left_value)."""
    lookup: dict[tuple[int, int], tuple[str, Any]] = {}
    for rng in ws.merged_cells.ranges:
        coord = str(rng)
        top_val = ws.cell(rng.min_row, rng.min_col).value
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                lookup[(r, c)] = (coord, top_val)
    return lookup


def extract_item_tokens(val: Any) -> list[str]:
    if val is None:
        return []
    s = clean_id(val) if isinstance(val, (int, float)) else str(val)
    tokens = re.findall(r"\d{6,12}", s)
    seen: list[str] = []
    for t in tokens:
        if t not in seen:
            seen.append(t)
    return seen


def walmart_week_label(d: dt.date | None) -> str:
    if d is None:
        return "UNKNOWN"
    iso = d.isocalendar()
    return f"{iso.year}W{iso.week:02d}"


def normalize_header(raw: Any) -> str:
    s = clean_str(raw).lower()
    s = s.replace("\n", " ").replace("\r", " ").replace("\xa0", " ")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def safe_upload_name(
    raw_name: str, fallback: str = "upload.xlsx", max_len: int = 120
) -> str:
    """Strip path separators and Windows-illegal filename characters while preserving suffix."""
    base = re.split(r"[/\\]", (raw_name or "").strip())[-1]
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base).strip(" .")
    if not cleaned:
        return fallback
    if len(cleaned) > max_len:
        dot = cleaned.rfind(".")
        ext = cleaned[dot:] if 0 < dot and len(cleaned) - dot <= 10 else ""
        cleaned = cleaned[: max_len - len(ext)].rstrip(" .") + ext
    return cleaned or fallback
