"""Resilient Excel ingestion (with WPS/Feishu workarounds) and styled FCL + D7/D9 exporters."""

from __future__ import annotations

import io
import re
from datetime import date, datetime, timedelta
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from app.constants import (
    REVISED_FIELDS,
    REVISION_REASONS,
    RVSN_COMMENT_TEXTS,
    SUPPLIER_NAME_DEFAULT,
)
from app.models.container import ContainerPlan
from app.models.revision import RevisionBatch

EXCEL_EPOCH = date(1899, 12, 30)
MAX_SCAN_COLS = 120
MAX_HEADER_SCAN_ROWS = 12

LINE_LEVEL_ALIASES: dict[str, list[str]] = {
    "dept_nbr": ["department number", "dept nbr", "dept #", "dept", "department"],
    "po_nbr": ["po nbr", "po #", "po#", "po number", "purchase order"],
    "po_line_nbr": ["po line number", "po line nbr", "line number", "line nbr", "line #", "po item sl.no.", "seq."],
    "po_create_date": ["po create date", "order create date", "create date"],
    "po_type": ["po type", "order type"],
    "item_number": ["item number", "item nbr", "prime item number", "item #", "item"],
    "upc": ["upc", "gtin", "case upc"],
    "vendor_stock_nbr": ["vendor stock #", "vendor stock nbr", "vendor stk nbr", "vendor number", "model"],
    "product_desc": ["product description", "item desc 1", "item description", "item desc", "description"],
    "buyer_name": ["buyer name", "buyer"],
    "qty": [
        "po item quantity",
        "po item qty",
        "po qty (pieces)",
        "po qty (carton)",
        "order quantity",
        "ordered quantity",
        "item quantity",
        "order unit",
        "order qty",
        "vnpk order qty",
        "ordered qty",
        "quantity",
        "qty",
    ],
    "vnpk_qty": ["vnpk qty", "vnpk"],
    "season": ["season"],
    "event_code": ["event code", "event"],
    "factory": ["factory", "factory name"],
    "loading_port": ["loading port", "ports", "port of loading", "pol", "origin port"],
    "destination": ["destination port", "destination", "whse", "warehouse", "idc destination", "dc name"],
    "whse_nbr": ["whse nbr", "warehouse nbr", "whse #", "dc nbr", "idc#", "vdc#"],
    "ship_date_orig": [
        "original vendor ship date",
        "po ship date (original)",
        "original ship date",
        "po ship date",
        "ship date",
        "shipdate",
    ],
    "ship_date_rev": ["vendor ship date", "po ship date (revised)", "revised ship date", "latest ship date"],
    "instore_date": ["in store date", "in-store/ in-storage date", "instore date", "in-store date", "in store date (original)", "mabd"],
    "cargo_ready_date": ["cargo ready date", "crd"],
    "suggested_qty": ["yc 建议", "df 建议", "factory suggested qty", "factory qty", "suggested qty"],
}


def clean_str(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if s.startswith("=_xlfn.DISPIMG") or s.startswith("=DISPIMG"):
        return ""
    return s


def clean_id(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def parse_int(val: Any, default: int | None = None) -> int | None:
    if val is None or str(val).strip() == "":
        return default
    if isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        return int(round(val))
    m = re.search(r"-?\d+(?:\.\d+)?", str(val).replace(",", ""))
    return int(round(float(m.group(0)))) if m else default


def parse_float(val: Any, default: float | None = None) -> float | None:
    if val is None or str(val).strip() == "":
        return default
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"-?\d+(?:\.\d+)?", str(val).replace(",", ""))
    return float(m.group(0)) if m else default


def parse_excel_date(val: Any) -> date | None:
    """Handle Python date/datetime, Excel epoch serial integers (e.g. 46461), MM/DD/YYYY, and ISO strings."""
    if val is None or str(val).strip() == "":
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, (int, float)) and 20000 <= val <= 80000:
        return EXCEL_EPOCH + timedelta(days=int(val))
    s = str(val).strip()
    if re.fullmatch(r"\d{5}(?:\.0+)?", s):
        serial = int(float(s))
        if 20000 <= serial <= 80000:
            return EXCEL_EPOCH + timedelta(days=serial)
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y", "%Y-%m-%d %H:%M:%S", "%m/%d/%y", "%Y.%m.%d"):
        try:
            return datetime.strptime(s[:19], fmt).date()
        except ValueError:
            continue
    return None


