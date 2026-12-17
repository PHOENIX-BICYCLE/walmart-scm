"""Master data parser: Quote + Bike/E-bike Loading Sheets + EA Material Codes + Price Enrichment.

Uses strict primary-key linking chain:
  Item Number -> Quote (col 14 CN / col 15 ID) -> vendor_stock_nbr -> Loading Sheet (Vendor Stk Nbr)
Falls back to sanitized description match, then Quote L*W*H/1e6 with sanity anomaly detection
(catches the real typo on 688933902 / 26CC2701CC where W=270 cm => 3.7584 CBM).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import openpyxl

from .excel_utils import clean_str, extract_item_tokens, to_date, to_float, to_int

_EBIKE_KW = (
    "E-BIKE",
    "EBIKE",
    "E-MTB",
    "EMTB",
    "E-GRAVEL",
    "E-COMMUTER",
    "E-STEP",
    "E-FULL",
    "E-CARGO",
    "E-FOLD",
    "E-FAT",
    "E-DUAL",
    "ELECTRIC",
    "CARGO E",
    "STEP-THRU E",
    "FOLDING E",
)
_ACC_KW = (
    "CHAIN",
    "DROPPER POST",
    "TRAILER",
    "LOCK",
    "HELMET",
    "BASKET",
    "RACK",
    "PUMP",
    "ACCESSOR",
)


def classify_category(
    sub_cat: str = "", desc: str = "", vendor_stock: str = ""
) -> tuple[str, str]:
    """Return (category, factory_code): (EBIKE|BIKE|ACCESSORY, YC|DF)."""
    sc = (sub_cat or "").upper()
    ds = (desc or "").upper()
    vs = (vendor_stock or "").upper()
    if "E-BIKE" in sc or "EBIKE" in sc or "ELECTRIC" in sc:
        return "EBIKE", "YC"
    if "ACCESSOR" in sc or "TRAILER" in sc:
        return "ACCESSORY", "DF"
    if any(k in ds for k in _EBIKE_KW):
        return "EBIKE", "YC"
    if vs.endswith("YD") or "EB" in vs or "ES" in vs:
        return "EBIKE", "YC"
    if any(k in ds for k in _ACC_KW):
        return "ACCESSORY", "DF"
    return "BIKE", "DF"


def normalize_channel(raw: str) -> str:
    s = (raw or "").strip().upper()
    if not s:
        return "UNKNOWN"
    if "OMNI" in s:
        return "OMNI"
    if "DOTCOM" in s or "ONLINE" in s or "ECOM" in s:
        return "DOTCOM"
    if "STORE" in s:
        return "STORE"
    return "UNKNOWN"


def _norm_desc(s: str) -> str:
    t = (s or "").upper()
    t = t.replace("``", '"').replace("”", '"').replace("“", '"').replace("'", "")
    t = re.sub(r"（[^）]*）|\([^)]*\)", "", t)
    t = re.sub(r"[^A-Z0-9]+", " ", t).strip()
    return t


def _season_lead_time(season: str) -> int:
    s = (season or "").upper()
    if any(k in s for k in ("SS26", "SS27", "2026", "2027", "MY27")):
        return 90
    return 60


def parse_material_codes(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.active
    rows: list[dict[str, str]] = []
    for r in range(3, ws.max_row + 1):
        code = clean_str(ws.cell(r, 2).value)
        name = clean_str(ws.cell(r, 3).value)
        model = clean_str(ws.cell(r, 4).value)
        spec = clean_str(ws.cell(r, 5).value)
        if not code or not re.match(r"^[A-Z]{2}\d", code.upper()):
            continue
        rows.append(
            {"ea_code": code.upper(), "name": name, "model": model, "spec": spec}
        )
    wb.close()
    return rows


def parse_demand_price_lookup(path: Path) -> dict[str, dict[str, Any]]:
    """Read optional EA code + USD/RMB prices from 要货单台账 price summary tabs."""
    out: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return out
    wb = openpyxl.load_workbook(path, data_only=True)
    if "自行车汇总价格" in wb.sheetnames:
        ws = wb["自行车汇总价格"]
        for r in range(3, ws.max_row + 1):
            for tok in extract_item_tokens(ws.cell(r, 6).value):
                out[tok] = {
                    "usd": to_float(ws.cell(r, 7).value),
                    "rmb": to_float(ws.cell(r, 8).value),
                    "ea_code": "",
                }
    if "锂电汇总价格" in wb.sheetnames:
        ws = wb["锂电汇总价格"]
        for r in range(3, ws.max_row + 1):
            ea_raw = clean_str(ws.cell(r, 4).value)
            m = re.search(r"EA\d{5,8}", ea_raw.upper())
            ea = m.group(0) if m else ""
            for tok in extract_item_tokens(ws.cell(r, 8).value):
                out[tok] = {
                    "usd": to_float(ws.cell(r, 9).value),
                    "rmb": to_float(ws.cell(r, 10).value),
                    "ea_code": ea,
                }
    wb.close()
    return out


def parse_loading_sheets(wb) -> tuple[dict[str, dict], dict[str, dict], list[dict]]:
    """Parse both 自行车loding information and 锂电车 loading information."""
    by_vs: dict[str, dict] = {}
    by_desc: dict[str, dict] = {}
    all_rows: list[dict] = []

    sheet_specs = [
        ("自行车loding information", "BIKE", "DF"),
        ("锂电车 loading information", "EBIKE", "YC"),
    ]
    for sname, default_cat, default_fac in sheet_specs:
        if sname not in wb.sheetnames:
            continue
        ws = wb[sname]
        for r in range(3, ws.max_row + 1):
            vs_raw = clean_str(ws.cell(r, 2).value).upper()
            desc_raw = clean_str(ws.cell(r, 3).value)
            if not vs_raw and not desc_raw:
                continue
            model_type = clean_str(ws.cell(r, 4).value).upper()
            gw = to_float(ws.cell(r, 5).value)
            nw = to_float(ws.cell(r, 6).value)
            act_l, act_w, act_h = (
                to_float(ws.cell(r, 10).value),
                to_float(ws.cell(r, 11).value),
                to_float(ws.cell(r, 12).value),
            )
            cbm_act = to_float(ws.cell(r, 13).value)
            bk_l, bk_w, bk_h = (
                to_float(ws.cell(r, 14).value),
                to_float(ws.cell(r, 15).value),
                to_float(ws.cell(r, 16).value),
            )
            cbm_bk = to_float(ws.cell(r, 17).value)
            rl_l, rl_w, rl_h = (
                to_float(ws.cell(r, 7).value),
                to_float(ws.cell(r, 8).value),
                to_float(ws.cell(r, 9).value),
            )

            box_l = bk_l or act_l or rl_l
            box_w = bk_w or act_w or rl_w
            box_h = bk_h or act_h or rl_h
            if cbm_bk is None and bk_l and bk_w and bk_h:
                cbm_bk = round((bk_l * bk_w * bk_h) / 1_000_000.0, 6)
            if cbm_act is None and act_l and act_w and act_h:
                cbm_act = round((act_l * act_w * act_h) / 1_000_000.0, 6)

            # Guard against dirty scratchpad numbers in booking CBM column (e.g. r19 26CL2001CC has c17=464!)
            ld_note = ""
            if cbm_bk is not None and (cbm_bk > 1.20 or cbm_bk <= 0):
                if cbm_act is not None and 0.0005 <= cbm_act <= 1.20:
                    ld_note = f"装柜表订舱列脏值({cbm_bk:g})已自动隔离，改用实际箱规 {act_l:g}×{act_w:g}×{act_h:g}cm = {cbm_act:.5f} CBM"
                    cbm_bk = cbm_act
                    box_l, box_w, box_h = act_l, act_w, act_h
                else:
                    ld_note = f"装柜表体积脏值({cbm_bk:g})超出合理区间"
                    cbm_bk = None
            elif cbm_bk is None and cbm_act is not None and 0.0005 <= cbm_act <= 1.20:
                cbm_bk = cbm_act
            elif cbm_bk is None and box_l and box_w and box_h:
                calc_rl = round((box_l * box_w * box_h) / 1_000_000.0, 6)
                if 0.0005 <= calc_rl <= 1.20:
                    cbm_bk = calc_rl

            load_40hq = to_int(ws.cell(r, 18).value)
            if load_40hq is not None and load_40hq < 20:
                load_40hq = None  # ignore stray float/decimal scratchpad in col 18
            total_40hq = to_float(ws.cell(r, 19).value)
            if total_40hq is not None and (total_40hq < 10 or total_40hq > 80):
                total_40hq = None
            load_40gp = to_int(ws.cell(r, 20).value)
            load_20gp = to_int(ws.cell(r, 22).value)
            customs_usd = to_float(ws.cell(r, 25).value) or to_float(
                ws.cell(r, 24).value
            )
            inv_rmb = to_float(ws.cell(r, 26).value)

            cat = (
                "EBIKE"
                if ("EBIKE" in model_type or default_cat == "EBIKE")
                else default_cat
            )
            if any(k in desc_raw.upper() for k in _ACC_KW):
                cat = "ACCESSORY"
            fac = "YC" if cat == "EBIKE" else default_fac

            rec = {
                "vendor_stock_nbr": vs_raw,
                "description": desc_raw,
                "category": cat,
                "factory_code": fac,
                "gross_weight_kg": gw,
                "net_weight_kg": nw,
                "box_l_cm": box_l,
                "box_w_cm": box_w,
                "box_h_cm": box_h,
                "cbm_actual": cbm_act,
                "cbm_booking": cbm_bk,
                "std_load_40hq": load_40hq,
                "total_cbm_40hq": total_40hq,
                "std_load_40gp": load_40gp,
                "std_load_20gp": load_20gp,
                "customs_price_usd": customs_usd,
                "invoice_price_rmb": inv_rmb,
                "ld_note": ld_note,
                "sheet": sname,
                "row": r,
            }
            all_rows.append(rec)
            # Keep first valid or upgrade record if it has booking CBM (for duplicate upgraded SKUs, prefer latest)
            if vs_raw:
                for tok in re.split(r"[/,，\s]+", vs_raw):
                    tok = tok.strip()
                    if not tok:
                        continue
                    prev = by_vs.get(tok)
                    if prev is None or (
                        rec["cbm_booking"] and "升级" not in prev["description"]
                    ):
                        by_vs[tok] = rec
            nd = _norm_desc(desc_raw)
            if nd and (nd not in by_desc or rec["cbm_booking"]):
                by_desc[nd] = rec

    return by_vs, by_desc, all_rows


def _match_ea_code(desc: str, material_rows: list[dict[str, str]]) -> str:
    dn = _norm_desc(desc)
    if not dn:
        return ""
    tokens = {t for t in dn.split() if len(t) >= 3}
    best_code, best_score = "", 0
    for mr in material_rows:
        mn = _norm_desc(mr["model"] + " " + mr["spec"])
        mt = {t for t in mn.split() if len(t) >= 3}
        score = len(tokens & mt)
        if score > best_score and score >= 3:
            best_score = score
            best_code = mr["ea_code"]
    return best_code


def parse_master_data(
    quote_path: Path,
    material_path: Path | None = None,
    demand_path: Path | None = None,
    dim_sanity: dict | None = None,
) -> tuple[list[dict], list[dict], dict]:
    """Return (sku_records, item_mappings, stats)."""
    sanity = dim_sanity or {
        "max_single_side_cm": 220.0,
        "max_unit_cbm": 1.20,
        "min_unit_cbm": 0.0005,
    }
    max_side = float(sanity.get("max_single_side_cm", 220.0))
    max_cbm = float(sanity.get("max_unit_cbm", 1.20))

    material_rows = parse_material_codes(material_path) if material_path else []
    price_lookup = parse_demand_price_lookup(demand_path) if demand_path else {}

    wb = openpyxl.load_workbook(quote_path, data_only=True)
    load_by_vs, load_by_desc, loading_all = parse_loading_sheets(wb)

    wq = wb["Quote"]
    skus: list[dict] = []
    mappings: list[dict] = []
    matched_vs: set[str] = set()
    used_keys: set[str] = set()

    for r in range(2, wq.max_row + 1):
        vals = [wq.cell(r, c).value for c in range(1, 34)]
        if not any(v is not None and str(v).strip() != "" for v in vals):
            continue
        season = clean_str(wq.cell(r, 1).value)
        sub_cat = clean_str(wq.cell(r, 2).value)
        ch_raw = clean_str(wq.cell(r, 5).value)
        desc = (
            clean_str(wq.cell(r, 7).value)
            or clean_str(wq.cell(r, 9).value)
            or clean_str(wq.cell(r, 8).value)
        )
        upd_desc = clean_str(wq.cell(r, 8).value) or desc
        brand = clean_str(wq.cell(r, 11).value)
        full_name = clean_str(wq.cell(r, 13).value)
        cn_tokens = extract_item_tokens(wq.cell(r, 14).value)
        id_tokens = extract_item_tokens(wq.cell(r, 15).value)
        vs = clean_str(wq.cell(r, 20).value).upper()
        fob = to_float(wq.cell(r, 21).value)
        net_fob = to_float(wq.cell(r, 22).value)
        store_cost = to_float(wq.cell(r, 23).value)
        duty = to_float(wq.cell(r, 24).value)
        coo_note = clean_str(wq.cell(r, 25).value)
        q_gw = to_float(wq.cell(r, 26).value)
        q_nw = to_float(wq.cell(r, 27).value)
        q_l = to_float(wq.cell(r, 28).value)
        q_w = to_float(wq.cell(r, 29).value)
        q_h = to_float(wq.cell(r, 30).value)
        q_inv_rmb = to_float(wq.cell(r, 31).value)
        earliest_ship = to_date(wq.cell(r, 32).value)

        if not (desc or vs or cn_tokens or id_tokens):
            continue

        market = "CA" if "(CA)" in ch_raw.upper() or vs.endswith("CA") else "US"
        cat, fac = classify_category(sub_cat, desc or upd_desc, vs)
        primary_item = (
            id_tokens[0] if id_tokens else (cn_tokens[0] if cn_tokens else "")
        )

        # Primary key chain: vendor_stock_nbr -> normalized description -> Quote L*W*H
        ld = None
        if vs:
            for tok in re.split(r"[/,，\s]+", vs):
                if tok in load_by_vs:
                    ld = load_by_vs[tok]
                    matched_vs.add(tok)
                    break
        if ld is None:
            for cand in (desc, upd_desc):
                nd = _norm_desc(cand)
                if nd in load_by_desc:
                    ld = load_by_desc[nd]
                    if ld["vendor_stock_nbr"]:
                        matched_vs.add(ld["vendor_stock_nbr"])
                    break

        cbm_source = "MISSING"
        dim_anomaly_note = ""
        cbm_booking = None
        cbm_actual = None
        box_l, box_w, box_h = q_l, q_w, q_h
        gw, nw = q_gw, q_nw
        std_40hq = std_40gp = std_20gp = None
        total_40hq = None
        customs_usd = None
        inv_rmb = q_inv_rmb
        in_loading = False

        if ld is not None and ld["cbm_booking"]:
            in_loading = True
            cbm_booking = round(float(ld["cbm_booking"]), 6)
            cbm_actual = (
                round(float(ld["cbm_actual"]), 6) if ld["cbm_actual"] else cbm_booking
            )
            box_l = ld["box_l_cm"] or q_l
            box_w = ld["box_w_cm"] or q_w
            box_h = ld["box_h_cm"] or q_h
            gw = ld["gross_weight_kg"] or q_gw
            nw = ld["net_weight_kg"] or q_nw
            std_40hq = ld["std_load_40hq"]
            total_40hq = ld["total_cbm_40hq"]
            std_40gp = ld["std_load_40gp"]
            std_20gp = ld["std_load_20gp"]
            customs_usd = ld["customs_price_usd"]
            inv_rmb = inv_rmb or ld["invoice_price_rmb"]
            cbm_source = "LOADING"
            dim_anomaly_note = ld.get("ld_note", "")
        elif q_l and q_w and q_h:
            calc = round((q_l * q_w * q_h) / 1_000_000.0, 6)
            sides = [q_l, q_w, q_h]
            if max(sides) > max_side or calc > max_cbm:
                cbm_source = "ANOMALY"
                cbm_booking = None
                dim_anomaly_note = (
                    f"Quote 箱规疑似单位录入错误：{q_l:g}×{q_w:g}×{q_h:g} cm "
                    f"折算 {calc:.4f} CBM/台（超过阈值 {max_cbm} CBM 或单边 > {max_side:g} cm）"
                    + (f" [{coo_note}]" if coo_note else "")
                )
            else:
                cbm_source = "QUOTE_LWH"
                cbm_booking = calc
                cbm_actual = calc

        # Enrich EA material code & missing prices from 要货单台账 summary
        ea_code = ""
        for tok in id_tokens + cn_tokens:
            pl = price_lookup.get(tok)
            if pl:
                if not ea_code and pl["ea_code"]:
                    ea_code = pl["ea_code"]
                if fob is None and pl["usd"] is not None:
                    fob = pl["usd"]
                if inv_rmb is None and pl["rmb"] is not None:
                    inv_rmb = pl["rmb"]
        if not ea_code and cat == "EBIKE":
            ea_code = _match_ea_code(desc or full_name or upd_desc, material_rows)

        base_key = primary_item or vs or f"QUOTE-R{r}"
        sku_key = base_key
        suffix = 2
        while sku_key in used_keys:
            sku_key = f"{base_key}-{suffix}"
            suffix += 1
        used_keys.add(sku_key)

        sku_rec = {
            "sku_key": sku_key,
            "vendor_stock_nbr": vs,
            "ea_material_code": ea_code,
            "primary_item_number": primary_item,
            "cn_item_number": ",".join(cn_tokens),
            "id_item_number": ",".join(id_tokens),
            "brand": brand,
            "description": desc,
            "updated_desc": upd_desc,
            "full_name": full_name,
            "sub_category": sub_cat,
            "category": cat,
            "factory_code": fac,
            "channel_raw": ch_raw,
            "channel_attr": normalize_channel(ch_raw),
            "season": season,
            "lead_time_days": _season_lead_time(season),
            "frame_model_key": vs,
            "market": market,
            "gross_weight_kg": gw,
            "net_weight_kg": nw,
            "box_l_cm": box_l,
            "box_w_cm": box_w,
            "box_h_cm": box_h,
            "cbm_actual": cbm_actual,
            "cbm_booking": cbm_booking,
            "cbm_source": cbm_source,
            "dim_anomaly_note": dim_anomaly_note,
            "std_load_40hq": std_40hq,
            "std_load_40gp": std_40gp,
            "std_load_20gp": std_20gp,
            "total_cbm_40hq": total_40hq,
            "swelling_factor": 1.0,
            "fob_price": fob,
            "net_fob": net_fob,
            "store_cost": store_cost,
            "duty": duty,
            "invoice_price_rmb": inv_rmb,
            "customs_price_usd": customs_usd,
            "earliest_ship_date": earliest_ship,
            "quote_row": r,
            "in_loading_sheet": in_loading,
        }
        skus.append(sku_rec)

        for tok in id_tokens:
            mappings.append(
                {
                    "sku_key": sku_key,
                    "item_number": tok,
                    "market": market,
                    "origin_country": "ID",
                    "is_active_valid": True,
                    "replaced_by_item_number": "",
                    "note": "现行印尼(ID)新 Item 号",
                }
            )
        for tok in cn_tokens:
            has_id_repl = bool(id_tokens)
            mappings.append(
                {
                    "sku_key": sku_key,
                    "item_number": tok,
                    "market": market,
                    "origin_country": "CN",
                    "is_active_valid": not has_id_repl,
                    "replaced_by_item_number": id_tokens[0] if has_id_repl else "",
                    "note": (
                        f"旧 CN 产地 Item 号，已切换为 ID 新号 {id_tokens[0]}"
                        if has_id_repl
                        else "CN 产地在用 Item 号（无 ID 替代号）"
                    ),
                }
            )

    # Include unmatched loading-only SKUs so operations sees the full loading library
    loading_only_count = 0
    seen_vs_extra: set[str] = set()
    for ld in loading_all:
        vs = ld["vendor_stock_nbr"]
        if not vs or vs in matched_vs or vs in seen_vs_extra:
            continue
        seen_vs_extra.add(vs)
        sku_key = f"LD-{vs}"
        if sku_key in used_keys:
            continue
        used_keys.add(sku_key)
        loading_only_count += 1
        skus.append(
            {
                "sku_key": sku_key,
                "vendor_stock_nbr": vs,
                "ea_material_code": "",
                "primary_item_number": "",
                "cn_item_number": "",
                "id_item_number": "",
                "brand": "",
                "description": ld["description"],
                "updated_desc": ld["description"],
                "full_name": "",
                "sub_category": "E-bike"
                if ld["category"] == "EBIKE"
                else (
                    "Bike accessories"
                    if ld["category"] == "ACCESSORY"
                    else "Pedal bike"
                ),
                "category": ld["category"],
                "factory_code": ld["factory_code"],
                "channel_raw": "",
                "channel_attr": "UNKNOWN",
                "season": "",
                "lead_time_days": 60,
                "frame_model_key": vs,
                "market": "CA" if vs.endswith("CA") else "US",
                "gross_weight_kg": ld["gross_weight_kg"],
                "net_weight_kg": ld["net_weight_kg"],
                "box_l_cm": ld["box_l_cm"],
                "box_w_cm": ld["box_w_cm"],
                "box_h_cm": ld["box_h_cm"],
                "cbm_actual": ld["cbm_actual"],
                "cbm_booking": ld["cbm_booking"],
                "cbm_source": "LOADING" if ld["cbm_booking"] else "MISSING",
                "dim_anomaly_note": "",
                "std_load_40hq": ld["std_load_40hq"],
                "std_load_40gp": ld["std_load_40gp"],
                "std_load_20gp": ld["std_load_20gp"],
                "total_cbm_40hq": ld["total_cbm_40hq"],
                "swelling_factor": 1.0,
                "fob_price": None,
                "net_fob": None,
                "store_cost": None,
                "duty": None,
                "invoice_price_rmb": ld["invoice_price_rmb"],
                "customs_price_usd": ld["customs_price_usd"],
                "earliest_ship_date": None,
                "quote_row": None,
                "in_loading_sheet": True,
            }
        )

    wb.close()
    stats = {
        "quote_rows": len(skus) - loading_only_count,
        "loading_rows_total": len(loading_all),
        "loading_only_added": loading_only_count,
        "total_skus": len(skus),
        "with_loading_cbm": sum(1 for s in skus if s["cbm_source"] == "LOADING"),
        "with_quote_lwh_fallback": sum(
            1 for s in skus if s["cbm_source"] == "QUOTE_LWH"
        ),
        "dim_anomalies": sum(1 for s in skus if s["cbm_source"] == "ANOMALY"),
        "missing_cbm": sum(1 for s in skus if s["cbm_source"] == "MISSING"),
        "ea_codes_linked": sum(1 for s in skus if s["ea_material_code"]),
        "material_catalog_rows": len(material_rows),
        "item_mappings": len(mappings),
    }
    return skus, mappings, stats
