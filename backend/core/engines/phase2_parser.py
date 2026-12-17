"""Phase 2 real-file parsers, 3-tier forecast simulator, Weekly Report exporter & FIFO engine."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .excel_utils import clean_id, clean_str, to_date, to_float, to_int
from .master_parser import classify_category


def parse_demand_ledger(path: Path) -> list[dict[str, Any]]:
    """Parse 要货单台账 (3).xlsx -> 要货单明细 (use read_only=False because WPS omits dimensions)."""
    if not path.exists():
        return []
    wb = openpyxl.load_workbook(path, read_only=False, data_only=True)
    ws = wb["要货单明细"] if "要货单明细" in wb.sheetnames else wb.active
    rows: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for r in range(3, ws.max_row + 1):
        rk = clean_str(ws.cell(r, 1).value)
        if not rk:
            continue
        if rk in seen_keys:
            rk = f"{rk}#R{r}"
        seen_keys.add(rk)
        order_no = clean_str(ws.cell(r, 2).value)
        line_no = clean_str(ws.cell(r, 3).value)
        fac_name = clean_str(ws.cell(r, 4).value)
        fac_code = "YC" if ("悦驰" in fac_name or "YC" in fac_name.upper()) else "DF"
        mkt = clean_str(ws.cell(r, 5).value) or "美国"
        cat = clean_str(ws.cell(r, 6).value) or "pedal"
        kind = clean_str(ws.cell(r, 7).value) or "正式单"
        order_date = to_date(ws.cell(r, 8).value)
        status_raw = clean_str(ws.cell(r, 9).value)
        item_nbr = clean_id(ws.cell(r, 10).value)
        desc = clean_str(ws.cell(r, 11).value)
        rem_raw = to_int(ws.cell(r, 12).value)
        woff_raw = to_int(ws.cell(r, 13).value, 0) or 0
        qty_ord = to_int(ws.cell(r, 14).value, 0) or 0
        due_date = to_date(ws.cell(r, 16).value)
        inv_price = to_float(ws.cell(r, 17).value)
        remark = " | ".join(
            filter(
                None, [clean_str(ws.cell(r, 18).value), clean_str(ws.cell(r, 19).value)]
            )
        )

        is_sample = ("样车" in kind) or ("不可核销" in status_raw)
        woff_abs = abs(woff_raw)
        if rem_raw is not None:
            remaining = max(0, rem_raw)
        elif status_raw == "已核销" and woff_abs > 0:
            remaining = max(0, qty_ord - woff_abs)
        elif status_raw == "已核销" and "预测" in kind and woff_abs == 0:
            # In WPS sheet cached formula for col 12 may be None; show un-deducted balance only if open
            remaining = 0
        elif is_sample or status_raw == "已关闭":
            remaining = 0
        else:
            remaining = max(0, qty_ord - woff_abs)

        rows.append(
            {
                "row_key": rk,
                "order_no": order_no,
                "line_no": line_no,
                "factory_name": fac_name,
                "factory_code": fac_code,
                "market": mkt,
                "category": cat,
                "order_kind": kind,
                "order_date": order_date,
                "status_raw": status_raw
                or (
                    "样车单不可核销"
                    if is_sample
                    else ("已核销" if remaining == 0 and qty_ord > 0 else "待核销")
                ),
                "item_number": item_nbr,
                "description": desc,
                "qty_ordered": qty_ord,
                "qty_written_off_init": woff_abs
                if woff_abs > 0
                else (qty_ord if status_raw == "已核销" else 0),
                "qty_written_off_sim": 0,
                "qty_remaining": remaining,
                "is_writeoff_eligible": (not is_sample)
                and (status_raw != "已关闭")
                and ("预测" in kind or "FLOW" in kind.upper() or status_raw == ""),
                "factory_due_date": due_date,
                "invoice_price_rmb": inv_price,
                "remark": remark,
            }
        )
    wb.close()
    return rows


def parse_rcep_and_tubes(
    path: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse real Indonesian RCEP COO frame ledger & Tubes shipping plan from PRODUCTION PLAN 7.23."""
    if not path.exists():
        return [], []
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rcep_rows: list[dict[str, Any]] = []
    if "产地证数量" in wb.sheetnames:
        ws = wb["产地证数量"]
        ws.reset_dimensions()
        for row in ws.iter_rows(min_row=3, max_row=800, values_only=True):
            if not row or len(row) < 5:
                continue
            model = clean_str(row[2])
            qty = to_int(row[4], 0) or 0
            if not model or qty <= 0:
                continue
            rcep_rows.append(
                {
                    "import_date": to_date(row[0]),
                    "frame_desc": clean_str(row[1]),
                    "model_no": model.upper(),
                    "item_desc": clean_str(row[3]),
                    "qty_sets": qty,
                    "rcep_cert_no": clean_str(row[5]) if len(row) > 5 else "",
                    "invoice_no": clean_str(row[6]) if len(row) > 6 else "",
                }
            )

    tube_rows: list[dict[str, Any]] = []
    if "TUBES SHIPPING PLAN" in wb.sheetnames:
        ws = wb["TUBES SHIPPING PLAN"]
        ws.reset_dimensions()
        for row in ws.iter_rows(min_row=2, max_row=450, values_only=True):
            if not row or len(row) < 6:
                continue
            status = clean_str(row[0])
            model = clean_str(row[5])
            qty = to_int(row[4], 0) or 0
            if not model or qty <= 0:
                continue
            rem = to_int(row[11], 0) if len(row) > 11 and row[11] is not None else 0
            tube_rows.append(
                {
                    "status": status or "In-Plan",
                    "container_info": clean_str(row[1]),
                    "etd": to_date(row[2]),
                    "eta": to_date(row[3]),
                    "qty": qty,
                    "remaining_qty": max(0, rem or 0),
                    "model_desc": model,
                    "tube_unit_price": to_float(row[6]) if len(row) > 6 else None,
                    "invoice_no": clean_str(row[8]) if len(row) > 8 else "",
                    "complaint_note": clean_str(row[9]) if len(row) > 9 else "",
                }
            )
    wb.close()
    return rcep_rows, tube_rows


