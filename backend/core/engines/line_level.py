"""Dual-version Walmart Line Level parser (69-col modern & 38-col legacy, US & CA).

Maps columns strictly by normalized header alias (never by brittle column index),
and returns the exact column-mapping audit table for frontend display.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import openpyxl

from .excel_utils import clean_id, clean_str, normalize_header, to_date, to_int

# canonical_field -> ordered list of normalized header aliases (prefix/contains aware)
CANONICAL_ALIASES: dict[str, tuple[str, ...]] = {
    "dept_nbr": ("department number", "dept nbr", "dept #"),
    "po_nbr": ("po nbr", "po#", "po number"),
    "po_create_date": ("po create date",),
    "po_type": ("po type",),
    "lead_time": ("lead time",),
    "po_line_nbr": ("po line number", "line nbr", "line number"),
    "item_number": ("item number", "item nbr", "walmart item"),
    "vendor_stock_nbr": ("vendor stock #", "vendor stk nbr", "vendor stock"),
    "color": ("color",),
    "description": ("product description", "item description", "item desc"),
    "supplier_name": ("supplier name",),
    "buyer_name": ("buyer name", "buyer"),
    "qty_original": ("po item quantity", "po item qty", "order qty", "po qty"),
    "season": ("season",),
    "event_code": ("event code",),
    "factory_raw": ("factory",),
    "destination_raw": ("destination port", "destination", "whse nbr"),
    "origin_country": ("origin country", "coo"),
    "destination_country": ("destination country",),
    "maap_original": ("original maap",),
    "maap_revised": ("revised maap",),
    "ship_date_original": ("original vendor ship date", "po ship date (original)"),
    "ship_date_latest": ("vendor ship date", "po ship date (revised)", "po ship date"),
    "cargo_ready_date": ("cargo ready date",),
    "instore_date_original": ("in store date (original)",),
    "instore_date_latest": ("in store date (mm/dd", "in store date", "in-store"),
    "atd_date": ("atd (", "actual time of departure"),
    "revision_reason": ("revision reason",),
    "revision_comment": ("revision comment",),
    "milestone_risk": ("milestone risk",),
    "booking_risk": ("booking risk",),
    "final_inspection_result": ("final inspection result",),
    "final_inspection_risk": ("final inspection risk",),
    "shipment_readiness_risk": ("shipment readiness risk",),
    "delay_reason": ("delay reason",),
    "delay_sub_reason": ("delay sub-reason", "sub-reason code"),
}

CANONICAL_LABELS: dict[str, str] = {
    "dept_nbr": "部门号 (D07/D09)",
    "po_nbr": "PO 编号",
    "po_create_date": "下单日期",
    "po_type": "PO 类型 (40/43/23)",
    "lead_time": "交期天数",
    "po_line_nbr": "PO 行号",
    "item_number": "沃尔玛 Item 号",
    "vendor_stock_nbr": "工厂款号 (Vendor Stk)",
    "color": "颜色",
    "description": "商品英文描述",
    "supplier_name": "供应商名称",
    "buyer_name": "买手",
    "qty_original": "订单数量 (pcs/ctn)",
    "season": "季节/季别",
    "event_code": "事件码 (Event Code)",
    "factory_raw": "原始工厂字段",
    "destination_raw": "原始目的港/仓",
    "origin_country": "原产国",
    "destination_country": "目的国",
    "maap_original": "原始 MAAP",
    "maap_revised": "修订 MAAP",
    "ship_date_original": "原始船期",
    "ship_date_latest": "当前船期 (Vendor Ship Date)",
    "cargo_ready_date": "货好日 (Cargo Ready)",
    "instore_date_original": "原始到店日",
    "instore_date_latest": "当前到店日 (In-Store)",
    "atd_date": "实际开船日 (ATD)",
    "revision_reason": "修订原因",
    "revision_comment": "修订备注",
    "milestone_risk": "节点风险",
    "booking_risk": "订舱风险",
    "final_inspection_result": "终验结果",
    "final_inspection_risk": "终验风险",
    "shipment_readiness_risk": "发运就绪风险",
    "delay_reason": "延期主因",
    "delay_sub_reason": "延期子因",
}


def _find_header_row(rows_preview: list[tuple[Any, ...]]) -> int:
    for idx, row in enumerate(rows_preview):
        normed = [normalize_header(c) for c in row]
        hits = sum(
            1
            for h in normed
            if h and ("po nbr" in h or "item number" in h or "po type" in h)
        )
        if hits >= 2:
            return idx + 1  # 1-based Excel row index
    return 2


def _match_headers(
    header_row: tuple[Any, ...],
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    col_map: dict[str, int] = {}
    used_indices: set[int] = set()
    audit: list[dict[str, Any]] = []

    normed = [
        (idx, clean_str(val).replace("\n", " "), normalize_header(val))
        for idx, val in enumerate(header_row)
    ]

    for field, aliases in CANONICAL_ALIASES.items():
        matched_idx = None
        matched_raw = ""
        matched_alias = ""
        # exact first
        for alias in aliases:
            for idx, raw, nh in normed:
                if idx in used_indices or not nh:
                    continue
                if nh == alias:
                    matched_idx, matched_raw, matched_alias = idx, raw, alias
                    break
            if matched_idx is not None:
                break
        # prefix / contains next
        if matched_idx is None:
            for alias in aliases:
                for idx, raw, nh in normed:
                    if idx in used_indices or not nh:
                        continue
                    if nh.startswith(alias):
                        matched_idx, matched_raw, matched_alias = idx, raw, alias
                        break
                if matched_idx is not None:
                    break
        if matched_idx is None:
            for alias in aliases:
                for idx, raw, nh in normed:
                    if idx in used_indices or not nh:
                        continue
                    if alias in nh:
                        matched_idx, matched_raw, matched_alias = idx, raw, alias
                        break
                if matched_idx is not None:
                    break

        if matched_idx is not None:
            col_map[field] = matched_idx
            used_indices.add(matched_idx)
        audit.append(
            {
                "canonical": field,
                "label": CANONICAL_LABELS.get(field, field),
                "source_col_index": (matched_idx + 1)
                if matched_idx is not None
                else None,
                "source_header": matched_raw,
                "matched_alias": matched_alias,
                "status": "MAPPED" if matched_idx is not None else "ABSENT_IN_VERSION",
            }
        )

    return col_map, audit


def parse_line_level_excel(path: Path, filename_hint: str = "") -> dict[str, Any]:
    """Parse a US/CA Line Level Excel workbook (69-col or 38-col)."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet_name = (
        "Supplier Input" if "Supplier Input" in wb.sheetnames else wb.sheetnames[0]
    )
    ws = wb[sheet_name]
    ws.reset_dimensions()

    preview = list(ws.iter_rows(min_row=1, max_row=6, values_only=True))
    if not preview:
        wb.close()
        raise ValueError("Excel 工作表为空，未检测到有效表头")

    hdr_row_idx = _find_header_row(preview)
    header_row = preview[hdr_row_idx - 1]
    non_empty_cols = sum(1 for c in header_row if clean_str(c) != "")
    schema_version = (
        "69col"
        if non_empty_cols >= 50
        else ("38col" if non_empty_cols >= 28 else f"{non_empty_cols}col")
    )

    col_map, mapping_audit = _match_headers(header_row)
    if "po_nbr" not in col_map or "item_number" not in col_map:
        wb.close()
        raise ValueError(
            "无法识别 PO Nbr 或 Item Number 表头，请确认上传的是沃尔玛 Line Level 文件"
        )

    def _get(row: tuple[Any, ...], key: str) -> Any:
        i = col_map.get(key)
        if i is None or i >= len(row):
            return None
        return row[i]

    parsed_rows: list[dict[str, Any]] = []
    ca_votes = 0
    us_votes = 0

    for row in ws.iter_rows(min_row=hdr_row_idx + 1, values_only=True):
        if not row or not any(v is not None and str(v).strip() != "" for v in row[:15]):
            continue
        po_nbr = clean_id(_get(row, "po_nbr"), zfill=10)
        item_nbr = clean_id(_get(row, "item_number"))
        desc = clean_str(_get(row, "description"))
        if not po_nbr and not item_nbr and not desc:
            continue

        dept = clean_id(_get(row, "dept_nbr"))
        po_type = clean_id(_get(row, "po_type"))
        dest_country = clean_str(_get(row, "destination_country")).upper()
        dest_raw = clean_str(_get(row, "destination_raw"))
        if (
            dest_country == "CA"
            or po_type == "23"
            or dept == "9"
            or "VIDC" in dest_raw.upper()
            or "EIDC" in dest_raw.upper()
        ):
            ca_votes += 1
        else:
            us_votes += 1

        qty = to_int(_get(row, "qty_original"), default=None)
        ship_orig = to_date(_get(row, "ship_date_original"))
        ship_latest = to_date(_get(row, "ship_date_latest")) or ship_orig
        instore_orig = to_date(_get(row, "instore_date_original"))
        instore_latest = to_date(_get(row, "instore_date_latest")) or instore_orig

        parsed_rows.append(
            {
                "dept_nbr": dept,
                "po_nbr": po_nbr,
                "po_line_nbr": clean_id(_get(row, "po_line_nbr")) or "1",
                "po_type": po_type,
                "po_create_date": to_date(_get(row, "po_create_date")),
                "item_number": item_nbr,
                "vendor_stock_nbr": clean_str(_get(row, "vendor_stock_nbr")).upper(),
                "color": clean_str(_get(row, "color")),
                "description": desc,
                "supplier_name": clean_str(_get(row, "supplier_name"))
                or "SHANGHAI PHOENIX IMP.& EXP.CO, LTD",
                "buyer_name": clean_str(_get(row, "buyer_name")),
                "qty_original": qty,  # preserve None for EMPTY_FIELD detection
                "lead_time": to_int(_get(row, "lead_time")),
                "season": clean_str(_get(row, "season")),
                "event_code": clean_str(_get(row, "event_code")).upper(),
                "factory_raw": clean_str(_get(row, "factory_raw")),
                "destination_raw": dest_raw,
                "origin_country": clean_str(_get(row, "origin_country")).upper(),
                "maap_original": to_date(_get(row, "maap_original")),
                "maap_revised": to_date(_get(row, "maap_revised")),
                "ship_date_original": ship_orig,
                "ship_date_latest": ship_latest,
                "cargo_ready_date": to_date(_get(row, "cargo_ready_date")),
                "instore_date_original": instore_orig,
                "instore_date_latest": instore_latest,
                "atd_date": to_date(_get(row, "atd_date")),
                "revision_reason": clean_str(_get(row, "revision_reason")),
                "revision_comment": clean_str(_get(row, "revision_comment")),
                "milestone_risk": clean_str(_get(row, "milestone_risk")),
                "booking_risk": clean_str(_get(row, "booking_risk")),
                "final_inspection_result": clean_str(
                    _get(row, "final_inspection_result")
                ),
                "final_inspection_risk": clean_str(_get(row, "final_inspection_risk")),
                "shipment_readiness_risk": clean_str(
                    _get(row, "shipment_readiness_risk")
                ),
            }
        )

    wb.close()

    hint = (filename_hint or path.name).upper()
    if ca_votes > us_votes or (
        ca_votes == 0 and us_votes == 0 and ("加拿大" in hint or "CA" in hint)
    ):
        market = "CA"
    else:
        market = "US"

    # Compute raw stat about Original vs Current Ship Date within the same file
    orig_diff_count = sum(
        1
        for r in parsed_rows
        if r["ship_date_original"]
        and r["ship_date_latest"]
        and r["ship_date_original"] != r["ship_date_latest"]
    )
    rev_reason_filled = sum(
        1 for r in parsed_rows if r["revision_reason"] or r["revision_comment"]
    )

    return {
        "sheet_name": sheet_name,
        "header_row": hdr_row_idx,
        "source_col_count": non_empty_cols,
        "schema_version": schema_version,
        "market": market,
        "rows": parsed_rows,
        "column_mapping": mapping_audit,
        "mapped_count": sum(1 for m in mapping_audit if m["status"] == "MAPPED"),
        "orig_vs_latest_ship_diff": orig_diff_count,
        "rev_reason_filled_count": rev_reason_filled,
    }
