"""Unit tests for excel_io, container_opt (v1.1), and ai_gateway sanitization."""

from __future__ import annotations

import io
import zipfile
from datetime import date, timedelta

import openpyxl

from app.constants import DEFAULT_PORT_PAIR_RULES, DEFAULT_PORTS
from app.engines.ai_gateway import parse_nl_container_instruction, sanitize_payload, sanitize_text
from app.engines.container_opt import OrderLineInput, SolverOptions, generate_three_plans
from app.engines.excel_io import parse_excel_date, parse_order_workbook, parse_wm_quote_workbook
from app.models.mdm import PortPairRule, PortWarehouse


def _make_ports_and_rules():
    ports = [PortWarehouse(**p) for p in DEFAULT_PORTS]
    ports_by_code = {p.port_code: p for p in ports}
    rules = [
        PortPairRule(
            market=m,
            port_code_a=a,
            port_code_b=b,
            rule_type=rt,
            allow_ebike=ae,
            allow_pedal=ap,
            need_mini_approval=na,
            notes=nt,
        )
        for m, a, b, rt, ae, ap, na, nt in DEFAULT_PORT_PAIR_RULES
    ]
    return ports_by_code, rules


def _corrupt_dimension_to_a1(xlsx_bytes: bytes) -> bytes:
    """Simulate WPS/Feishu export writing stale <dimension ref='A1'/>."""
    src = io.BytesIO(xlsx_bytes)
    dst = io.BytesIO()
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.startswith("xl/worksheets/sheet") and item.filename.endswith(".xml"):
                txt = data.decode("utf-8")
                import re
                txt = re.sub(r'<dimension ref="[^"]+"\s*/>', '<dimension ref="A1"/>', txt)
                data = txt.encode("utf-8")
            zout.writestr(item, data)
    return dst.getvalue()


def test_parse_excel_dates():
    assert parse_excel_date(46461) == date(2027, 3, 15)
    assert parse_excel_date("03/15/2027") == date(2027, 3, 15)
    assert parse_excel_date("2027-03-15") == date(2027, 3, 15)
    assert parse_excel_date(None) is None


def test_parse_69col_banner_and_stale_wps_dimension():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Supplier Input"
    banner = ["Do not make any changes"] + [""] * 62 + ["Supplier update area"] + [""] * 5
    ws.append(banner)
    headers = [
        "PO Item Sl.No.", "SBU", "Department Number", "PO Nbr", "PO Create Date (MM/DD/YYYY)",
        "PO Type", "Lead Time", "PO Line Number", "Item Number", "Product Description",
        "PO Item Quantity", "Event Code", "Destination Port",
        "Original Vendor Ship Date (MM/DD/YYYY)", "Vendor Ship Date (MM/DD/YYYY)",
    ] + [f"Extra_{i}" for i in range(54)]
    ws.append(headers)
    row = [
        1, "ETS", "7", "0130813953", "12/02/2026",
        40, 81, 4, "677619099", "20IN CC FOLDING E-BIKE",
        86, "POSRFPWK16", "STATESBORO-STORAGE", 46461, 46461,
    ] + [""] * 54
    ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)

    corrupted = _corrupt_dimension_to_a1(buf.getvalue())
    variant, records = parse_order_workbook(corrupted, source_type="LINE_LEVEL")
    assert "LineLevel-New" in variant
    assert len(records) == 1
    assert records[0]["po_nbr"] == "0130813953"
    assert records[0]["po_line_nbr"] == "4"
    assert records[0]["dept_nbr"] == "7"
    assert records[0]["qty"] == 86
    assert records[0]["ship_date_latest"] == date(2027, 3, 15)