def parse_ort_summary(path: Path) -> tuple[dict[str, Any], dict[str, int]]:
    """Inspect real 563-col ORT Week202640 workbook quickly via read_only streaming."""
    if not path.exists():
        return {
            "week_code": "202640",
            "filename": "",
            "sheet_count": 0,
            "max_columns": 0,
            "dc_item_rows": 0,
            "unique_items": 0,
            "sheets_meta": [],
        }, {}
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    meta = []
    max_cols = 0
    dc_by_item: dict[str, set[str]] = defaultdict(set)
    fcst_rows = 0

    for s in wb.sheetnames:
        ws = wb[s]
        ws.reset_dimensions()
        first_two = list(ws.iter_rows(min_row=1, max_row=2, values_only=True))
        col_cnt = max((len(r) for r in first_two), default=0)
        if col_cnt > max_cols:
            max_cols = col_cnt
        rcnt = 0
        if s == "Fcst":
            for row in ws.iter_rows(min_row=3, values_only=True):
                if not row or not row[1]:
                    continue
                rcnt += 1
                dcitem = clean_str(row[1])
                if len(dcitem) >= 10:
                    dc_by_item[dcitem[4:]].add(dcitem[:4])
            fcst_rows = rcnt
        else:
            rcnt = ws.max_row or 0
        meta.append({"sheet": s, "cols": col_cnt, "rows": rcnt})

    wb.close()
    item_dc_counts = {k: len(v) for k, v in dc_by_item.items()}
    summary = {
        "week_code": "202640",
        "filename": path.name,
        "sheet_count": len(meta),
        "max_columns": max_cols,
        "dc_item_rows": fcst_rows,
        "unique_items": len(item_dc_counts),
        "sheets_meta": meta,
    }
    return summary, item_dc_counts