def _norm_header(raw: Any) -> str:
    s = clean_str(raw).lower()
    s = re.sub(r"\(mm/dd/yyyy\)", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _trim_row(row: tuple[Any, ...]) -> list[Any]:
    sliced = list(row[:MAX_SCAN_COLS])
    while sliced and (sliced[-1] is None or str(sliced[-1]).strip() == ""):
        sliced.pop()
    return sliced


def iter_clean_rows(ws) -> list[list[Any]]:
    """Reset stale WPS/Feishu dimension tags and drop unbounded trailing blank columns."""
    ws.reset_dimensions()
    rows: list[list[Any]] = []
    empty_streak = 0
    for raw in ws.iter_rows(max_col=MAX_SCAN_COLS, values_only=True):
        trimmed = _trim_row(raw)
        if not trimmed:
            empty_streak += 1
            if empty_streak >= 30 and rows:
                break
            rows.append([])
            continue
        empty_streak = 0
        rows.append(trimmed)
    return rows


def match_columns(rows: list[list[Any]], alias_map: dict[str, list[str]]) -> tuple[int, dict[str, int], int]:
    """Scan initial rows to locate real header row below banner lines (e.g. 'Do not make any changes')."""
    best_row_idx = 0
    best_mapping: dict[str, int] = {}
    best_width = 0
    for r_idx, row in enumerate(rows[:MAX_HEADER_SCAN_ROWS]):
        if not row:
            continue
        normed = [_norm_header(c) for c in row]
        # Skip single-cell instruction banner rows found in 69-col Supplier Input sheets
        non_empty = [c for c in normed if c]
        if len(non_empty) <= 2 and any("do not make any changes" in c for c in non_empty):
            continue
        mapping: dict[str, int] = {}
        # Pass 1: exact match respecting alias priority order (e.g. 'po line number' beats 'po item sl.no.')
        for field, aliases in alias_map.items():
            for alias in aliases:
                hit = next((c_idx for c_idx, cell in enumerate(normed) if cell == alias and c_idx not in mapping.values()), None)
                if hit is not None:
                    mapping[field] = hit
                    break
        # Pass 2: substring fallback for annotated headers
        for field, aliases in alias_map.items():
            if field in mapping:
                continue
            for alias in aliases:
                if len(alias) < 4:
                    continue
                hit = next((c_idx for c_idx, cell in enumerate(normed) if cell and alias in cell and c_idx not in mapping.values()), None)
                if hit is not None:
                    mapping[field] = hit
                    break
        if len(mapping) > len(best_mapping):
            best_row_idx = r_idx
            best_mapping = mapping
            best_width = len(row)
    return best_row_idx, best_mapping, best_width


def parse_order_workbook(content: bytes, source_type: str = "LINE_LEVEL") -> tuple[str, list[dict[str, Any]]]:
    """Parse Walmart Line_Level_GM (69-col or 38-col) or Mini New Order intention workbooks."""
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        target_sheet = wb.sheetnames[0]
        for sname in wb.sheetnames:
            low = sname.strip().lower()
            if "supplier input" in low or "new order" in low or "flow plan" in low or "sheet1" == low:
                target_sheet = sname
                if "supplier input" in low:
                    break
        ws = wb[target_sheet]
        rows = iter_clean_rows(ws)
    finally:
        wb.close()

    hdr_idx, col_map, width = match_columns(rows, LINE_LEVEL_ALIASES)
    if "item_number" not in col_map and "product_desc" not in col_map and "po_nbr" not in col_map:
        raise ValueError(f"未在工作表「{target_sheet}」前 {MAX_HEADER_SCAN_ROWS} 行识别到订单表头（Item Number / PO Nbr / Qty）。")

    if source_type == "NEW_ORDER":
        schema_variant = f"NewOrder ({width} cols, hdr row {hdr_idx + 1})"
    elif width >= 55:
        schema_variant = f"LineLevel-New ({width} cols, hdr row {hdr_idx + 1})"
    else:
        schema_variant = f"LineLevel-Legacy ({width} cols, hdr row {hdr_idx + 1})"

    def get_val(row: list[Any], key: str) -> Any:
        idx = col_map.get(key)
        return row[idx] if idx is not None and idx < len(row) else None

    records: list[dict[str, Any]] = []
    for offset, row in enumerate(rows[hdr_idx + 1 :], start=hdr_idx + 2):
        if not row or all(clean_str(c) == "" for c in row):
            continue
        po_nbr = clean_id(get_val(row, "po_nbr"))
        item_nbr = clean_id(get_val(row, "item_number"))
        desc = clean_str(get_val(row, "product_desc"))
        qty = parse_int(get_val(row, "qty"))
        dest = clean_str(get_val(row, "destination"))
        whse = clean_id(get_val(row, "whse_nbr"))
        # Skip subtotal footer rows (no item, no PO, no description)
        if not po_nbr and not item_nbr and not desc:
            continue
        if source_type == "NEW_ORDER" and (qty is None or qty <= 0):
            continue
        ship_orig = parse_excel_date(get_val(row, "ship_date_orig"))
        ship_rev = parse_excel_date(get_val(row, "ship_date_rev"))
        records.append({
            "row_num": offset,
            "dept_nbr": clean_id(get_val(row, "dept_nbr")) or None,
            "po_nbr": po_nbr,
            "po_line_nbr": clean_id(get_val(row, "po_line_nbr")) or str(offset),
            "po_create_date": parse_excel_date(get_val(row, "po_create_date")),
            "po_type": parse_int(get_val(row, "po_type")),
            "item_number": item_nbr,
            "upc": clean_id(get_val(row, "upc")) or None,
            "vendor_stock_nbr": clean_str(get_val(row, "vendor_stock_nbr")) or None,
            "product_desc": desc,
            "buyer_name": clean_str(get_val(row, "buyer_name")) or None,
            "qty": qty,
            "vnpk_qty": parse_int(get_val(row, "vnpk_qty"), 1) or 1,
            "season": clean_str(get_val(row, "season")) or None,
            "event_code": clean_str(get_val(row, "event_code")) or None,
            "factory_raw": clean_str(get_val(row, "factory")) or None,
            "loading_port_raw": clean_str(get_val(row, "loading_port")) or None,
            "destination_raw": dest,
            "whse_nbr": whse or None,
            "ship_date_orig": ship_orig,
            "ship_date_latest": ship_rev or ship_orig,
            "instore_date": parse_excel_date(get_val(row, "instore_date")),
            "cargo_ready_date": parse_excel_date(get_val(row, "cargo_ready_date")),
        })
    return schema_variant, records


def parse_wm_quote_workbook(content: bytes) -> dict[str, Any]:
    """Parse non-price catalog, CN/ID/KH Item mappings, and loading specs from WM quote basic information.xlsx.

    Intentionally excludes FOB / Net FOB / Store cost / invoice price fields to avoid persisting sensitive pricing.
    """
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    skus: dict[str, dict[str, Any]] = {}
    mappings: list[dict[str, Any]] = []
    sheets_read: list[str] = []
    try:
        for sname in wb.sheetnames:
            low = sname.strip().lower()
            ws = wb[sname]
            if low == "quote":
                sheets_read.append(sname)
                rows = iter_clean_rows(ws)
                if not rows:
                    continue
                hdr_idx = 0
                hdrs = [_norm_header(c) for c in rows[0]]
                for i, r in enumerate(rows[:5]):
                    if any("vendor" in _norm_header(c) for c in r):
                        hdr_idx = i
                        hdrs = [_norm_header(c) for c in r]
                        break

                def _col(patterns: list[str], headers: list[str] = hdrs) -> int | None:
                    for p in patterns:
                        for idx, h in enumerate(headers):
                            if p in h:
                                return idx
                    return None

                c_vendor = _col(["vendor number", "vendor stock", "vendor stk"])
                c_desc = _col(["product desc", "updated product desc", "item desc"])
                c_sub = _col(["sub-category", "sub category"])
                c_season = _col(["品类开始时间", "season"])
                c_channel = _col(["channel"])
                c_brand = _col(["brand"])
                c_cn = _col(["coo cn", "cn before"])
                c_id = _col(["新 item", "coo id"])
                c_upc_cn = _col(["upc (coo cn", "upc(coo cn"])
                c_upc_id = _col(["upc (coo id", "upc(coo id"])
                c_upc_kh = _col(["coo kh"])
                c_gw = _col(["gw"])
                c_nw = _col(["n.w", "nw"])
                c_l = _col(["^l$"])
                c_w = _col(["^w$"])
                c_h = _col(["^h$"])
                for idx, h in enumerate(hdrs):
                    if h == "l":
                        c_l = idx
                    elif h == "w":
                        c_w = idx
                    elif h == "h":
                        c_h = idx

                for row in rows[hdr_idx + 1 :]:
                    vendor = clean_str(row[c_vendor]) if c_vendor is not None and c_vendor < len(row) else ""
                    if not vendor:
                        continue
                    sub_raw = clean_str(row[c_sub]).upper() if c_sub is not None and c_sub < len(row) else ""
                    if "E-BIKE" in sub_raw or "EBIKE" in sub_raw:
                        cat, fac, pol = "EBIKE", "YC", "NINGBO"
                    elif "ACCESSOR" in sub_raw:
                        cat, fac, pol = "ACCESSORY", "DF", "SHANGHAI"
                    elif "TRAILER" in sub_raw:
                        cat, fac, pol = "TRAILER", "DF", "SHANGHAI"
                    else:
                        cat, fac, pol = "PEDAL", "DF", "SHANGHAI"

                    ch_raw = clean_str(row[c_channel]).upper() if c_channel is not None and c_channel < len(row) else ""
                    channel = "DOTCOM" if "DOTCOM" in ch_raw or "转线上" in ch_raw else "OMNI"
                    season = clean_str(row[c_season]) if c_season is not None and c_season < len(row) else "SS26"
                    l_cm = parse_float(row[c_l]) if c_l is not None and c_l < len(row) else None
                    w_cm = parse_float(row[c_w]) if c_w is not None and c_w < len(row) else None
                    h_cm = parse_float(row[c_h]) if c_h is not None and c_h < len(row) else None
                    cbm = round((l_cm * w_cm * h_cm) / 1_000_000, 6) if (l_cm and w_cm and h_cm) else 0.28

                    skus[vendor] = {
                        "vendor_stock_nbr": vendor,
                        "product_desc": clean_str(row[c_desc]) if c_desc is not None and c_desc < len(row) else vendor,
                        "brand": clean_str(row[c_brand]) or None if c_brand is not None and c_brand < len(row) else None,
                        "category": cat,
                        "factory_code": fac,
                        "default_loading_port": pol,
                        "channel_attr": channel,
                        "season": season[:32] or "SS26",
                        "is_new_item": "SS27" in season.upper(),
                        "lead_time_days": 90 if ("SS26" in season.upper() or "SS27" in season.upper()) else 60,
                        "box_l_cm": l_cm,
                        "box_w_cm": w_cm,
                        "box_h_cm": h_cm,
                        "gross_weight_kg": parse_float(row[c_gw]) if c_gw is not None and c_gw < len(row) else None,
                        "net_weight_kg": parse_float(row[c_nw]) if c_nw is not None and c_nw < len(row) else None,
                        "cbm_booking": cbm,
                        "is_accessory_filler": cat == "ACCESSORY",
                    }
                    cn_item = clean_id(row[c_cn]) if c_cn is not None and c_cn < len(row) else ""
                    id_item = clean_id(row[c_id]) if c_id is not None and c_id < len(row) else ""
                    upc_cn = clean_id(row[c_upc_cn]) if c_upc_cn is not None and c_upc_cn < len(row) else None
                    upc_id = clean_id(row[c_upc_id]) if c_upc_id is not None and c_upc_id < len(row) else None
                    upc_kh = clean_id(row[c_upc_kh]) if c_upc_kh is not None and c_upc_kh < len(row) else None
                    if id_item:
                        mappings.append({
                            "vendor_stock_nbr": vendor,
                            "market": "CA" if "(CA)" in ch_raw else "US",
                            "item_number": id_item,
                            "upc": upc_id,
                            "origin_country": "ID",
                            "is_active_valid": True,
                            "replaced_by_item_number": None,
                        })
                    if cn_item and cn_item != id_item:
                        mappings.append({
                            "vendor_stock_nbr": vendor,
                            "market": "CA" if "(CA)" in ch_raw else "US",
                            "item_number": cn_item,
                            "upc": upc_cn,
                            "origin_country": "CN",
                            "is_active_valid": not bool(id_item),
                            "replaced_by_item_number": id_item or None,
                        })
                    if upc_kh and id_item:
                        skus[vendor]["notes"] = f"已备案柬埔寨 UPC(CoO KH): {upc_kh}"

            # Fuzzy match handles real workbook typo `自行车loding information`
            elif ("loding" in low or "loading" in low) and ("自行车" in sname or "锂电" in sname):
                sheets_read.append(sname)
                is_ebike = "锂电" in sname
                rows = iter_clean_rows(ws)
                if len(rows) < 3:
                    continue
                h1 = [_norm_header(c) for c in rows[0]]
                h2 = [_norm_header(c) for c in rows[1]]
                c_vendor = next((i for i, h in enumerate(h1) if "vendor" in h), 1)
                c_desc = next((i for i, h in enumerate(h1) if "desc" in h), 2)
                c_gw = next((i for i, h in enumerate(h1) if "毛重" in h), 4)
                c_nw = next((i for i, h in enumerate(h1) if "净重" in h), 5)
                # Prefer booking CBM column (rightmost `cbm/item` under 订舱系统 SIZE)
                cbm_cols = [i for i, h in enumerate(h1) if "cbm/item" in h or h == "vol."]
                c_cbm_actual = cbm_cols[0] if len(cbm_cols) >= 2 else None
                c_cbm_booking = cbm_cols[-1] if cbm_cols else None
                c_40hq = next((i for i, h in enumerate(h2) if "40hq" in h or "40hc" in h), None)
                c_40gp = next((i for i, h in enumerate(h2) if "40gp" in h), None)

                for row in rows[2:]:
                    vendor = clean_str(row[c_vendor]) if c_vendor < len(row) else ""
                    if not vendor:
                        continue
                    cbm_b = parse_float(row[c_cbm_booking]) if c_cbm_booking is not None and c_cbm_booking < len(row) else None
                    cbm_a = parse_float(row[c_cbm_actual]) if c_cbm_actual is not None and c_cbm_actual < len(row) else None
                    cap_hq = parse_int(row[c_40hq]) if c_40hq is not None and c_40hq < len(row) else None
                    cap_gp = parse_int(row[c_40gp]) if c_40gp is not None and c_40gp < len(row) else None
                    entry = skus.setdefault(vendor, {
                        "vendor_stock_nbr": vendor,
                        "product_desc": clean_str(row[c_desc]) if c_desc < len(row) else vendor,
                        "category": "EBIKE" if is_ebike else "PEDAL",
                        "factory_code": "YC" if is_ebike else "DF",
                        "default_loading_port": "NINGBO" if is_ebike else "SHANGHAI",
                        "channel_attr": "OMNI",
                        "season": "SS26",
                        "is_new_item": False,
                        "lead_time_days": 60,
                        "cbm_booking": cbm_b or cbm_a or 0.28,
                        "is_accessory_filler": False,
                    })
                    if cbm_b and cbm_b > 0:
                        entry["cbm_booking"] = round(cbm_b, 6)
                    if cbm_a and cbm_a > 0:
                        entry["cbm_actual"] = round(cbm_a, 6)
                    if cap_hq and cap_hq > 0:
                        entry["std_load_40hq"] = cap_hq
                    if cap_gp and cap_gp > 0:
                        entry["std_load_40gp"] = cap_gp
                    gw = parse_float(row[c_gw]) if c_gw < len(row) else None
                    nw = parse_float(row[c_nw]) if c_nw < len(row) else None
                    if gw:
                        entry["gross_weight_kg"] = gw
                    if nw:
                        entry["net_weight_kg"] = nw
    finally:
        wb.close()
    return {"sheets_read": sheets_read, "skus": list(skus.values()), "mappings": mappings}


def parse_factory_return_workbook(content: bytes) -> list[dict[str, Any]]:
    """Parse YC/DF factory confirmation return Excel for confirmed quantities and packing notes."""
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        ws = wb[wb.sheetnames[0]]
        rows = iter_clean_rows(ws)
    finally:
        wb.close()

    return_aliases = {
        "alloc_id": ["alloc_id", "alloc id"],
        "po_nbr": ["po nbr", "po#", "po #", "po number"],
        "item_number": ["item number", "item nbr", "item"],
        "factory_qty": ["yc 建议", "yc建议", "df 建议", "df建议", "工厂确认数", "factory confirmed", "suggested qty"],
        "packing_note": ["排装备注", "装柜说明", "packing note", "remark", "备注"],
    }
    hdr_idx, col_map, _ = match_columns(rows, return_aliases)
    if "item_number" not in col_map and "alloc_id" not in col_map:
        raise ValueError("未在工厂返表中识别到 Item Number 或 alloc_id 列。")

    out: list[dict[str, Any]] = []
    for row in rows[hdr_idx + 1 :]:
        if not row:
            continue
        alloc_id = parse_int(row[col_map["alloc_id"]]) if "alloc_id" in col_map and col_map["alloc_id"] < len(row) else None
        po_nbr = clean_id(row[col_map["po_nbr"]]) if "po_nbr" in col_map and col_map["po_nbr"] < len(row) else ""
        item_nbr = clean_id(row[col_map["item_number"]]) if "item_number" in col_map and col_map["item_number"] < len(row) else ""
        f_qty = parse_int(row[col_map["factory_qty"]]) if "factory_qty" in col_map and col_map["factory_qty"] < len(row) else None
        note = ""
        if "packing_note" in col_map and col_map["packing_note"] < len(row):
            note = clean_str(row[col_map["packing_note"]])
        elif len(row) > max(col_map.values(), default=0) + 1:
            note = clean_str(row[-1])
        if (alloc_id or item_nbr) and f_qty is not None:
            out.append({
                "alloc_id": alloc_id,
                "po_nbr": po_nbr,
                "item_number": item_nbr,
                "factory_confirmed_qty": max(0, f_qty),
                "packing_note": note,
            })
    return out


def export_fcl_plan_workbook(plan: ContainerPlan, factory_code: str) -> bytes:
    """Export color-coded YC/DF container calculation workbook with live Excel formulas."""
    wb = openpyxl.Workbook()
    ws = wb.active
    fac_label = "YC建议" if factory_code == "YC" else "DF建议"
    ws.title = f"{factory_code}_FCL_{plan.strategy_code}"[:31]

    headers = [
        "alloc_id",
        "柜号/分组",
        "柜型",
        "起运港(POL)",
        "目的港/仓",
        "PO Nbr",
        "PO Type",
        "Event Code",
        "Item Number",
        "Item Description",
        "PO Qty (Pieces)",
        "Suggested Qty",
        fac_label,
        "单体 CBM",
        "SH 体积",
        "工厂体积",
        "40HQ 满柜量",
        "满柜系数",
        "Ship Date",
        "In-Store Date",
        "拆单/公式说明",
        "排装备注",
        "审批/风险标记",
    ]
    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr_fill = PatternFill("solid", fgColor="0D2238")
    hdr_font = Font(bold=True, color="FFFFFF", size=10)

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[1].height = 28

    cur_row = 2
    for unit in plan.units:
        fill = PatternFill("solid", fgColor=(unit.color_hex or "DBEAFE").lstrip("#"))
        start_row = cur_row
        flags = []
        if unit.requires_mini_approval:
            flags.append("需 Mini Approval")
        if unit.touches_settled_po:
            flags.append("触及已Settle-需彩贴联络函")
        if unit.needs_po_split:
            flags.append("需拆PO号")
        if unit.violations_json:
            flags.extend(unit.violations_json)
        flag_text = "；".join(flags)

        for item in unit.items:
            ws.cell(cur_row, 1, item.id)
            ws.cell(cur_row, 2, unit.container_label)
            ws.cell(cur_row, 3, unit.container_type)
            ws.cell(cur_row, 4, unit.loading_port)
            ws.cell(cur_row, 5, item.destination)
            ws.cell(cur_row, 6, item.po_nbr)
            ws.cell(cur_row, 7, item.po_type)
            ws.cell(cur_row, 8, item.event_code or "")
            ws.cell(cur_row, 9, item.item_number)
            ws.cell(cur_row, 10, item.product_desc)
            ws.cell(cur_row, 11, item.orig_qty)
            ws.cell(cur_row, 12, item.sh_suggested_qty)
            ws.cell(cur_row, 13, item.factory_confirmed_qty if item.factory_confirmed_qty is not None else item.sh_suggested_qty)
            ws.cell(cur_row, 14, round(item.cbm_per_unit, 6))
            ws.cell(cur_row, 15, f"=L{cur_row}*N{cur_row}")
            ws.cell(cur_row, 16, f"=M{cur_row}*N{cur_row}")
            ws.cell(cur_row, 17, item.std_load_40hq or "")
            ws.cell(cur_row, 18, f"=IF(Q{cur_row}>0,L{cur_row}/Q{cur_row},0)")
            ws.cell(cur_row, 19, item.planned_ship_date.isoformat() if item.planned_ship_date else "")
            ws.cell(cur_row, 20, item.planned_instore_date.isoformat() if item.planned_instore_date else "")
            ws.cell(cur_row, 21, item.formula_note or "")
            ws.cell(cur_row, 22, item.packing_note or "")
            ws.cell(cur_row, 23, flag_text if cur_row == start_row else "")
            for c_idx in range(1, len(headers) + 1):
                cell = ws.cell(cur_row, c_idx)
                cell.fill = fill
                cell.border = border
                if c_idx in (15, 16):
                    cell.number_format = "0.00"
                elif c_idx == 18:
                    cell.number_format = "0.000"
            cur_row += 1

        # Subtotal row per container unit
        end_row = cur_row - 1
        if end_row >= start_row:
            sub_fill = PatternFill("solid", fgColor="F1F5F9")
            sub_font = Font(bold=True, size=10)
            ws.cell(cur_row, 2, f"{unit.container_label} 小计")
            ws.cell(cur_row, 3, unit.container_type)
            ws.cell(cur_row, 11, f"=SUM(K{start_row}:K{end_row})")
            ws.cell(cur_row, 12, f"=SUM(L{start_row}:L{end_row})")
            ws.cell(cur_row, 13, f"=SUM(M{start_row}:M{end_row})")
            ws.cell(cur_row, 15, f"=SUM(O{start_row}:O{end_row})")
            ws.cell(cur_row, 16, f"=SUM(P{start_row}:P{end_row})")
            ws.cell(cur_row, 18, f"=SUM(R{start_row}:R{end_row})")
            ws.cell(cur_row, 22, unit.packing_summary)
            for c_idx in range(1, len(headers) + 1):
                cell = ws.cell(cur_row, c_idx)
                cell.fill = sub_fill
                cell.font = sub_font
                cell.border = border
                if c_idx in (15, 16):
                    cell.number_format = "0.00"
                elif c_idx == 18:
                    cell.number_format = "0.000"
            cur_row += 1

    # Hide internal alloc_id smoothly via compact column width so factory return maps cleanly 1:1
    widths = [8, 15, 8, 12, 22, 14, 8, 13, 13, 30, 12, 13, 12, 11, 10, 10, 11, 10, 12, 12, 16, 28, 26]
    for idx, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = w
    ws.freeze_panes = "F2"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_revision_workbook(batch: RevisionBatch) -> bytes:
    """Export Walmart D7 (US) / D9 (CA) PO Revisions Request Form with official 3-sheet structure and DataValidation."""
    wb = openpyxl.Workbook()

    # Sheet 1: Scenarios
    ws_sc = wb.active
    ws_sc.title = "Scenarios"
    ws_sc.append(["Scenario Code", "Revised Field Guidance", "Notes"])
    ws_sc.append(["PO Type 40 (US Storage) Date Change", "Supplier Ship Date", "Offline storage orders revise Supplier Ship Date only."])
    ws_sc.append(["PO Type 43 (US Flow) Date Change", "In Store Date", "Online/Flow orders revise In Store Date (verify with Walmart transit calculator)."])
    ws_sc.append(["FCL Rounding Quantity Adjustment", "Total Cartons Per Line", "Use comment #37 (Fulfill FCL) or #34 (Combine POs)."])
    ws_sc.append(["Wrong Origin Item (CN -> ID)", "PO Cancel", "Cancel wrong PO and request identical reissue with active ID Item Number."])
    ws_sc.append(["CA PO Type 23 (D9)", "Total Cartons Per Line / Supplier Ship Date", "Canada D9 format omits trailing RM feedback date if blank."])
    for idx, w in enumerate([36, 38, 66], 1):
        ws_sc.column_dimensions[get_column_letter(idx)].width = w

    # Sheet 2: RequestForm (matches official Row 2 header & Column B..W layout)
    ws = wb.create_sheet("RequestForm")
    ws.cell(1, 2, f"Walmart {batch.market} {batch.form_type} PO Revisions Request Form — {batch.batch_code}").font = Font(bold=True, size=12, color="0D2238")

    headers = [
        "",
        "Supplier Name",
        "Buyer",
        "PO Nbr",
        "PO Type",
        "Event Code",
        "PO Qty (Carton)",
        "PO Ship Date",
        "In-Store/ In-Storage Date",
        "Item Number",
        "Item Description",
        "Loading Port",
        "Destination",
        "Revised Field",
        "New value",
        "Revision Reason",
        "Rvsn Comment Text",
        "Request Submit Date",
        "Supplier Remark",
        "PM Comment",
        "RM comment",
    ]
    if batch.form_type == "D7":
        headers.extend(["RM feedback date", "Qty Delta"])
    else:
        headers.append("Qty Delta")

    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr_fill = PatternFill("solid", fgColor="0D2238")
    hdr_font = Font(bold=True, color="FFFFFF", size=10)
    for col_idx in range(2, len(headers) + 1):
        cell = ws.cell(2, col_idx, headers[col_idx - 1])
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[2].height = 28

    for row_offset, item in enumerate(batch.items, start=3):
        ws.cell(row_offset, 2, item.supplier_name or SUPPLIER_NAME_DEFAULT)
        ws.cell(row_offset, 3, item.buyer_name or "")
        ws.cell(row_offset, 4, item.po_nbr)
        ws.cell(row_offset, 5, item.po_type)
        ws.cell(row_offset, 6, item.event_code or "")
        ws.cell(row_offset, 7, item.po_qty_carton)
        ws.cell(row_offset, 8, item.po_ship_date.isoformat() if item.po_ship_date else "")
        ws.cell(row_offset, 9, item.instore_date.isoformat() if item.instore_date else "")
        ws.cell(row_offset, 10, item.item_number)
        ws.cell(row_offset, 11, item.item_description)
        ws.cell(row_offset, 12, item.loading_port)
        ws.cell(row_offset, 13, item.destination)
        ws.cell(row_offset, 14, item.revised_field)
        new_val: Any = item.new_value
        if item.revised_field == "Total Cartons Per Line":
            parsed = parse_int(item.new_value)
            if parsed is not None:
                new_val = parsed
        ws.cell(row_offset, 15, new_val)
        ws.cell(row_offset, 16, item.revision_reason)
        ws.cell(row_offset, 17, item.rvsn_comment_text)
        ws.cell(row_offset, 18, item.request_submit_date.isoformat() if item.request_submit_date else "")
        ws.cell(row_offset, 19, item.supplier_remark or "")
        ws.cell(row_offset, 20, item.pm_comment or "")
        ws.cell(row_offset, 21, item.rm_comment or "")
        if batch.form_type == "D7":
            ws.cell(row_offset, 22, item.rm_feedback_date.isoformat() if item.rm_feedback_date else "")
            ws.cell(row_offset, 23, f'=IF(ISNUMBER(O{row_offset}),O{row_offset}-G{row_offset},"")')
        else:
            ws.cell(row_offset, 22, f'=IF(ISNUMBER(O{row_offset}),O{row_offset}-G{row_offset},"")')
        for c_idx in range(2, len(headers) + 1):
            ws.cell(row_offset, c_idx).border = border

    # Sheet 3: DropdownList (verbatim official values)
    ws_dd = wb.create_sheet("DropdownList")
    ws_dd.append(["Revised Field", "Revision Reason", "Rvsn Comment Text"])
    max_len = max(len(REVISED_FIELDS), len(REVISION_REASONS), len(RVSN_COMMENT_TEXTS))
    for i in range(max_len):
        ws_dd.append([
            REVISED_FIELDS[i] if i < len(REVISED_FIELDS) else "",
            REVISION_REASONS[i] if i < len(REVISION_REASONS) else "",
            RVSN_COMMENT_TEXTS[i] if i < len(RVSN_COMMENT_TEXTS) else "",
        ])

    last_val_row = max(len(batch.items) + 50, 100)
    dv_field = DataValidation(type="list", formula1=f"=DropdownList!$A$2:$A${len(REVISED_FIELDS) + 1}", allow_blank=True)
    dv_reason = DataValidation(type="list", formula1=f"=DropdownList!$B$2:$B${len(REVISION_REASONS) + 1}", allow_blank=True)
    dv_comment = DataValidation(type="list", formula1=f"=DropdownList!$C$2:$C${len(RVSN_COMMENT_TEXTS) + 1}", allow_blank=True)
    ws.add_data_validation(dv_field)
    ws.add_data_validation(dv_reason)
    ws.add_data_validation(dv_comment)
    dv_field.add(f"N3:N{last_val_row}")
    dv_reason.add(f"P3:P{last_val_row}")
    dv_comment.add(f"Q3:Q{last_val_row}")

    widths = [3, 30, 22, 14, 9, 14, 14, 13, 18, 13, 28, 12, 22, 22, 14, 24, 48, 16, 26, 16, 16, 15, 11]
    for idx, w in enumerate(widths[: len(headers)], 1):
        ws.column_dimensions[get_column_letter(idx)].width = w
    ws.freeze_panes = "E3"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