def test_parse_wm_quote_typo_sheet_dispimg_and_skips_prices():
    wb = openpyxl.Workbook()
    ws_q = wb.active
    ws_q.title = "Quote"
    ws_q.append([
        "品类开始时间", "Sub-category", "Channel", "Image", "Product Desc",
        "Item number (COO CN before)", "新 Item number (Coo ID)", "vendor number", "FOB", "开票价",
    ])
    ws_q.append([
        "SS26", "E-bike", "Omni", '=_xlfn.DISPIMG("ID_ABC",1)', "20IN CC FOLDING E-BIKE",
        "664710029", "677619099", "V-FOLD20", 999.99, 888.88,
    ])
    # Intentional workbook typo missing 'a'
    ws_b = wb.create_sheet("自行车loding information")
    ws_b.append(["NO.", "Vendor Stk Nbr", "Item Description", "车型", "毛重kg", "净重kg", "CBM/item", "CBM/item", "Loading Unit"])
    ws_b.append(["", "", "", "", "", "", "Vol.", "Vol.", "40HQ"])
    ws_b.append([1, "V-MTB29", "29IN OZT MTB L", "PEDAL BIKE", 21.5, 16.7, 0.27, 0.282, 240])
    ws_e = wb.create_sheet("锂电车 loading information")
    ws_e.append(["NO.", "Vendor Stk Nbr", "Item Description", "车型", "毛重kg", "净重kg", "CBM/item", "CBM/item", "Loading Unit"])
    ws_e.append(["", "", "", "", "", "", "Vol.", "Vol.", "40HQ"])
    ws_e.append([1, "V-FOLD20", "20IN CC FOLDING E-BIKE", "EBIKE", 26.5, 20.5, 0.27, 0.275576, 258])

    buf = io.BytesIO()
    wb.save(buf)
    parsed = parse_wm_quote_workbook(buf.getvalue())
    assert len(parsed["sheets_read"]) == 3
    by_vendor = {s["vendor_stock_nbr"]: s for s in parsed["skus"]}
    assert by_vendor["V-FOLD20"]["std_load_40hq"] == 258
    assert by_vendor["V-FOLD20"]["cbm_booking"] == 0.275576
    assert by_vendor["V-MTB29"]["std_load_40hq"] == 240
    # Ensure no price field leaks into parsed dicts
    for sku in parsed["skus"]:
        assert not any(k in sku for k in ("fob", "net_fob", "store_cost", "invoice_price"))
    assert len(parsed["mappings"]) == 2


def test_yc_full_peeling_std_load_ratio_and_row_alignment():
    ports_by_code, rules = _make_ports_and_rules()
    sdate = date(2027, 3, 15)
    lines = [
        OrderLineInput(1, "PO-STATES", 40, "POSREPWK16", "US", "EBIKE", "YC", "NINGBO", "ID", "STATESBORO_40", "STATESBORO-STORAGE", "677619099", "20IN CC FOLDING E-BIKE", 86, 0.275576, 258, 210, 21, ship_date=sdate),
        OrderLineInput(2, "PO-STATES", 40, "POSREPWK16", "US", "EBIKE", "YC", "NINGBO", "ID", "STATESBORO_40", "STATESBORO-STORAGE", "677619100", "27.5M CC E-STEP THRU", 64, 0.2877525, 240, 200, 30, ship_date=sdate),
        OrderLineInput(3, "PO-STATES", 40, "POSREPWK16", "US", "EBIKE", "YC", "NINGBO", "ID", "STATESBORO_40", "STATESBORO-STORAGE", "677766873", "26IN OZT FAT E-BIKE", 206, 0.458832, 146, 124, 20, ship_date=sdate),
    ]
    opts = SolverOptions(capacity_mode="STD_LOAD_RATIO", prefer_row_multiples=True, peel_full_containers=True)
    plans = generate_three_plans(lines, opts, rules, ports_by_code)
    balanced = plans[0]
    assert len(balanced.units) == 2
    pure = [u for u in balanced.units if u.is_pure_sku]
    assert len(pure) == 1
    assert pure[0].total_qty == 146
    assert pure[0].items[0].formula_note == "=146+60"
    assert all(u.fill_status == "OPTIMAL" and not u.violations for u in balanced.units)
    # Mixed unit folding bike should prefer row multiple of 21 (84)
    mixed = [u for u in balanced.units if not u.is_pure_sku][0]
    fold_alloc = next(it for it in mixed.items if it.line.item_number == "677619099")
    assert fold_alloc.qty % 21 == 0


