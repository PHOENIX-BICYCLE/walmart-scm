"""Merged-cell-aware YC & DF factory return parser, color-coded Excel exporter & swelling calibrator.

Key correctness fix over naive parsing:
  - Resolves Excel merged ranges on the FCL column (e.g. DF PO 0130813954 has TWO separate
    merged cells H2:H3 = '1*40HQ' and H4:H6 = '1*40HQ', totaling 2*40HQ, NOT 1*40HQ!).
  - Computes real CBM for DF returns using SkuMaster.cbm_booking (DF template lacks CBM columns).
  - Resolves merged packing notes (e.g. L30:L37 detailing all 5 containers of PO 0130813966).
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .excel_utils import (
    build_merged_lookup,
    clean_id,
    clean_str,
    to_date,
    to_float,
    to_int,
)
from .rules import normalize_port

_FCL_RE = re.compile(
    r"(\d+)\s*[\*xX×]\s*(40\s*['′]?\s*H[QC]|40\s*['′]?\s*GP|20\s*['′]?\s*GP)", re.I
)
_PO_HDR_RE = re.compile(r"(?<![a-z])po(?![a-z])")
_YC_HDR_RE = re.compile(r"(?<![a-z])yc(?![a-z])")
_YC_TAG_RE = re.compile(r"(?<![A-Z])YC(?![A-Z])")
_DF_TAG_RE = re.compile(r"(?<![A-Z])DF(?![A-Z])")


def parse_fcl_text(raw: str) -> tuple[int, str]:
    s = (raw or "").strip().upper()
    m = _FCL_RE.search(s)
    if not m:
        return 0, "40HQ"
    cnt = int(m.group(1))
    ct = re.sub(r"[\s'′]+", "", m.group(2)).replace("40HC", "40HQ")
    return cnt, ct


def _cell_val(
    ws: Any, merged: dict[tuple[int, int], tuple[str, Any]], r: int, c: int
) -> Any:
    if (r, c) in merged:
        return merged[(r, c)][1]
    return ws.cell(r, c).value


def _detect_sheet_factory(
    ws: Any, path_name: str, factory_hint: str, multi_sheet: bool = False
) -> str | None:
    """Detect whether a worksheet is a valid YC or DF return sheet (None => skip)."""
    if ws.max_row < 2 or ws.max_column < 8:
        return None
    hdrs = [
        clean_str(ws.cell(1, c).value).replace("\n", " ").lower()
        for c in range(1, ws.max_column + 1)
    ]
    has_po = any(_PO_HDR_RE.search(h) or "po#" in h or "po nbr" in h for h in hdrs[:3])
    has_item = any("item" in h for h in hdrs[:5])
    has_fcl = any(k in h for h in hdrs for k in ("fcl", "柜型", "柜量", "container"))
    if not (has_po and has_item and has_fcl):
        return None

    fcl_col8 = len(hdrs) >= 8 and "fcl" in hdrs[7]
    fcl_col11 = len(hdrs) >= 11 and "fcl" in hdrs[10]
    hdr_is_yc = any(
        _YC_HDR_RE.search(h) or "单体" in h or "sh体积" in h for h in hdrs
    ) or (fcl_col11 and not fcl_col8)
    hdr_is_df = any("whse" in h or "po#" in h or "排装" in h for h in hdrs) or (
        fcl_col8 and not fcl_col11
    )
    if hdr_is_yc and not hdr_is_df:
        return "YC"
    if hdr_is_df and not hdr_is_yc:
        return "DF"

    title_raw = ws.title or ""
    title_u = title_raw.upper()
    title_is_yc = bool(_YC_TAG_RE.search(title_u)) or "悦驰" in title_raw
    title_is_df = bool(_DF_TAG_RE.search(title_u)) or "丹凤" in title_raw
    if title_is_yc and not title_is_df:
        return "YC"
    if title_is_df and not title_is_yc:
        return "DF"

    hint_u = (factory_hint or "").strip().upper()
    if hint_u in ("YC", "DF"):
        return hint_u

    name_u = (path_name or "").upper()
    name_is_yc = bool(_YC_TAG_RE.search(name_u)) or "悦驰" in (path_name or "")
    name_is_df = bool(_DF_TAG_RE.search(name_u)) or "丹凤" in (path_name or "")
    if name_is_yc and not name_is_df:
        return "YC"
    if name_is_df and not name_is_yc:
        return "DF"
    return "DF" if not multi_sheet or fcl_col8 else "YC"


def _parse_return_worksheet(
    ws: Any,
    sheet_idx: int,
    factory_code: str,
    filename: str,
    cbm_lookup: dict[str, float],
    batch_tag: str,
) -> list[dict[str, Any]]:
    merged = build_merged_lookup(ws)
    sheet_tag = f"S{sheet_idx}"
    records: list[dict[str, Any]] = []

    if factory_code == "YC":
        for r in range(2, ws.max_row + 1):
            po = clean_id(_cell_val(ws, merged, r, 1), zfill=10)
            if not po or not po[0].isdigit():
                continue
            item = clean_id(ws.cell(r, 3).value)
            if not item:
                continue
            desc = clean_str(ws.cell(r, 4).value)
            ord_q = max(0, to_int(ws.cell(r, 5).value, 0) or 0)
            sh_q = max(0, to_int(ws.cell(r, 6).value, ord_q) or 0)
            fac_q = max(0, to_int(ws.cell(r, 7).value, sh_q) or 0)
            raw_unit_cbm = to_float(ws.cell(r, 8).value)
            unit_cbm = (
                max(0.0, raw_unit_cbm)
                if (raw_unit_cbm is not None and raw_unit_cbm > 0)
                else max(0.0, cbm_lookup.get(item, 0.0))
            )
            raw_sh_cbm = to_float(ws.cell(r, 9).value)
            raw_fac_cbm = to_float(ws.cell(r, 10).value)
            sh_cbm = (
                0.0
                if sh_q == 0
                else (
                    raw_sh_cbm
                    if (raw_sh_cbm is not None and raw_sh_cbm > 0)
                    else round(sh_q * unit_cbm, 4)
                )
            )
            fac_cbm = (
                0.0
                if fac_q == 0
                else (
                    raw_fac_cbm
                    if (raw_fac_cbm is not None and raw_fac_cbm > 0)
                    else round(fac_q * unit_cbm, 4)
                )
            )

            if (r, 11) in merged:
                grp_coord, fcl_val = merged[(r, 11)]
                fcl_text = clean_str(fcl_val)
                # Omit PO from merged group ID so cross-PO consolidated containers stay in one group.
                grp_id = f"YC:{sheet_tag}:{grp_coord}"
            else:
                fcl_text = clean_str(ws.cell(r, 11).value)
                grp_id = (
                    f"YC:{sheet_tag}:R{r}" if fcl_text else f"YC:{sheet_tag}:{po}:AUTO"
                )
            fcl_cnt, ctype = parse_fcl_text(fcl_text)

            dest = normalize_port(clean_str(_cell_val(ws, merged, r, 12)))
            ship_d = to_date(_cell_val(ws, merged, r, 13))
            ev = clean_str(_cell_val(ws, merged, r, 14)).upper()
            inst_d = to_date(_cell_val(ws, merged, r, 15))
            records.append(
                {
                    "batch_tag": batch_tag,
                    "factory_code": "YC",
                    "filename": filename,
                    "po_nbr": po,
                    "po_type": clean_id(_cell_val(ws, merged, r, 2)) or "40",
                    "item_number": item,
                    "description": desc,
                    "order_qty": ord_q,
                    "sh_suggested_qty": sh_q,
                    "factory_qty": fac_q,
                    "unit_cbm": round(unit_cbm, 6),
                    "sh_cbm": round(sh_cbm, 4),
                    "factory_cbm": round(fac_cbm, 4),
                    "fcl_group_id": grp_id,
                    "fcl_text": fcl_text,
                    "fcl_count": fcl_cnt,
                    "container_type": ctype,
                    "destination_port": dest,
                    "ship_date": ship_d,
                    "instore_date": inst_d,
                    "event_code": ev,
                    "packing_note": "",
                }
            )
    else:
        for r in range(2, ws.max_row + 1):
            po = clean_id(_cell_val(ws, merged, r, 1), zfill=10)
            if not po or not po[0].isdigit():
                continue
            item = clean_id(ws.cell(r, 3).value)
            if not item:
                continue
            desc = clean_str(ws.cell(r, 4).value)
            ord_q = max(0, to_int(ws.cell(r, 5).value, 0) or 0)
            fac_q = max(0, to_int(ws.cell(r, 6).value, ord_q) or 0)
            dest = normalize_port(clean_str(_cell_val(ws, merged, r, 7)))

            if (r, 8) in merged:
                grp_coord, fcl_val = merged[(r, 8)]
                fcl_text = clean_str(fcl_val)
                grp_id = f"DF:{sheet_tag}:{grp_coord}"
            else:
                fcl_text = clean_str(ws.cell(r, 8).value)
                grp_id = (
                    f"DF:{sheet_tag}:R{r}" if fcl_text else f"DF:{sheet_tag}:{po}:AUTO"
                )
            fcl_cnt, ctype = parse_fcl_text(fcl_text)

            ship_d = to_date(_cell_val(ws, merged, r, 9))
            ev = clean_str(_cell_val(ws, merged, r, 10)).upper()
            inst_d = to_date(_cell_val(ws, merged, r, 11))
            note = clean_str(_cell_val(ws, merged, r, 12))

            unit_cbm = max(0.0, cbm_lookup.get(item, 0.0))
            records.append(
                {
                    "batch_tag": batch_tag,
                    "factory_code": "DF",
                    "filename": filename,
                    "po_nbr": po,
                    "po_type": clean_id(_cell_val(ws, merged, r, 2)) or "40",
                    "item_number": item,
                    "description": desc,
                    "order_qty": ord_q,
                    "sh_suggested_qty": ord_q,
                    "factory_qty": fac_q,
                    "unit_cbm": round(unit_cbm, 6),
                    "sh_cbm": round(ord_q * unit_cbm, 4),
                    "factory_cbm": round(fac_q * unit_cbm, 4),
                    "fcl_group_id": grp_id,
                    "fcl_text": fcl_text,
                    "fcl_count": fcl_cnt,
                    "container_type": ctype,
                    "destination_port": dest,
                    "ship_date": ship_d,
                    "instore_date": inst_d,
                    "event_code": ev,
                    "packing_note": note,
                }
            )

    return records


def parse_factory_return(
    path: Path,
    cbm_by_item: dict[str, float] | None = None,
    factory_hint: str = "",
    batch_tag: str = "2026-12-02",
) -> list[dict[str, Any]]:
    """Auto-detect and parse all valid YC/DF factory return sheets with merged-cell FCL groups."""
    cbm_lookup = cbm_by_item or {}
    wb = openpyxl.load_workbook(path, data_only=True)
    records: list[dict[str, Any]] = []
    try:
        sheets = list(wb.worksheets)
        multi_sheet = len(sheets) > 1
        for sheet_idx, ws in enumerate(sheets, start=1):
            fac = _detect_sheet_factory(ws, path.name, factory_hint, multi_sheet)
            if not fac:
                continue
            records.extend(
                _parse_return_worksheet(
                    ws, sheet_idx, fac, path.name, cbm_lookup, batch_tag
                )
            )
    finally:
        wb.close()
    return records


def count_distinct_fcl(rows: list[Any]) -> int:
    """Count distinct physical containers without double-counting cross-PO merged FCL groups."""
    seen: dict[str, int] = {}
    for r in rows:
        gid = r["fcl_group_id"] if isinstance(r, dict) else r.fcl_group_id
        fc = r["fcl_count"] if isinstance(r, dict) else r.fcl_count
        if gid and fc > 0 and gid not in seen:
            seen[gid] = fc
    return sum(seen.values())


def summarize_factory_returns_by_po(rows: list[Any]) -> list[dict[str, Any]]:
    """Aggregate factory return lines per PO with accurate distinct merged FCL group counts."""
    by_po: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for r in rows:
        fac = r["factory_code"] if isinstance(r, dict) else r.factory_code
        po = r["po_nbr"] if isinstance(r, dict) else r.po_nbr
        by_po[(fac, po)].append(r)

    summary = []
    for (fac, po), grp in sorted(by_po.items()):
        seen_groups: dict[str, tuple[int, str]] = {}
        notes: list[str] = []
        ord_sum = sh_sum = fac_sum = 0
        sh_cbm = fac_cbm = 0.0
        dest = ""
        for r in grp:
            g = r["fcl_group_id"] if isinstance(r, dict) else r.fcl_group_id
            fc = r["fcl_count"] if isinstance(r, dict) else r.fcl_count
            ct = r["container_type"] if isinstance(r, dict) else r.container_type
            if g and fc > 0 and g not in seen_groups:
                seen_groups[g] = (fc, ct)
            ord_sum += (r["order_qty"] if isinstance(r, dict) else r.order_qty) or 0
            sh_sum += (
                r["sh_suggested_qty"] if isinstance(r, dict) else r.sh_suggested_qty
            ) or 0
            fac_sum += (r["factory_qty"] if isinstance(r, dict) else r.factory_qty) or 0
            sh_cbm += (r["sh_cbm"] if isinstance(r, dict) else r.sh_cbm) or 0.0
            fac_cbm += (
                r["factory_cbm"] if isinstance(r, dict) else r.factory_cbm
            ) or 0.0
            dest = dest or (
                r["destination_port"] if isinstance(r, dict) else r.destination_port
            )
            nt = (r["packing_note"] if isinstance(r, dict) else r.packing_note) or ""
            if nt and nt not in notes:
                notes.append(nt)

        total_fcl = sum(v[0] for v in seen_groups.values())
        type_counts: dict[str, int] = defaultdict(int)
        for cnt, ct in seen_groups.values():
            type_counts[ct] += cnt
        fcl_label = (
            " + ".join(f"{c}*{t}" for t, c in sorted(type_counts.items()))
            if type_counts
            else "未标注"
        )
        cap = sum(
            cnt * (69.5 if ct == "40HQ" else (29.5 if ct == "20GP" else 58.5))
            for cnt, ct in seen_groups.values()
        )
        summary.append(
            {
                "factory_code": fac,
                "po_nbr": po,
                "destination_port": dest,
                "line_count": len(grp),
                "order_qty": ord_sum,
                "sh_suggested_qty": sh_sum,
                "factory_qty": fac_sum,
                "qty_delta": fac_sum - ord_sum,
                "sh_cbm": round(sh_cbm, 2),
                "factory_cbm": round(fac_cbm, 2),
                "fcl_count": total_fcl,
                "fcl_groups": len(seen_groups),
                "fcl_label": fcl_label,
                "implied_avg_cbm_per_unit": round(fac_cbm / total_fcl, 2)
                if total_fcl > 0
                else 0.0,
                "implied_fill_rate": round(fac_cbm / cap, 4) if cap > 0 else 0.0,
                "packing_notes": notes,
            }
        )
    return summary


def calculate_swelling_calibration(
    return_rows: list[dict[str, Any]], nominal_40hq_cbm: float = 68.0
) -> list[dict[str, Any]]:
    """Compute suggested swelling factor alpha_i per SKU from actual container return fill ratios."""
    by_grp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in return_rows:
        if r["fcl_group_id"] and r["fcl_count"] > 0 and r["factory_cbm"] > 0:
            by_grp[r["fcl_group_id"]].append(r)

    sku_ratios: dict[str, list[float]] = defaultdict(list)
    sku_desc: dict[str, str] = {}
    sku_qty_delta: dict[str, list[tuple[int, int]]] = defaultdict(list)

    for _gid, grp in by_grp.items():
        fc = grp[0]["fcl_count"]
        ct = grp[0]["container_type"]
        nom = fc * (
            nominal_40hq_cbm if ct == "40HQ" else (28.0 if ct == "20GP" else 57.5)
        )
        tot_cbm = sum(r["factory_cbm"] for r in grp)
        if tot_cbm <= 10.0:
            continue
        # If factory packed MORE nominal CBM (e.g. 69.5 vs 68.0), real box is slightly tighter (<1.0);
        # if factory packed LESS (e.g. 64.5 vs 68.0), boxes bulge (>1.0). Clamp safely to [0.92, 1.08].
        alpha = max(0.92, min(1.08, nom / tot_cbm))
        for r in grp:
            it = r["item_number"]
            sku_ratios[it].append(alpha)
            sku_desc[it] = r["description"]
            sku_qty_delta[it].append((r["sh_suggested_qty"], r["factory_qty"]))

    out = []
    for it, vals in sorted(sku_ratios.items()):
        avg_a = round(sum(vals) / len(vals), 4)
        sh_sum = sum(x[0] for x in sku_qty_delta[it])
        fac_sum = sum(x[1] for x in sku_qty_delta[it])
        out.append(
            {
                "item_number": it,
                "description": sku_desc.get(it, ""),
                "sample_groups": len(vals),
                "sh_qty_sum": sh_sum,
                "factory_qty_sum": fac_sum,
                "qty_diff": fac_sum - sh_sum,
                "suggested_swelling_factor": avg_a,
                "direction": "偏胀箱（建议调大系数）"
                if avg_a > 1.005
                else ("可多装（箱规偏保守）" if avg_a < 0.995 else "贴合标准"),
            }
        )
    return out


_BAND_FILLS = ["EFF6FF", "ECFDF5", "FEF3C7", "F3E8FF", "FCE7F3", "E0F2FE"]
_HDR_FILL = PatternFill("solid", fgColor="0F2744")
_HDR_FONT = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
_THIN = Side(border_style="thin", color="CBD5E1")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)


def export_return_workbook(
    units: list[dict[str, Any]], out_path: Path, fmt: str = "BOTH"
) -> Path:
    """Export color-coded Excel matching native YC (16-col) & DF (12-col) formats with live formulas."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    yc_units = [u for u in units if u["factory_code"] == "YC"]
    df_units = [u for u in units if u["factory_code"] == "DF"]

    if fmt in ("BOTH", "YC"):
        ws = wb.create_sheet("YC_悦驰锂电返表")
        headers = [
            "PO Nbr",
            "PO Type",
            "Item Number",
            "Item Description",
            "PO Qty (Pieces)",
            "Suggested Qty",
            "YC 建议",
            "单体 CBM",
            "SH体积",
            "YC体积",
            "FCL",
            "Destination",
            "PO Ship Date",
            "Event Code",
            "In-Store Date",
            "柜号/总体积",
        ]
        ws.append(headers)
        for c in range(1, len(headers) + 1):
            cell = ws.cell(1, c)
            cell.fill = _HDR_FILL
            cell.font = _HDR_FONT
            cell.alignment = Alignment(
                horizontal="center", vertical="center", wrap_text=True
            )
            cell.border = _BORDER
        ws.row_dimensions[1].height = 28

        r = 2
        for idx, u in enumerate(yc_units):
            band = PatternFill("solid", fgColor=_BAND_FILLS[idx % len(_BAND_FILLS)])
            start_r = r
            for it in u["items"]:
                fac_q = it.get("qty_factory_confirmed")
                vals = [
                    it["po_nbr"],
                    int(it["po_type"])
                    if str(it["po_type"]).isdigit()
                    else it["po_type"],
                    it["item_number"],
                    it["description"],
                    int(it["qty_original"]),
                    int(it["qty_suggested"]),
                    int(fac_q) if fac_q is not None else int(it["qty_suggested"]),
                    round(float(it["unit_cbm"]), 6),
                    f"=ROUND(F{r}*H{r},4)",
                    f"=ROUND(G{r}*H{r},4)",
                    f"1*{u['container_type']}",
                    it["destination_port"],
                    it["ship_date"],
                    it["event_code"],
                    it["instore_date"],
                    f"{u['unit_code']} ({u['effective_cbm']:.2f} CBM / {u['fill_rate'] * 100:.1f}%)",
                ]
                for c, v in enumerate(vals, 1):
                    cell = ws.cell(r, c, v)
                    cell.fill = band
                    cell.border = _BORDER
                    if c in (13, 15) and isinstance(v, (dt.date, dt.datetime)):
                        cell.number_format = "yyyy-mm-dd"
                r += 1
            if r - 1 > start_r:
                ws.merge_cells(
                    start_row=start_r, start_column=11, end_row=r - 1, end_column=11
                )
                ws.merge_cells(
                    start_row=start_r, start_column=16, end_row=r - 1, end_column=16
                )
                ws.cell(start_r, 11).alignment = Alignment(
                    horizontal="center", vertical="center"
                )
                ws.cell(start_r, 16).alignment = Alignment(
                    horizontal="center", vertical="center", wrap_text=True
                )
        if r > 2:
            ws.cell(r, 4, "合计 TOTAL").font = Font(bold=True)
            for col_i, col_l in ((5, "E"), (6, "F"), (7, "G"), (9, "I"), (10, "J")):
                c = ws.cell(r, col_i, f"=SUM({col_l}2:{col_l}{r - 1})")
                c.font = Font(bold=True)
        widths = [14, 9, 13, 30, 14, 13, 11, 11, 11, 11, 11, 21, 13, 14, 13, 24]
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w

    if fmt in ("BOTH", "DF"):
        ws = wb.create_sheet("DF_丹凤自行车返表")
        headers = [
            "PO#",
            "PO Type",
            "Item Nbr",
            "Item Desc 1",
            "Order Qty",
            "Suggested Qty",
            "Whse Nbr",
            "FCL",
            "shipdate",
            "Event Code",
            "instore date",
            "排装说明 / 预估CBM",
        ]
        ws.append(headers)
        for c in range(1, len(headers) + 1):
            cell = ws.cell(1, c)
            cell.fill = _HDR_FILL
            cell.font = _HDR_FONT
            cell.alignment = Alignment(
                horizontal="center", vertical="center", wrap_text=True
            )
            cell.border = _BORDER
        ws.row_dimensions[1].height = 28

        r = 2
        for idx, u in enumerate(df_units):
            band = PatternFill("solid", fgColor=_BAND_FILLS[idx % len(_BAND_FILLS)])
            start_r = r
            for it in u["items"]:
                fac_q = it.get("qty_factory_confirmed")
                note = (
                    it.get("packing_note")
                    or f"{u['unit_code']} | 单体 {it['unit_cbm']:.4f} | 占 {it['effective_cbm']:.2f} CBM"
                )
                vals = [
                    it["po_nbr"],
                    int(it["po_type"])
                    if str(it["po_type"]).isdigit()
                    else it["po_type"],
                    it["item_number"],
                    it["description"],
                    int(it["qty_original"]),
                    int(fac_q) if fac_q is not None else int(it["qty_suggested"]),
                    it["destination_port"],
                    f"1*{u['container_type']}",
                    it["ship_date"],
                    it["event_code"],
                    it["instore_date"],
                    note,
                ]
                for c, v in enumerate(vals, 1):
                    cell = ws.cell(r, c, v)
                    cell.fill = band
                    cell.border = _BORDER
                    if c in (9, 11) and isinstance(v, (dt.date, dt.datetime)):
                        cell.number_format = "yyyy-mm-dd"
                r += 1
            if r - 1 > start_r:
                ws.merge_cells(
                    start_row=start_r, start_column=8, end_row=r - 1, end_column=8
                )
                ws.cell(start_r, 8).alignment = Alignment(
                    horizontal="center", vertical="center"
                )
        if r > 2:
            ws.cell(r, 4, "合计 TOTAL").font = Font(bold=True)
            ws.cell(r, 5, f"=SUM(E2:E{r - 1})").font = Font(bold=True)
            ws.cell(r, 6, f"=SUM(F2:F{r - 1})").font = Font(bold=True)
        widths = [14, 9, 13, 32, 11, 13, 21, 11, 13, 14, 13, 36]
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w

    if not wb.sheetnames:
        ws = wb.create_sheet("Summary")
        ws.append(["无匹配工厂货柜数据"])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path