def parse_dotcom_weekly(sales_path: Path, inv_path: Path) -> list[dict[str, Any]]:
    """Fuse real Scintilla Dotcom Sales & Inventory WK01-WK39 into weekly item points."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}

    if sales_path.exists():
        wb = openpyxl.load_workbook(sales_path, read_only=True, data_only=True)
        ws = wb["Sheet1"]
        ws.reset_dimensions()
        for row in ws.iter_rows(min_row=2, values_only=True):
            if not row or not row[0]:
                continue
            wk = clean_id(row[0])
            item = clean_id(row[3])
            if not wk or not item:
                continue
            rec = merged.setdefault(
                (wk, item),
                {
                    "week_code": wk,
                    "subcategory": clean_str(row[2]),
                    "item_number": item,
                    "description": clean_str(row[4]),
                    "sales_ty_usd": 0.0,
                    "sales_ly_usd": 0.0,
                    "units_ty": 0,
                    "units_ly": 0,
                    "ats_ty": 0,
                    "on_hand_ty": 0,
                },
            )
            rec["sales_ly_usd"] += to_float(row[5]) or 0.0
            rec["sales_ty_usd"] += to_float(row[6]) or 0.0
            rec["units_ly"] += to_int(row[7], 0) or 0
            rec["units_ty"] += to_int(row[8], 0) or 0
        wb.close()

    if inv_path.exists():
        wb = openpyxl.load_workbook(inv_path, read_only=True, data_only=True)
        ws = wb["Sheet1"]
        ws.reset_dimensions()
        for row in ws.iter_rows(min_row=2, values_only=True):
            if not row or not row[0]:
                continue
            wk = clean_id(row[0])
            item = clean_id(row[4])
            if not wk or not item:
                continue
            rec = merged.setdefault(
                (wk, item),
                {
                    "week_code": wk,
                    "subcategory": clean_str(row[2]),
                    "item_number": item,
                    "description": clean_str(row[3]),
                    "sales_ty_usd": 0.0,
                    "sales_ly_usd": 0.0,
                    "units_ty": 0,
                    "units_ly": 0,
                    "ats_ty": 0,
                    "on_hand_ty": 0,
                },
            )
            rec["ats_ty"] += to_int(row[6], 0) or 0
            rec["on_hand_ty"] += to_int(row[7], 0) or 0
        wb.close()

    out = list(merged.values())
    for r in out:
        r["sales_ty_usd"] = round(r["sales_ty_usd"], 2)
        r["sales_ly_usd"] = round(r["sales_ly_usd"], 2)
    return sorted(out, key=lambda x: (x["week_code"], x["item_number"]))


def parse_weekly_wk41(
    path: Path,
    ort_dc_counts: dict[str, int],
    dotcom_points: list[dict[str, Any]],
    open_po_by_item: dict[str, int],
    open_fcst_by_item: dict[str, int],
) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    # Aggregate latest 4 weeks dotcom units & latest on-hand
    weeks = sorted({p["week_code"] for p in dotcom_points})
    last4 = set(weeks[-4:]) if weeks else set()
    last_wk = weeks[-1] if weeks else ""
    dc_l4w: dict[str, int] = defaultdict(int)
    dc_oh: dict[str, int] = defaultdict(int)
    for p in dotcom_points:
        if p["week_code"] in last4:
            dc_l4w[p["item_number"]] += p["units_ty"]
        if p["week_code"] == last_wk:
            dc_oh[p["item_number"]] += p["on_hand_ty"]

    wb = openpyxl.load_workbook(path, read_only=False, data_only=True)
    ws = wb["Store inventory"]
    rows: list[dict[str, Any]] = []
    for r in range(2, ws.max_row + 1):
        item = clean_id(ws.cell(r, 1).value)
        if not item:
            continue
        desc = clean_str(ws.cell(r, 2).value)
        sup_desc = clean_str(ws.cell(r, 3).value)
        stores = to_int(ws.cell(r, 4).value, 0) or 0
        instock = to_float(ws.cell(r, 5).value) or 0.0
        if instock > 1.5:
            instock /= 100.0
        lw_sales = to_float(ws.cell(r, 6).value) or 0.0
        l13w = to_float(ws.cell(r, 7).value) or 0.0
        upsw = to_float(ws.cell(r, 8).value)
        if upsw is None and stores > 0 and l13w > 0:
            upsw = round(l13w / stores, 4)
        str_inv = to_int(ws.cell(r, 9).value, 0) or 0
        wh_inv = to_int(ws.cell(r, 10).value, 0) or 0
        wos = to_float(ws.cell(r, 11).value) or 0.0
        callout = clean_str(ws.cell(r, 12).value)
        cat, _ = classify_category("", f"{desc} {sup_desc}", "")

        # Deterministic empirical momentum/bias ratio = clamped(LW / L13W)
        bias = round(max(0.70, min(1.45, (lw_sales / l13w) if l13w > 0 else 1.0)), 3)
        rows.append(
            {
                "week_code": "202641",
                "item_number": item,
                "description": desc,
                "supplier_desc": sup_desc,
                "category": cat,
                "traited_stores": stores,
                "in_stock_pct": round(instock, 4),
                "lw_sales": round(lw_sales, 1),
                "l13w_avg": round(l13w, 2),
                "upsw": round(upsw or 0.0, 4),
                "store_inv": str_inv,
                "wh_inv": wh_inv,
                "wos": round(wos, 1),
                "callout": callout,
                "ort_dc_count": ort_dc_counts.get(item, 0),
                "dotcom_l4w_units": dc_l4w.get(item, 0),
                "dotcom_on_hand": dc_oh.get(item, 0),
                "bias_factor": bias,
                "open_po_qty": open_po_by_item.get(item, 0),
                "open_forecast_demand_qty": open_fcst_by_item.get(item, 0),
            }
        )
    wb.close()
    return rows


def compute_three_tier_forecast(
    rows: list[Any],
    target_wos: float = 12.0,
    lead_time_weeks: float = 10.0,
    bias_weight: float = 0.5,
    peak_multiplier: float = 1.25,
    deduct_open_forecast: bool = True,
) -> dict[str, Any]:
    """Compute Conservative / Recommended / Aggressive 3-tier stock suggestion per SKU."""
    enriched = []
    tot_cons = tot_rec = tot_agg = 0
    risk_counts = {"stockout_risk": 0, "low_instock": 0, "healthy": 0, "overstock": 0}

    for r in rows:
        l13 = float(r.l13w_avg)
        lw = float(r.lw_sales)
        dc_wk = float(r.dotcom_l4w_units) / 4.0
        avail_store_wh = int(r.store_inv) + int(r.wh_inv)
        # Invert Walmart's official forward Inctry Avail WOS to capture seasonal forward rate
        # (off-season WK41 L13W lags Spring/Holiday projected velocity reflected in WOS).
        implied_fwd_wk = (
            (avail_store_wh / float(r.wos))
            if (r.wos and r.wos > 0 and avail_store_wh > 0)
            else l13
        )
        base_wk = max(l13, implied_fwd_wk) + dc_wk
        eff_bias = 1.0 + bias_weight * (float(r.bias_factor) - 1.0)
        cal_wk = base_wk * eff_bias
        avail = avail_store_wh + int(r.dotcom_on_hand)
        pipeline = int(r.open_forecast_demand_qty) if deduct_open_forecast else 0

        # Planning cover = lead_time_weeks + target_wos (Conservative tighter, Aggressive peak buffer)
        gross_cons = base_wk * (lead_time_weeks + max(4.0, target_wos - 2.0)) * 0.90
        gross_rec = cal_wk * (lead_time_weeks + target_wos + 2.0)
        gross_agg = (
            max(cal_wk, base_wk)
            * (lead_time_weeks + target_wos + 4.0)
            * peak_multiplier
        )

        cons = max(0, int(round((gross_cons - avail - pipeline) / 10.0) * 10))
        rec = max(cons, int(round((gross_rec - avail - pipeline) / 10.0) * 10))
        agg = max(rec, int(round((gross_agg - avail - pipeline) / 10.0) * 10))

        # 13-week calibrated forward demand reference
        horizon_13w = int(round(cal_wk * 13.0))

        if r.wos > 0 and r.wos < 6.0:
            risk = "stockout_risk"
        elif r.in_stock_pct < 0.90:
            risk = "low_instock"
        elif r.wos > 20.0:
            risk = "overstock"
        else:
            risk = "healthy"
        risk_counts[risk] += 1

        tot_cons += cons
        tot_rec += rec
        tot_agg += agg

        momentum_pct = round(((lw - l13) / l13) * 100.0, 1) if l13 > 0 else 0.0
        enriched.append(
            {
                "item_number": r.item_number,
                "description": r.description,
                "supplier_desc": r.supplier_desc,
                "category": r.category,
                "traited_stores": r.traited_stores,
                "in_stock_pct": round(r.in_stock_pct * 100.0, 1),
                "lw_sales": r.lw_sales,
                "l13w_avg": r.l13w_avg,
                "momentum_pct": momentum_pct,
                "upsw": r.upsw,
                "store_inv": r.store_inv,
                "wh_inv": r.wh_inv,
                "wos": r.wos,
                "callout": r.callout,
                "ort_dc_count": r.ort_dc_count,
                "dotcom_l4w_units": r.dotcom_l4w_units,
                "dotcom_on_hand": r.dotcom_on_hand,
                "bias_factor": r.bias_factor,
                "open_po_qty": r.open_po_qty,
                "open_forecast_demand_qty": r.open_forecast_demand_qty,
                "implied_fwd_wk": round(implied_fwd_wk, 1),
                "horizon_13w_demand": horizon_13w,
                "tier_conservative": cons,
                "tier_recommended": rec,
                "tier_aggressive": agg,
                "risk_level": risk,
            }
        )

    return {
        "week_code": "202641",
        "params": {
            "target_wos": target_wos,
            "lead_time_weeks": lead_time_weeks,
            "bias_weight": bias_weight,
            "peak_multiplier": peak_multiplier,
            "deduct_open_forecast": deduct_open_forecast,
        },
        "totals": {
            "conservative": tot_cons,
            "recommended": tot_rec,
            "aggressive": tot_agg,
            "store_inv": sum(x["store_inv"] for x in enriched),
            "wh_inv": sum(x["wh_inv"] for x in enriched),
            "lw_sales": round(sum(x["lw_sales"] for x in enriched), 1),
            "l13w_avg": round(sum(x["l13w_avg"] for x in enriched), 1),
        },
        "risk_counts": risk_counts,
        "items": enriched,
    }


def export_weekly_report_xlsx(
    fcst_data: dict[str, Any], dotcom_trend: list[dict[str, Any]], out_path: Path
) -> Path:
    """Export 3-sheet Phoenix_weekly_report_WK41_generated.xlsx (Store Inventory / 3-Tier Plan / Dotcom)."""
    wb = openpyxl.Workbook()
    hdr_fill = PatternFill("solid", fgColor="0F2744")
    hdr_font = Font(bold=True, color="FFFFFF")

    ws1 = wb.active
    ws1.title = "Store Inventory"
    h1 = [
        "Item",
        "Description",
        "Supplier Desc",
        "Category",
        "Stores",
        "In-Stock %",
        "LW Sales",
        "L13W Avg",
        "Momentum %",
        "Store Inv",
        "WH Inv",
        "WOS",
        "Risk",
        "Call-out",
    ]
    ws1.append(h1)
    for c in range(1, len(h1) + 1):
        ws1.cell(1, c).fill = hdr_fill
        ws1.cell(1, c).font = hdr_font
    for it in fcst_data["items"]:
        ws1.append(
            [
                it["item_number"],
                it["description"],
                it["supplier_desc"],
                it["category"],
                it["traited_stores"],
                it["in_stock_pct"],
                it["lw_sales"],
                it["l13w_avg"],
                it["momentum_pct"],
                it["store_inv"],
                it["wh_inv"],
                it["wos"],
                it["risk_level"],
                it["callout"],
            ]
        )
    for i in range(1, len(h1) + 1):
        ws1.column_dimensions[get_column_letter(i)].width = (
            16 if i not in (2, 3) else 26
        )

    ws2 = wb.create_sheet("3-Tier Stock Plan")
    h2 = [
        "Item",
        "Description",
        "Bias Factor",
        "ORT DCs",
        "Open PO Qty",
        "Open Forecast Demand",
        "13W Demand",
        "Conservative",
        "Recommended",
        "Aggressive",
    ]
    ws2.append(h2)
    for c in range(1, len(h2) + 1):
        ws2.cell(1, c).fill = hdr_fill
        ws2.cell(1, c).font = hdr_font
    for it in fcst_data["items"]:
        ws2.append(
            [
                it["item_number"],
                it["description"],
                it["bias_factor"],
                it["ort_dc_count"],
                it["open_po_qty"],
                it["open_forecast_demand_qty"],
                it["horizon_13w_demand"],
                it["tier_conservative"],
                it["tier_recommended"],
                it["tier_aggressive"],
            ]
        )
    r_tot = len(fcst_data["items"]) + 2
    ws2.cell(r_tot, 2, "TOTAL").font = Font(bold=True)
    for ci, cl in ((7, "G"), (8, "H"), (9, "I"), (10, "J")):
        c = ws2.cell(r_tot, ci, f"=SUM({cl}2:{cl}{r_tot - 1})")
        c.font = Font(bold=True)
    for i in range(1, len(h2) + 1):
        ws2.column_dimensions[get_column_letter(i)].width = 18 if i != 2 else 28

    ws3 = wb.create_sheet("Dotcom Weekly Trend")
    h3 = [
        "WM Week",
        "Units TY",
        "Units LY",
        "YoY %",
        "Sales TY ($)",
        "On-Hand TY",
        "ATS TY",
    ]
    ws3.append(h3)
    for c in range(1, len(h3) + 1):
        ws3.cell(1, c).fill = hdr_fill
        ws3.cell(1, c).font = hdr_font
    for pt in dotcom_trend:
        yoy = (
            round(((pt["units_ty"] - pt["units_ly"]) / pt["units_ly"]) * 100.0, 1)
            if pt["units_ly"] > 0
            else 0.0
        )
        ws3.append(
            [
                pt["week_code"],
                pt["units_ty"],
                pt["units_ly"],
                yoy,
                pt["sales_ty_usd"],
                pt["on_hand_ty"],
                pt["ats_ty"],
            ]
        )
    for i in range(1, len(h3) + 1):
        ws3.column_dimensions[get_column_letter(i)].width = 15

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path


def build_weekly_callout_email(fcst_data: dict[str, Any]) -> dict[str, str]:
    items = fcst_data["items"]
    tots = fcst_data["totals"]
    avg_is = round(sum(x["in_stock_pct"] for x in items) / max(1, len(items)), 1)
    low_is = [x for x in items if x["in_stock_pct"] < 90.0]
    hot = sorted(items, key=lambda x: -x["momentum_pct"])[:3]
    over = sorted([x for x in items if x["wos"] > 20.0], key=lambda x: -x["wos"])[:4]

    lines = [
        "Dear Leadership & Walmart Replenishment Team,",
        "",
        f"Below is our automated WK{fcst_data['week_code'][-2:]} North America Weekly Sales & Inventory Update "
        f"(fusing ORT WK40, Store Weekly Report WK41, and Scintilla Dotcom feed):",
        "",
        "1. Portfolio Snapshot (20 Active Store SKUs):",
        f"   • Last Week POS Units:   {tots['lw_sales']:,.0f} pcs  (vs L13W Avg {tots['l13w_avg']:,.0f} pcs)",
        f"   • Total Store Inventory: {tots['store_inv']:,} pcs  |  WH Inventory: {tots['wh_inv']:,} pcs",
        f"   • Average In-Stock %:    {avg_is:.1f}%",
        "",
        "2. Top Momentum Call-outs (LW vs L13W):",
    ]
    for x in hot:
        lines.append(
            f"   • Item {x['item_number']} ({x['description']}): {x['lw_sales']:.0f} vs {x['l13w_avg']:.0f} ({x['momentum_pct']:+.1f}%), WOS {x['wos']:.1f}"
        )
    lines += ["", "3. Watchlist — Overstock (WOS > 20w) & Low In-Stock (<90%):"]
    for x in over:
        lines.append(
            f"   • [Overstock] Item {x['item_number']} ({x['description']}): WOS {x['wos']:.1f}w, WH Inv {x['wh_inv']:,}"
        )
    for x in low_is[:4]:
        lines.append(
            f"   • [Low In-Stock] Item {x['item_number']} ({x['description']}): In-Stock {x['in_stock_pct']:.1f}%, WOS {x['wos']:.1f}w"
        )
    lines += [
        "",
        f"4. Three-Tier Stocking Proposal (Target WOS = {fcst_data['params']['target_wos']}w, LT = {fcst_data['params']['lead_time_weeks']}w):",
        f"   • Conservative: {tots['conservative']:,} pcs",
        f"   • Recommended:  {tots['recommended']:,} pcs",
        f"   • Aggressive:   {tots['aggressive']:,} pcs",
        "",
        "Note: Generated without exposing FOB / invoice cost fields through AI Gateway.",
        "",
        "Best regards,",
        "Shanghai Phoenix Imp. & Exp. Co., Ltd.",
    ]
    return {
        "subject": f"Phoenix Weekly Sales & Inventory Update - WK{fcst_data['week_code'][-2:]} (US)",
        "body": "\n".join(lines),
    }