def test_isolation_conservative_rules_and_approval_flags():
    ports_by_code, rules = _make_ports_and_rules()
    sdate = date(2027, 3, 15)
    lines = [
        # YC Midwest Flow + Elwood Storage -> allowed with Mini approval flag & MAAP +3d offset
        OrderLineInput(10, "PO-ELW", 40, "POSREPWK12", "US", "EBIKE", "YC", "NINGBO", "ID", "ELWOOD_40", "ELWOOD STORAGE", "677766873", "26IN OZT FAT E-BIKE", 80, 0.458832, 146, 124, 20, ship_date=sdate),
        OrderLineInput(11, "PO-MID", 43, "OLREPWK12", "US", "EBIKE", "YC", "NINGBO", "ID", "MIDWEST_43", "MIDWEST FLOW-WC", "677619099", "20IN CC FOLDING E-BIKE", 105, 0.275576, 258, 210, 21, ship_date=sdate),
        # DF Houston Storage + Flow -> MUST NOT merge under conservative default (allow_pedal=False)
        OrderLineInput(12, "PO-DF-S", 40, "POSREPWK14", "US", "PEDAL", "DF", "SHANGHAI", "ID", "HOUSTON_40", "HOUSTON STORAGE", "677770296", "OZT 27.5IN M.2 RIDGE S", 220, 0.252, 264, 225, 33, ship_date=sdate),
        OrderLineInput(13, "PO-DF-ACC", 40, "POSREPWK14", "US", "ACCESSORY", "DF", "SHANGHAI", "ID", "HOUSTON_40", "HOUSTON STORAGE", "682638340", "OZT DROPPER POST", 50, 0.012, is_accessory_filler=True, ship_date=sdate),
        OrderLineInput(14, "PO-DF-F", 43, "BIKMODWK14", "US", "PEDAL", "DF", "SHANGHAI", "ID", "HOUSTON_43", "HOUSTON FLOW", "677770290", "700C FLAT BAR", 40, 0.235, 288, 244, 36, is_locked=True, ship_date=sdate),
    ]
    opts = SolverOptions(maap_flow_offset_days=3)
    balanced = generate_three_plans(lines, opts, rules, ports_by_code)[0]

    yc_units = [u for u in balanced.units if u.factory_code == "YC"]
    assert len(yc_units) == 1
    assert yc_units[0].requires_mini_approval is True
    mid_alloc = next(it for it in yc_units[0].items if it.line.port_code == "MIDWEST_43")
    assert mid_alloc.planned_ship_date == sdate + timedelta(days=3)

    # Confirm DF never merged HOUSTON_40 with HOUSTON_43, and accessory filler stayed at 50 pcs
    df_units = [u for u in balanced.units if u.factory_code == "DF"]
    for u in df_units:
        assert not ({"HOUSTON_40", "HOUSTON_43"}.issubset(set(u.port_codes)))
        assert u.loading_port == "SHANGHAI"
    acc_allocs = [it for u in df_units for it in u.items if it.line.is_accessory_filler]
    assert len(acc_allocs) == 1 and acc_allocs[0].qty == 50
    df_storage_unit = next(u for u in df_units if "HOUSTON_40" in u.port_codes)
    assert df_storage_unit.needs_po_split is False


def test_ai_gateway_sanitization_and_nl_parser():
    raw = {
        "po_nbr": "DEMO-01",
        "fob_price": 456.78,
        "Net_FOB": 399.0,
        "开票价": 1234.56,
        "note": "Contact 13812345678, FOB: $520.50, password=DemoPass@20261231",
    }
    clean = sanitize_payload(raw)
    assert clean["fob_price"] == "[REDACTED]"
    assert clean["Net_FOB"] == "[REDACTED]"
    assert clean["开票价"] == "[REDACTED]"
    assert "13812345678" not in clean["note"]
    assert "520.50" not in clean["note"]
    assert "DemoPass@20261231" not in clean["note"]
    assert sanitize_text("PO DEMO-01 qty 120") == "PO DEMO-01 qty 120"

    parsed = parse_nl_container_instruction(
        "保BIKMOD不动，Statesboro总加量控制在15%以内，船期窗口21天，677619099 最多 100",
        [{"port_code": "STATESBORO_40", "port_name": "STATESBORO-STORAGE", "port_group": "SAVANNAH"}],
    )
    ov = parsed["overrides"]
    assert "BIKMOD" in ov["extra_locked_event_codes"]
    assert ov["port_max_dev_overrides"]["STATESBORO_40"] == 0.15
    assert ov["ship_window_days"] == 21
    assert ov["sku_max_avail_overrides"]["677619099"] == 100


def test_normalize_factory_avoids_bicycle_substring():
    from app.engines.rule_engine import normalize_factory

    assert normalize_factory("Shanghai Phoenix Bicycle (Jiangsu) Co., Ltd. )", default="DF") == "DF"
    assert normalize_factory("Shanghai Phoenix Bicycle (Jiangsu) Co., Ltd. )", default="YC") == "YC"
    assert normalize_factory("YC 悦驰厂", default="DF") == "YC"
    assert normalize_factory("DF-丹凤", default="YC") == "DF"

